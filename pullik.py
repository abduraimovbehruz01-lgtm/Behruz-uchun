"""Video botni boshqalarga pullik ochish: jeton, chek orqali to'lov, admin panel, reklama.

- Boshqalar uchun FAQAT kinodan video yasash ochiladi (hikoya, oddiy, Gemini ovozi, 9:16, o'z musiqasi — har birini
  admin panelda yoqib-o'chirsa bo'ladi). 4K, manga, dublaj, /ovozla — faqat egasiga.
- Standart: YOPIQ. Egasi /admin da «🔓 Boshqalarga ochish» ni bosmaguncha bot avvalgidek shaxsiy.
- To'lov qo'lda: mijoz kartaga o'tkazib chek yuboradi, chek adminga boradi, admin tasdiqlagach jeton tushadi.
- Narx: botning Gemini kaliti bilan 1 video = 2 jeton, mijoz o'z kalitini ulagan bo'lsa — 1 jeton. Kino yuborilganda jeton «band» qilinadi (S["band"]) va video YETIB BORGANDA sarflanadi.
  Xato bo'lsa, tahlildan oldin bekor qilinsa yoki server o'chsa — qaytadi. O'sha videoning 9:16 yoki boshqa qo'shiqli
  varianti bepul; yangi sahna yoki yangi ovozli video — yana shu narx.

Baza bitta JSON bo'lib egasining chatida «pullik_baza.json» xabarida turadi (serverning diski o'chib ketadi). Xabar
raqami qo'shiqlar ro'yxatida (lib["pullik_msg"]). Xabar yo'qolsa bo'sh baza O'ZI ochilmaydi — /tiklash so'raladi.
Yangilanishda ikki nusxa bir vaqtda ishlasa: /health javobidagi «X-Nusxa» kimga trafik ketayotganini ko'rsatadi,
eski nusxa saqlashni to'xtatadi, yangisi esa bazani birinchi mijoz xabarida o'qiydi."""
import asyncio
import html
import io
import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import aiohttp
from aiogram import BaseMiddleware, F
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramAPIError, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (BotCommand, BotCommandScopeChat, BufferedInputFile, CallbackQuery, InlineKeyboardButton,
                           InlineKeyboardMarkup, InputMediaDocument, KeyboardButton, Message, ReplyKeyboardMarkup)

import kalit

log = logging.getLogger("pullik")

BAZA = "pullik_baza.json"
ORDER_TTL = 24 * 3600
REGEN_MAX = 3
NARX_BOT, NARX_OZ = 2, 1         # 1 video narxi (jeton): botning Gemini kaliti bilan / mijozning o'z kaliti bilan
UZT = timezone(timedelta(hours=5))
FEATURES = [("hikoya", "🎬 Hikoya-video"), ("oddiy", "🎵 Oddiy video"), ("ovoz", "🗣 Gemini ovozi"),
            ("v916", "📐 9:16 (Reels)"), ("musiqa", "🎶 O‘z musiqasini qo‘yish"), ("qoshiq", "🎼 Sizning qo‘shiqlaringiz"),
            ("kalit", "🔑 O‘z Gemini kalitini ulash")]
BUTTONS = {"gtts": "ovoz", "regen": "hikoya", "regen_men": "hikoya", "plain": "oddiy", "pnext": "oddiy", "want_plain": "oddiy", "v916": "v916",
           "v916:p": "v916", "pvoice": "oddiy", "mown": "musiqa", "mown:p": "musiqa", "as_video": "musiqa"}
CLOSED_CB = ("up4k", "gt_", "db_", "mg_", "tts", "voice:", "tv")           # mijozga hech qachon ochilmaydi
CLOSED_CMD = {"4k", "sifat", "tayyor", "manga", "dublaj", "dublyaj", "ovozla", "tts", "ovoz"}
CFG = {"ochiq": False, "karta": "", "egasi": "", "aloqa": "", "sinov": 1, "birga": 2, "yangi": True, "adminlar": [],
       "paket": [[1, 1000], [10, 9000], [20, 18000], [50, 45000]], "narx_v": 1, "f": {k: True for k, _ in FEATURES}}

ME = secrets.token_hex(4)
D = None                        # setup() to'ldiradi
OWNER = 0
S: dict | None = None
MSG: int | None = None          # baza xabari
LOST = False                    # baza xabari yo'qolgan — egasi tiklashi kerak
FROZEN = False
VER = SAVED = 0
SAVE_LOCK, LOAD_LOCK = asyncio.Lock(), asyncio.Lock()
WAIT: dict[int, tuple] = {}     # admin → keyingi xabari nima uchun: ("reklama",) | ("xat", id) | ("tiklash",)
KWAIT: dict[int, float] = {}    # mijoz → /kalit bosilgan vaqt (keyingi xabari — kalit)
KEY_WAIT = 20 * 60
WORKING: dict[int, float] = {}  # hozir kinosi tahlil qilinayotgan mijozlar
_TASKS: set = set()
_alert_t: dict[str, float] = {}

B_MAKE, B_BUY, B_ME, B_HELP = "🎬 Video yasash", "💳 Jeton olish", "👤 Hisobim", "❓ Yordam"
MENU = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=B_MAKE), KeyboardButton(text=B_BUY)],
                                     [KeyboardButton(text=B_ME), KeyboardButton(text=B_HELP)]], resize_keyboard=True)


def esc(s):
    return html.escape(str(s), quote=False)


def som(n):
    return f"{int(n):,}".replace(",", " ") + " so‘m"


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in r]
                                                 for r in rows if r])


def _bg(coro):
    t = asyncio.create_task(coro)
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return t


# ---------------------------------------------------------------- bot.py chaqiradigan qoidalar

def owner(uid):
    return not D.owners or uid in D.owners


def admin(uid):
    return uid == OWNER or bool(S and uid in S["cfg"]["adminlar"])


def allowed(uid):
    """bot.py dagi hamma tekshiruv shu orqali: egasi yoki (bot ochiq bo'lsa) bloklanmagan mijoz."""
    if owner(uid):
        return True
    return bool(S and S["cfg"]["ochiq"] and str(uid) in S["users"] and not S["users"][str(uid)].get("blok"))


def on(uid, feature):
    return owner(uid) or bool(S and S["cfg"]["f"].get(feature))


def rows(uid, rr):
    """Tugmalardan mijozga yopiq funksiyalarni olib tashlaydi."""
    if owner(uid):
        return rr
    ok = [[(t, d) for t, d in r if not d.startswith(CLOSED_CB) and on(uid, BUTTONS.get(d, "")) or
           (d not in BUTTONS and not d.startswith(CLOSED_CB))] for r in rr]
    return [r for r in ok if r]


def _u(uid):
    return S["users"].get(str(uid))


def price(uid):
    """Shu mijozga 1 video necha jeton (o'z kaliti ulangan va ochiladigan bo'lsa — arzoni)."""
    return NARX_OZ if on(uid, "kalit") and kalit.unseal(_u(uid).get("g")) else NARX_BOT


def _held(uid):
    """Band jetonlar soni (eski yozuvda faqat vaqt turadi — u 1 jeton)."""
    v = S["band"].get(str(uid))
    return 0 if v is None else v[1] if isinstance(v, list) else 1


def rule(uid):
    """Narx qoidasi, mijozning holatiga qarab."""
    if not on(uid, "kalit"):
        return f"1 ta tayyor video = {NARX_BOT} jeton"
    if price(uid) == NARX_OZ:
        return f"1 ta tayyor video = {NARX_OZ} jeton (o‘z Gemini kalitingiz bilan)"
    return f"1 ta tayyor video = {NARX_BOT} jeton. O‘z Gemini kalitingizni ulasangiz, {NARX_OZ} jeton: /kalit"


def _short_kb(uid):
    key = [("🔑 O‘z kalitimni ulash", "p_key")] if on(uid, "kalit") and price(uid) != NARX_OZ else []
    return kb([("💳 Jeton olish", "p_buy")], key)


async def kino_ok(uid, old=None):
    """Yangi kino qabul qilishdan oldin: jeton yetadimi (eski kinoning qaytadigan jetoni bilan)."""
    if owner(uid):
        return True
    u = _u(uid)
    if u["j"] + (_held(uid) if _refundable(old) else 0) >= price(uid):
        return True
    await tell(uid, f"💰 Jetoningiz yetmaydi, sizda: <b>{u['j']}</b>.\n{rule(uid)}", reply_markup=_short_kb(uid))
    return False


def _hold(uid):
    """Video narxini band qiladi. True — band. Oldindan kami band bo'lsa (kalit olib tashlangan) — farqi qo'shiladi."""
    k, have = str(uid), _held(uid)
    need = price(uid) - have
    if need <= 0:
        return True
    if S["users"][k]["j"] < need:
        return False
    S["users"][k]["j"] -= need
    S["band"][k] = [int(time.time()), have + need]
    changed()
    _bg(save())
    return True


def _release(uid):
    """Band jetonlarni qaytaradi. Natija — nechta qaytdi."""
    n = _held(uid)
    if n:
        S["band"].pop(str(uid))
        S["users"][str(uid)]["j"] += n
        changed()
        _bg(save())
    return n


def _refundable(job):
    """Kinoga hali kuch sarflanmagan (tahlil tugamagan), ish xato bilan to'xtagan yoki bu keyingi video."""
    return job is None or not job.moments or getattr(job, "p_fail", False) or getattr(job, "p_done", False)


def kino_take(job):
    if not owner(job.uid):
        if not on(job.uid, "hikoya"):
            job.want = "plain"
        _hold(job.uid)


def dropped(job):
    n = _release(job.uid) if not owner(job.uid) and S and _refundable(job) else 0
    if n:
        _bg(tell(job.uid, f"💰 {n} jeton qaytarildi. Sizda: <b>{_u(job.uid)['j']}</b>"))


def failed(job):
    job.p_fail = True


async def video_start(job):
    """Yangi video yig'ishdan oldin. False — jeton yetmaydi (xabar yuborildi)."""
    if owner(job.uid) or _hold(job.uid):
        job.p_fail = False
        return True
    await tell(job.uid, f"💰 Yangi video uchun jetoningiz yetmaydi, sizda: <b>{_u(job.uid)['j']}</b>.\n{rule(job.uid)}\n\n"
                        "Tayyor videoning 9:16 yoki boshqa qo‘shiqli varianti bepul.", reply_markup=_short_kb(job.uid))
    return False


def video_done(job):
    """Video mijozga yetib bordi: band jeton sarflandi (variantlarda band jeton yo'q — bepul)."""
    if owner(job.uid) or not S:
        return
    job.p_done, job.p_fail = True, False
    n = _held(job.uid)
    if n:
        S["band"].pop(str(job.uid))
        u = _u(job.uid)
        u["ish"] = u.get("ish", 0) + 1
        changed()
        _bg(save())
        _bg(tell(job.uid, f"💰 {n} jeton sarflandi, qoldi: <b>{u['j']}</b>"))


async def regen_ok(job):
    if owner(job.uid):
        return True
    job.p_regen = getattr(job, "p_regen", 0) + 1
    if job.p_regen <= REGEN_MAX:
        return True
    await tell(job.uid, f"Bitta kinoga ko‘pi bilan {REGEN_MAX} marta yangi matn yoziladi. Matnni o‘zingiz o‘zgartirib "
                        "yuborishingiz mumkin ✏️")
    return False


async def enter(job, st):
    """Bir vaqtda ko'pi bilan cfg["birga"] ta mijoz kinosi tahlil qilinadi, qolganlari navbatda."""
    if owner(job.uid):
        return
    while len(WORKING) >= S["cfg"]["birga"]:
        await st.set("⏳ Navbatdasiz: hozir boshqa videolar tayyorlanyapti. O‘rin bo‘shashi bilan o‘zim boshlayman.")
        job.last = time.time()
        await asyncio.sleep(3)
    WORKING[job.uid] = time.time()


def leave(job):
    WORKING.pop(job.uid, None)


def idle_limit(uid):
    return 6 * 3600 if owner(uid) else 3600


# ---------------------------------------------------------------- baza

def new_db():
    return {"v": 1, "cfg": json.loads(json.dumps(CFG)), "users": {}, "orders": {}, "band": {}, "n": 0, "cheklar": []}


def check_db(d):
    if not (isinstance(d, dict) and all(isinstance(d.get(k), dict) for k in ("users", "orders", "cfg", "band"))):
        raise ValueError("bu bot bazasi emas")
    base = new_db()
    for k, v in base.items():
        d.setdefault(k, v)
    f = {**base["cfg"]["f"], **(d["cfg"].get("f") or {})}
    if not d["cfg"].get("narx_v"):       # 2026-12-24: egasi aytgan narxlar bir marta qo'yiladi, keyin /narx bilan o'zgaradi
        d["cfg"]["paket"] = base["cfg"]["paket"]
        changed()
    d["cfg"] = {**base["cfg"], **d["cfg"], "f": f}
    return d


def changed():
    global VER
    VER += 1


async def _serving():
    """Trafik shu nusxagami: True / False (boshqasiga) / None (bilib bo'lmadi yoki webhook yo'q)."""
    if not D.public_url:
        return None
    try:
        async with D.http().get(D.public_url + "/health", timeout=aiohttp.ClientTimeout(total=15)) as r:
            n = r.headers.get("X-Nusxa")
            return n == ME if n else None
    except Exception:
        return None


async def _read_doc(doc):
    buf = io.BytesIO()
    await D.bot.download(doc, destination=buf)
    return check_db(json.loads(buf.getvalue().decode("utf-8")))


async def _read_msg(mid):
    """Baza xabarini o'qiydi (Telegram'da xabarni raqami bilan o'qishning yo'li — o'ziga forward)."""
    f = await D.bot.forward_message(OWNER, OWNER, mid, disable_notification=True)
    try:
        return await _read_doc(f.document)
    finally:
        try:
            await D.bot.delete_message(OWNER, f.message_id)
        except Exception:
            pass


async def load():
    """Bazani bir marta o'qiydi. True — tayyor."""
    global LOST
    if S is not None:
        return True
    if LOST or not OWNER:
        return False
    async with LOAD_LOCK:
        if S is not None:
            return True
        if await _serving() is False:
            return False
        try:
            lib = await D.music.load(D.bot, OWNER, D.work_dir)
            if D.music.recovering(OWNER):
                await D.music.wait_ready(OWNER, 600)
            if lib.get("_tmp"):
                return False
            mid = lib.get("pullik_msg")
            if not mid:
                await _activate(new_db(), None)
                return True
            await _activate(await _read_msg(mid), mid)
            return True
        except TelegramAPIError as e:
            log.warning("pullik baza o'qilmadi: %r", e)
            if re.search(r"message to forward not found|message_id_invalid", str(e), re.I):
                LOST = True
                await tell(OWNER, "⚠️ Mijozlar bazasi xabari topilmadi (o‘chirilgan). Oxirgi «zaxira_….json» faylini "
                                  "tiklash uchun /tiklash ni bosing. Tiklanmaguncha bot mijozlarga yopiq.")
        except Exception as e:
            log.warning("pullik baza o'qilmadi: %r", e)
        return False


async def _activate(db, mid):
    global S, MSG, LOST
    back = {int(k): v[1] if isinstance(v, list) else 1 for k, v in db["band"].items() if k in db["users"]}
    for k, n in back.items():
        db["users"][str(k)]["j"] += n
    db["band"] = {}
    S, MSG, LOST = db, mid, False
    if back or not mid:
        changed()
    if back:
        await save()
        for uid, n in back.items():
            await tell(uid, f"⚠️ Server qayta ishga tushdi, videongiz to‘xtab qoldi. <b>{n} jeton qaytarildi</b>, kinoni "
                            "qaytadan yuboring.")
    log.info("pullik: baza tayyor — %d mijoz, %d buyurtma", len(S["users"]), len(S["orders"]))


async def save():
    """Bazani egasining chatiga yozadi. True — saqlandi."""
    global SAVED, MSG, FROZEN
    if S is None or FROZEN:
        return False
    want = VER
    async with SAVE_LOCK:
        if SAVED >= want:
            return True
        if await _serving() is False:
            FROZEN = True
            log.info("pullik: yangi nusxa ishlayapti — bu nusxa endi saqlamaydi")
            return False
        ver = VER
        f = BufferedInputFile(json.dumps(S, ensure_ascii=False, separators=(",", ":")).encode(), BAZA)
        cap = "🗄 Mijozlar va jetonlar bazasi. <b>Bu xabarni o‘chirmang.</b>"
        try:
            if MSG:
                try:
                    await D.bot.edit_message_media(InputMediaDocument(media=f, caption=cap, parse_mode="HTML"),
                                                   chat_id=OWNER, message_id=MSG)
                    SAVED = ver
                    return True
                except TelegramAPIError as e:
                    if not re.search(r"not found|can't be edited|message_id_invalid", str(e), re.I):
                        raise
            m = await D.bot.send_document(OWNER, f, caption=cap, disable_notification=True)
            MSG, SAVED = m.message_id, ver
            lib = await D.music.load(D.bot, OWNER, D.work_dir)
            lib["pullik_msg"] = MSG
            if lib.get("_tmp"):
                raise RuntimeError("qo'shiqlar ro'yxati o'qilmadi, baza raqami yozilmadi")
            await D.music.save_now(D.bot, OWNER)
            return True
        except Exception as e:
            SAVED = min(SAVED, ver - 1)
            log.warning("pullik baza saqlanmadi (qayta urinaman): %r", e)
            return False


async def commit():
    changed()
    return await save()


async def keeper():
    """Fonda: bazani o'qish (server yongach), saqlanmaganini saqlash, eskirgan buyurtmalar, kunlik zaxira."""
    await asyncio.sleep(120)
    while True:
        try:
            if await load() and not FROZEN:
                now = time.time()
                for k, o in list(S["orders"].items()):
                    if o["h"] == "yangi" and now - o["t"] > ORDER_TTL:
                        S["orders"].pop(k)
                        changed()
                d = str(datetime.now(UZT).date())
                if S.get("nusxa") != d and S["users"]:
                    await D.bot.send_document(OWNER, BufferedInputFile(json.dumps(S, ensure_ascii=False).encode(),
                                                                       f"zaxira_{d}.json"),
                                              caption="🗄 Mijozlar bazasining kunlik zaxirasi", disable_notification=True)
                    S["nusxa"] = d
                    changed()
                if VER > SAVED:
                    await save()
        except Exception as e:
            log.warning("pullik keeper: %r", e)
        await asyncio.sleep(20)


async def stop():
    if S and VER > SAVED:
        await asyncio.wait_for(save(), 8)


# ---------------------------------------------------------------- yordamchilar

async def tell(uid, text, **k):
    try:
        return await D.bot.send_message(uid, text, **k)
    except Exception as e:
        log.info("xabar yuborilmadi (%s): %r", uid, e)


async def alert(key, text):
    """Egasini ogohlantiradi, har mavzuda ko'pi bilan soatiga bir marta."""
    if time.time() - _alert_t.get(key, 0) > 3600:
        _alert_t[key] = time.time()
        await tell(OWNER, text)


def admins():
    return [OWNER] + [a for a in S["cfg"]["adminlar"] if a != OWNER]


def who(uid):
    u = _u(uid) or {}
    return f"{esc(u.get('n') or 'Mijoz')}" + (f" (@{esc(u['u'])})" if u.get("u") else "") + f"\nID: <code>{uid}</code>"


def contact():
    a = S["cfg"]["aloqa"]
    return f"\nSavol bo‘lsa: {esc(a)}" if a else ""


def ago(t):
    m = int((time.time() - (t or 0)) // 60)
    return "hozir" if m < 2 else f"{m} daq." if m < 60 else f"{m // 60} soat" if m < 1440 else f"{m // 1440} kun"


def touch(tg):
    u = _u(tg.id)
    if not u:
        u = S["users"][str(tg.id)] = {"j": int(S["cfg"]["sinov"]), "t": int(time.time()), "ish": 0, "n": tg.full_name,
                                      "u": tg.username}
        changed()
        _bg(save())
        if S["cfg"]["yangi"]:
            _bg(tell(OWNER, f"🆕 Yangi foydalanuvchi: {who(tg.id)}\nJami: {len(S['users'])}", disable_notification=True))
    if (u.get("n"), u.get("u")) != (tg.full_name, tg.username) or time.time() - u.get("k", 0) > 600:
        u["n"], u["u"], u["k"] = tg.full_name, tg.username, int(time.time())
        u.pop("ketdi", None)
        changed()
    return u


class Gate(BaseMiddleware):
    """Mijoz xabarlari uchun: bazani o'qiydi, foydalanuvchini yozib boradi, yopiq funksiyalarni to'xtatadi."""

    async def __call__(self, handler, event, data):
        tg = event.from_user
        if not D.owners or not tg or tg.is_bot:
            return await handler(event, data)
        is_msg = isinstance(event, Message)
        if owner(tg.id):
            if S is None:                      # egasining kinosi bazani kutib qolmasin; panel esa bazasiz ochilmaydi
                panel_ = (event.text or "").startswith("/admin") if is_msg else (event.data or "").startswith("p_")
                if panel_ and not await load():
                    text = ("⚠️ Baza topilmadi. Zaxira fayldan tiklash: /tiklash" if LOST else
                            "⏳ Baza hali o‘qilmadi, 1 daqiqadan keyin qayta urinib ko‘ring.")
                    return await (event.answer(text) if is_msg else event.answer(text, show_alert=True))
                if not panel_:
                    _bg(load())
            return await handler(event, data)
        ready = await load()

        async def say(text):
            return await (event.answer(text) if is_msg else event.answer(text, show_alert=True))
        chat = event.chat if is_msg else (event.message.chat if event.message else None)
        if not ready:
            return await say("🛠 Bot hozir ishga tushyapti. 1–2 daqiqadan keyin qayta urinib ko‘ring.")
        if not S["cfg"]["ochiq"] and not admin(tg.id):
            return await say(f"Bu bot hozir yopiq 🙂\nSizning ID: {tg.id}")
        if not chat or chat.type != "private":
            return
        if touch(tg).get("blok"):
            return
        if is_msg:
            cmd = re.match(r"/(\w+)", event.text or "")
            cap = event.caption or ""
            if cmd and cmd.group(1).lower() in CLOSED_CMD or re.match(r"\s*/?(4\s*k|dublaj|dublyaj|дубляж)\b", cap, re.I):
                return await say("Bu funksiya hozir ochiq emas. Kinodan video yasash uchun kinoni yuboring 🎬")
        else:
            d = event.data or ""
            f = BUTTONS.get(d) or BUTTONS.get(d.split(":")[0])
            if (d.startswith(CLOSED_CB) and d not in BUTTONS) or (f and not on(tg.id, f)):
                return await say("Bu funksiya hozir o‘chirilgan.")
        token = kalit.enter(tg.id, _u(tg.id).get("g"), on(tg.id, "kalit"))
        try:
            return await handler(event, data)
        finally:
            kalit.leave(token)


# ---------------------------------------------------------------- mijoz

def welcome(uid):
    f = S["cfg"]["f"]
    how = []
    if f["hikoya"]:
        how.append("🎬 <b>Hikoya-video</b>: kinoning qisqa mazmunini o‘zbekcha yozaman, "
                   + ("Gemini ovozida yoki " if f["ovoz"] else "") + "sizning ovozingiz bilan video qilaman.")
    if f["oddiy"]:
        how.append("🎵 <b>Oddiy video</b>: eng qiziq sahnani qirqib, qo‘shiq qo‘yaman.")
    return ("👋 <b>Kinodan Instagram uchun qisqa video yasayman</b>\n\n" + "\n".join(how) +
            f"\n\n💰 {rule(uid)}\nSizda: <b>{_u(uid)['j']}</b> jeton\n\nBoshlash uchun kinoni fayl qilib "
            "yuboring yoki kanaldan forward qiling 👇")


async def c_start(m: Message):
    await m.answer(welcome(m.from_user.id), reply_markup=MENU)


async def c_make(m: Message):
    await m.answer(f"🎬 Kinoni fayl qilib yuboring yoki kanaldan forward qiling (2 GB gacha).\n"
                   f"💰 Sizda <b>{_u(m.from_user.id)['j']}</b> jeton. {rule(m.from_user.id)}")


async def c_me(m: Message):
    u = _u(m.from_user.id)
    band = f"\n⏳ Tayyorlanayotgan video uchun band: {_held(m.from_user.id)}" if _held(m.from_user.id) else ""
    key = ("" if not on(m.from_user.id, "kalit") else
           "\n🔑 Gemini: " + ("o‘z kalitingiz ulangan ✅" if kalit.own() else "botning umumiy kaliti"))
    await m.answer(f"👤 <b>Hisobingiz</b>\n\n💰 Jeton: <b>{u['j']}</b>{band}\n🎞 {rule(m.from_user.id)}\n🎬 Yasalgan videolar: {u.get('ish', 0)}{key}\n"
                   f"ID: <code>{m.from_user.id}</code>",
                   reply_markup=kb([("💳 Jeton olish", "p_buy")],
                                   [("🔑 Gemini kaliti", "p_key")] if on(m.from_user.id, "kalit") else []))


async def c_help(m: Message):
    voice = "\n• /diktor: Gemini diktorining ovozi va ohangini tanlash." if S["cfg"]["f"]["ovoz"] else ""
    await m.answer("❓ <b>Yordam</b>\n\n1. Kinoni yuboring, nomi va kodini yozing (kod kerak bo‘lmasa, «Kodsiz» tugmasi "
                   "chiqadi).\n2. Hikoya yoki oddiy videoni tanlang.\n3. Tayyor video va Instagram tavsifini olasiz.\n\n"
                   f"💰 <b>Jeton qoidasi</b>\n• {rule(m.from_user.id)}\n• 9:16 varianti va qo‘shiqni almashtirish "
                   "bepul, yangi sahna yoki yangi ovoz bilan video — yana shu narx.\n• Xato chiqib video bo‘lmasa, jeton "
                   "qaytadi.\n• Kino tahlil qilib bo‘lingandan keyin o‘zingiz bekor qilsangiz, jeton qaytmaydi."
                   + voice + ("\n• /kalit: o‘zingizning bepul Gemini kalitingizni ulash. Botning kunlik limiti tugasa ham "
                              "ishlayverasiz." if S["cfg"]["f"]["kalit"] else "") +
                   "\n• /bekor: ishni to‘xtatish.\n\n⚠️ Faqat foydalanishga huquqingiz bor videolarni yuboring."
                   + contact())


def diktor_kb(st):
    o = D.ovoz
    items = [(("✅ " if n == st["v"] else "👨 " if sex == "erkak" else "👩 ") + f"{n} — {d.split(',')[0]}", f"p_v:{n}")
             for n, sex, d in o.VOICES]
    st_items = [(("✅ " if k == st["s"] else "") + n, f"p_s:{k}") for k, n, _ in o.STYLES]
    return kb(*[items[i:i + 2] for i in range(0, len(items), 2)],
              *[st_items[i:i + 3] for i in range(0, len(st_items), 3)])


async def c_diktor(m: Message):
    if not on(m.from_user.id, "ovoz"):
        return await m.answer("Gemini ovozi hozir o‘chirilgan.")
    await m.answer("🗣 Videongizni kim va qanday ohangda o‘qisin?",
                   reply_markup=diktor_kb(await D.ovozbot.get_settings(m.chat.id)))


async def on_diktor(c: CallbackQuery):
    st = await D.ovozbot.get_settings(c.from_user.id)
    key, val = c.data[2], c.data.split(":", 1)[1]
    st = D.ovoz.norm_settings({**st, key: val})
    await D.ovozbot.save_settings(c.from_user.id, st)
    await c.answer("✅ Saqlandi")
    try:
        await c.message.edit_reply_markup(reply_markup=diktor_kb(st))
    except TelegramAPIError:
        pass


# ---------------------------------------------------------------- mijozning o'z Gemini kaliti

KEY_HELP = ("🔑 <b>O‘z Gemini kalitingizni ulash</b>\n\nUlasangiz, videolaringiz o‘zingizning bepul limitingizdan "
            "yasaladi: botning umumiy limiti tugasa ham kutmaysiz. "
            f"1 video {NARX_BOT} emas, {NARX_OZ} jeton bo‘ladi.\n\n"
            "1. Brauzerda <b>aistudio.google.com/apikey</b> ni oching va Google hisobingiz bilan kiring.\n"
            "2. «Create API key» ni bosing va kalitni nusxalang.\n"
            "3. Kalitni shu yerga yuboring.\n\n"
            "🔒 Kalit yozilgan xabaringizni darrov o‘chiraman, kalit bazada shifrlangan holda turadi va faqat sizning "
            "videolaringiz uchun ishlatiladi. Istagan paytda olib tashlaysiz.\n\nBekor qilish: /bekor")


async def _key_menu(uid):
    if not on(uid, "kalit"):
        return await tell(uid, "Bu funksiya hozir o‘chirilgan.")
    if kalit.own():
        KWAIT.pop(uid, None)
        return await tell(uid, "🔑 O‘z Gemini kalitingiz ulangan ✅\nVideolaringiz shu kalitning limitidan yasaladi.",
                          reply_markup=kb([("🔁 Boshqa kalit ulash", "p_knew")], [("🗑 Kalitni olib tashlash", "p_kdel")]))
    KWAIT[uid] = time.time()
    await tell(uid, KEY_HELP, disable_web_page_preview=True)


async def c_key(m: Message, command: CommandObject):
    if (command.args or "").strip() and on(m.from_user.id, "kalit"):
        return await _key_take(m, command.args.strip())
    await _key_menu(m.from_user.id)


async def on_key_cb(c: CallbackQuery):
    uid = c.from_user.id
    await c.answer()
    if c.data == "p_key":
        return await _key_menu(uid)
    if c.data == "p_knew":
        if on(uid, "kalit"):
            KWAIT[uid] = time.time()
            await tell(uid, KEY_HELP, disable_web_page_preview=True)
        return
    await _key_del(uid)


async def _key_del(uid):
    KWAIT.pop(uid, None)
    had = _u(uid).pop("g", None)
    if had:
        await commit()
    await tell(uid, "🗑 Kalitingiz olib tashlandi. Endi botning umumiy kaliti ishlatiladi: "
               f"1 video = {NARX_BOT} jeton." if had else
               "Sizda ulangan kalit yo‘q. Ulash: /kalit")


async def c_key_del(m: Message):
    await _key_del(m.from_user.id)


async def c_key_cancel(m: Message):
    """/bekor: faqat kalit kutish to'xtaydi — ketayotgan kino ishi (va jetoni) yo'qolmasin."""
    KWAIT.pop(m.from_user.id, None)
    await m.answer("❌ Kalit ulash bekor qilindi.")


def is_key_msg(m: Message):
    """/kalit dan keyingi xabar yoki o'zi yuborilgan aniq Gemini kaliti."""
    t = (m.text or "").strip()
    if not t or t.startswith("/") or t in (B_MAKE, B_BUY, B_ME, B_HELP) or not on(m.from_user.id, "kalit"):
        return False
    return time.time() - KWAIT.get(m.from_user.id, 0) < KEY_WAIT or bool(kalit.SURE.fullmatch(t))


async def on_key_msg(m: Message):
    await _key_take(m, m.text.strip())


async def _key_take(m: Message, text):
    uid = m.from_user.id
    key = re.sub(r"\s+", "", text).strip("\"'`«»")
    if not kalit.SHAPE.fullmatch(key):
        return await m.answer("Bu Gemini kalitiga o‘xshamaydi. Kalit odatda <code>AIza</code> yoki <code>AQ.</code> bilan "
                              "boshlanadi. To‘liq nusxalab yuboring yoki /bekor bosing.")
    try:
        await m.delete()
        note = "\n\n🔒 Kalit yozilgan xabaringiz o‘chirildi."
    except TelegramAPIError:
        note = "\n\n⚠️ Kalit yozilgan xabaringizni o‘zingiz o‘chirib tashlang."
    res = await kalit.check(D.http(), key)
    if res != "ok":
        KWAIT[uid] = time.time()
        return await tell(uid, ("❌ Google bu kalitni qabul qilmadi. To‘liq nusxalanganini tekshirib, qaytadan yuboring."
                                if res == "xato" else "⚠️ Google hozir javob bermadi. Birozdan keyin qayta yuboring.") + note)
    KWAIT.pop(uid, None)
    _u(uid)["g"] = kalit.seal(key)
    await commit()
    await tell(uid, "✅ Gemini kalitingiz ulandi. Keyingi videolaringiz shu kalit bilan yasaladi: "
                    f"1 video = {NARX_OZ} jeton.\nOlib tashlash: "
                    "/kalit_ochir" + note)


# ---------------------------------------------------------------- to'lov

def my_order(uid):
    if not S:
        return None, None
    return next(((k, o) for k, o in S["orders"].items() if o["u"] == uid and o["h"] in ("yangi", "chek")), (None, None))


async def show_packs(uid):
    cfg = S["cfg"]
    if not cfg["karta"]:
        await alert("karta", "⚠️ Mijoz jeton olmoqchi, lekin karta kiritilmagan: /karta")
        return await tell(uid, "💳 Jeton sotish hali ochilmagan. Tez orada ishga tushadi." + contact())
    k, o = my_order(uid)
    if o and o["h"] == "chek":
        return await tell(uid, f"⏳ #{k} buyurtma chekini admin tekshiryapti. Tasdiqlangach jeton tushadi." + contact())
    await tell(uid, f"💳 <b>Jeton paketlari</b>\n{rule(uid)}",
               reply_markup=kb(*[[(f"{n} jeton — {som(p)}", f"p_pk:{n}:{p}")] for n, p in cfg["paket"]]))


async def c_buy(m: Message):
    await show_packs(m.from_user.id)


async def on_buy(c: CallbackQuery):
    await c.answer()
    await show_packs(c.from_user.id)


async def on_pack(c: CallbackQuery):
    uid, cfg = c.from_user.id, S["cfg"]
    n, p = map(int, c.data.split(":")[1:])
    if [n, p] not in cfg["paket"] or not cfg["karta"]:
        await c.answer("Narxlar yangilangan", show_alert=True)
        return await show_packs(uid)
    k, o = my_order(uid)
    if o and o["h"] == "chek":
        return await c.answer("Oldingi chekingiz hali tekshirilyapti ⏳", show_alert=True)
    if o:
        S["orders"].pop(k)
    # summa har ochiq buyurtmada boshqacha — kartaga tushgan pul kimniki ekani bilinadi
    used = {x["s"] for x in S["orders"].values() if x["h"] in ("yangi", "chek")}
    S["n"] += 1
    s = p + S["n"] % 90 + 1
    while s in used:
        s += 1
    k = str(S["n"])
    S["orders"][k] = {"u": uid, "j": n, "s": s, "h": "yangi", "t": int(time.time())}
    await c.answer()
    await commit()
    await tell(uid, f"🧾 <b>Buyurtma #{k}</b>: {n} jeton\n\n1. Shu kartaga <b>aynan {som(s)}</b> o‘tkazing:\n"
                    f"<code>{esc(cfg['karta'])}</code>\n{esc(cfg['egasi'])}\n\n2. Chek skrinshotini yoki PDF faylini shu "
                    "yerga yuboring.\n\nSummani yaxlitlamang, to‘lovingizni shu raqamdan taniymiz. Admin tekshirgach "
                    "jeton tushadi.", reply_markup=kb([("❌ Buyurtmani bekor qilish", f"p_ox:{k}")]))


async def on_order_cancel(c: CallbackQuery):
    k = c.data.split(":")[1]
    o = S["orders"].get(k)
    if not (o and o["u"] == c.from_user.id and o["h"] == "yangi"):
        return await c.answer("Bu buyurtmani endi bekor qilib bo‘lmaydi", show_alert=True)
    S["orders"].pop(k)
    changed()
    await c.answer("Bekor qilindi")
    await c.message.edit_text("❌ Buyurtma bekor qilindi.")


def order_text(k, o):
    return f"🧾 <b>Buyurtma #{k}</b>\n👤 {who(o['u'])}\n📦 {o['j']} jeton\n💵 <b>{som(o['s'])}</b>"


def order_kb(k):
    return kb([("✅ Tasdiqlash", f"p_ok:{k}"), ("❌ Rad etish", f"p_rad:{k}")])


def is_receipt(m: Message):
    """Chek: ochiq buyurtmasi bor odam yuborgan rasm yoki PDF."""
    d = m.document
    return bool(my_order(m.from_user.id)[1]) and bool(
        m.photo or (d and re.match(r"image/|application/pdf", d.mime_type or "")))


async def on_receipt(m: Message):
    k, o = my_order(m.from_user.id)
    if o["h"] == "chek":
        return await m.answer(f"⏳ #{k} buyurtma chekini oldik, admin tekshiryapti.")
    fid = (m.photo[-1] if m.photo else m.document).file_unique_id
    o["h"] = "chek"
    warn = "\n\n⚠️ <b>Diqqat: aynan shu chek oldin ham yuborilgan!</b>" if fid in S["cheklar"] else ""
    cap = order_text(k, o) + warn + "\n\nTasdiqlashdan oldin pul <b>kartaga tushganini bank ilovasidan</b> tekshiring."
    sent = 0
    for a in admins():
        try:
            await D.bot.copy_message(a, m.chat.id, m.message_id, caption=cap, parse_mode="HTML",
                                     reply_markup=order_kb(k))
            sent += 1
        except Exception as e:
            log.warning("chek adminga yuborilmadi (%s): %r", a, e)
    if not sent:
        o["h"] = "yangi"
        return await m.answer("❌ Chek adminga yetmadi. Birozdan keyin qayta yuboring.")
    S["cheklar"] = (S["cheklar"] + [fid])[-3000:]
    await commit()
    await m.answer(f"✅ Chek qabul qilindi (#{k}). Admin tekshirgach, <b>{o['j']} jeton</b> tushadi va xabar beraman."
                   + contact())


async def on_photo(m: Message):
    await m.answer("To‘lov cheki bo‘lsa, avval «💳 Jeton olish» dan paketni tanlang. Video uchun esa kinoni yuboring 🎬")


async def on_decide(c: CallbackQuery):
    act, k = c.data[2:].split(":")
    o = S["orders"].get(k)
    if not o or o["h"] != "chek":
        return await c.answer("Bu buyurtma hal qilingan: " + ({"ok": "tasdiqlangan", "rad": "rad etilgan"}
                                                              .get((o or {}).get("h"), "topilmadi")), show_alert=True)
    o["h"], o["q"], o["kim"] = act, int(time.time()), c.from_user.id
    u = _u(o["u"])
    if act == "ok":
        u["j"] += o["j"]
    saved = await commit()
    await c.answer("✅ Jeton berildi" if act == "ok" else "❌ Rad etildi")
    res = order_text(k, o) + ("\n\n✅ <b>Tasdiqlandi</b>" if act == "ok" else "\n\n❌ <b>Rad etildi</b>")
    if not saved:
        res += "\n⚠️ Baza hali saqlanmadi, qayta urinyapman."
    try:
        if c.message.photo or c.message.document:
            await c.message.edit_caption(caption=res)
        else:
            await c.message.edit_text(res)
    except TelegramAPIError:
        pass
    if act == "ok":
        await tell(o["u"], f"🎉 To‘lov tasdiqlandi! <b>{o['j']} jeton</b> qo‘shildi, sizda: <b>{u['j']}</b>\n"
                           "Kinoni yuborishingiz mumkin 🎬")
    else:
        await tell(o["u"], f"❌ #{k} buyurtma cheki tasdiqlanmadi: to‘lov topilmadi yoki summa mos kelmadi." + contact())


# ---------------------------------------------------------------- admin panel

def panel():
    c = S["cfg"]
    busy = len(WORKING)
    wait = sum(o["h"] == "chek" for o in S["orders"].values())
    pk = ", ".join(f"{n} ta = {som(p)}" for n, p in c["paket"])
    text = ("🔧 <b>Admin panel</b>\n\n"
            f"Holati: {'🔓 boshqalarga ochiq' if c['ochiq'] else '🔒 faqat siz uchun'}\n"
            f"👥 Foydalanuvchilar: {len(S['users'])} (hozir ishlayapti: {busy})\n🧾 Kutayotgan cheklar: {wait}\n"
            f"💳 Karta: {'<code>' + esc(c['karta']) + '</code> ' + esc(c['egasi']) if c['karta'] else '❗️ kiritilmagan'}\n"
            f"📦 Paketlar: {pk}\n🎁 Yangi odamga bepul: {c['sinov']} jeton\n"
            f"☎️ Aloqa: {esc(c['aloqa'] or 'yo‘q')}\n\n"
            "/karta <i>raqam Ism Familiya</i>\n/narx <i>1=1000 10=9000</i>\n/sinov <i>1</i>\n/aloqa <i>@username</i>\n"
            "/jeton <i>ID 5</i> (-5 — ayirish)\n/admin_qosh <i>ID</i>, /admin_olish <i>ID</i>")
    return text, kb(
        [("🔒 Boshqalarga yopish" if c["ochiq"] else "🔓 Boshqalarga ochish", "p_a:ochiq")],
        [("👥 Foydalanuvchilar", "p_us:0"), ("📊 Hisobot", "p_a:hisobot")],
        [("🧾 Cheklar", "p_a:cheklar"), ("📣 Reklama yuborish", "p_a:reklama")],
        [("⚙️ Funksiyalar", "p_a:funksiya"), (f"🚦 Birga: {c['birga']} ta kino", "p_a:birga")],
        [(("🔔" if c["yangi"] else "🔕") + " Yangi odam kelsa xabar berish", "p_a:yangi")])


def func_kb():
    f = S["cfg"]["f"]
    return kb(*[[(("🟢 " if f[k] else "🔴 ") + n, f"p_f:{k}")] for k, n in FEATURES], [("⬅️ Orqaga", "p_a:panel")])


async def edit(c, text, markup=None):
    try:
        await c.message.edit_text(text, reply_markup=markup)
    except TelegramAPIError as e:
        if "not modified" not in str(e).lower():
            await tell(c.from_user.id, text, reply_markup=markup)


async def a_panel(m: Message):
    t, k = panel()
    await m.answer(t, reply_markup=k)


def report():
    now = datetime.now(UZT)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def line(name, t0):
        ok = [o for o in S["orders"].values() if o["h"] == "ok" and o.get("q", 0) >= t0]
        return f"{name}: {len(ok)} ta, <b>{som(sum(o['s'] for o in ok))}</b>"
    us = list(S["users"].values())
    act = [sum(time.time() - u.get("k", 0) < d * 86400 for u in us) for d in (1, 7)]
    return ("📊 <b>Hisobot</b>\n\n💵 <b>Sotuv</b>\n" + "\n".join([
        line("Bugun", day.timestamp()), line("Shu oy", day.replace(day=1).timestamp()), line("Jami", 0)]) +
        f"\n\n👥 <b>Odamlar</b>\nJami: {len(us)}\nOxirgi 24 soatda kirgan: {act[0]}\nOxirgi 7 kunda: {act[1]}\n"
        f"Botni bloklagan: {sum(bool(u.get('ketdi')) for u in us)}\n"
        f"🔑 O‘z Gemini kaliti bilan: {sum(bool(u.get('g')) for u in us)}\n\n🎬 Yasalgan videolar: "
        f"{sum(u.get('ish', 0) for u in us)}\n💰 Odamlardagi jeton: {sum(u['j'] for u in us)}")


def users_page(p):
    us = sorted(S["users"].items(), key=lambda x: -x[1].get("k", 0))
    pages = max(1, (len(us) + 9) // 10)
    p = max(0, min(p, pages - 1))
    part = us[p * 10:p * 10 + 10]
    lines = []
    for i, (k, u) in enumerate(part, p * 10 + 1):
        mark = "🚫" if u.get("blok") else "⚙️" if k in S["band"] else "👤"
        lines.append(f"{i}. {mark} {esc(u.get('n') or '?')}" + (f" @{esc(u['u'])}" if u.get("u") else "") +
                     f"\n    💰 {u['j']} · 🎬 {u.get('ish', 0)} · oxirgi: {ago(u.get('k'))}")
    btn = [(str(i), f"p_u:{k}:{p}") for i, (k, _) in enumerate(part, p * 10 + 1)]
    nav = ([("⬅️", f"p_us:{p - 1}")] if p else []) + ([("➡️", f"p_us:{p + 1}")] if p < pages - 1 else [])
    return (f"👥 <b>Foydalanuvchilar</b>: {len(us)} (sahifa {p + 1}/{pages})\n⚙️ — hozir video yasatyapti\n\n"
            + ("\n".join(lines) or "Hali hech kim yo‘q.") + "\n\nBatafsil ko‘rish uchun raqamini bosing.",
            kb(btn[:5], btn[5:], nav, [("🔄 Yangilash", f"p_us:{p}"), ("⬅️ Panel", "p_a:panel")]))


def user_card(k, p):
    u = S["users"][k]
    paid = [o for o in S["orders"].values() if str(o["u"]) == k and o["h"] == "ok"]
    job = D.jobs.get(int(k))
    now = f"\n⚙️ Hozir: «{esc(job.name or job.file_name)}»" if job and k in S["band"] else ""
    return (f"👤 {who(k)}\n\n💰 Jeton: <b>{u['j']}</b>\n🎬 Yasalgan videolar: {u.get('ish', 0)}\n"
            f"💵 To‘lagan: {som(sum(o['s'] for o in paid))} ({len(paid)} marta)\n"
            f"📅 Kelgan: {datetime.fromtimestamp(u['t'], UZT):%d.%m.%Y}\n🕐 Oxirgi marta: {ago(u.get('k'))}"
            f"{now}" + ("\n🔑 O‘z Gemini kalitini ulagan" if u.get("g") else "") + ("\n🚫 <b>Bloklangan</b>" if u.get("blok") else ""),
            kb([("+1 jeton", f"p_g:{k}:{p}:1"), ("+5", f"p_g:{k}:{p}:5"), ("−1", f"p_g:{k}:{p}:-1")],
               [("✅ Blokdan chiqarish" if u.get("blok") else "🚫 Bloklash", f"p_b:{k}:{p}"), ("✉️ Xabar yozish", f"p_x:{k}")],
               [("⬅️ Ro‘yxat", f"p_us:{p}")]))


async def give(k, n):
    u = S["users"][k]
    n = max(n, -u["j"])
    u["j"] += n
    await commit()
    if n > 0:
        await tell(int(k), f"🎁 Sizga <b>{n} jeton</b> qo‘shildi. Hozir: <b>{u['j']}</b>")
    return n


async def on_admin_cb(c: CallbackQuery):
    if not await load():
        return await c.answer("Baza hali o‘qilmadi, 1 daqiqadan keyin urinib ko‘ring", show_alert=True)
    act, _, rest = c.data[2:].partition(":")
    a = rest.split(":")
    cfg = S["cfg"]
    if act in ("ok", "rad"):
        return await on_decide(c)
    if act == "us":
        await c.answer()
        return await edit(c, *users_page(int(a[0])))
    if act in ("u", "g", "b", "x") and a[0] not in S["users"]:
        return await c.answer("Topilmadi", show_alert=True)
    if act == "u":
        await c.answer()
        return await edit(c, *user_card(a[0], int(a[1])))
    if act == "g":
        n = await give(a[0], int(a[2]))
        await c.answer(f"{n:+d} jeton")
        return await edit(c, *user_card(a[0], int(a[1])))
    if act == "b":
        u = S["users"][a[0]]
        if int(a[0]) in admins():
            return await c.answer("Adminni bloklab bo‘lmaydi", show_alert=True)
        u["blok"] = not u.get("blok")
        await commit()
        await c.answer("🚫 Bloklandi" if u["blok"] else "✅ Blokdan chiqdi")
        return await edit(c, *user_card(a[0], int(a[1])))
    if act == "x":
        WAIT[c.from_user.id] = ("xat", int(a[0]))
        await c.answer()
        return await tell(c.from_user.id, f"✉️ {who(a[0])}\n\nUnga yuboriladigan xabarni yozing. Bekor qilish: /bekor")
    if act == "f":
        cfg["f"][a[0]] = not cfg["f"][a[0]]
        if not (cfg["f"]["hikoya"] or cfg["f"]["oddiy"]):
            cfg["f"][a[0]] = True
            return await c.answer("Kamida bitta video turi yoqiq turishi kerak", show_alert=True)
        await commit()
        await c.answer("🟢 Yoqildi" if cfg["f"][a[0]] else "🔴 O‘chirildi")
        return await edit(c, FUNC_TEXT, func_kb())
    if act == "ad":
        return await ad_go(c, int(a[0]))
    what = a[0]
    if what == "funksiya":
        await c.answer()
        return await edit(c, FUNC_TEXT, func_kb())
    if what == "hisobot":
        await c.answer()
        return await edit(c, report(), kb([("⬅️ Panel", "p_a:panel")]))
    if what == "reklama":
        WAIT[c.from_user.id] = ("reklama",)
        await c.answer()
        return await tell(c.from_user.id, "📣 Reklamani yuboring: matn, rasm yoki video (izohi bilan). Avval qanday "
                                          "ko‘rinishini ko‘rsataman, tasdiqlaganingizdan keyin hammaga ketadi.\n"
                                          "Bekor qilish: /bekor")
    if what == "cheklar":
        await c.answer()
        rr = [(k, o) for k, o in S["orders"].items() if o["h"] == "chek"]
        if not rr:
            return await tell(c.from_user.id, "Kutayotgan chek yo‘q ✅")
        for k, o in rr[:20]:
            await tell(c.from_user.id, order_text(k, o) + "\n\nChek rasmi yuqorida, shu raqamli xabarda.",
                       reply_markup=order_kb(k))
        return
    if what == "ochiq":
        cfg["ochiq"] = not cfg["ochiq"]
        await c.answer("🔓 Bot boshqalarga ochildi" if cfg["ochiq"] else "🔒 Bot faqat siz uchun", show_alert=True)
    elif what == "birga":
        cfg["birga"] = cfg["birga"] % 5 + 1
        await c.answer(f"Bir vaqtda {cfg['birga']} ta kino" + (". Bepul serverda xotira yetmasligi mumkin!"
                                                              if cfg["birga"] > 2 else ""), show_alert=cfg["birga"] > 2)
    elif what == "yangi":
        cfg["yangi"] = not cfg["yangi"]
        await c.answer("🔔 Yoqildi" if cfg["yangi"] else "🔕 O‘chirildi")
    else:
        await c.answer()
        return await edit(c, *panel())
    await commit()
    await edit(c, *panel())


FUNC_TEXT = ("⚙️ <b>Boshqalar uchun funksiyalar</b>\n\nBosib yoqing yoki o‘chiring. Sizda hammasi doim ishlaydi.\n"
             "«Sizning qo‘shiqlaringiz»: qo‘shig‘i yo‘q odamning videosiga sizning ro‘yxatingizdan qo‘yiladi.\n"
             "«O‘z Gemini kalitini ulash»: odam /kalit bilan o‘z kalitini ulasa, sizning Gemini limitingiz ketmaydi.\n"
             "4K, manga, dublaj va /ovozla boshqalarga yopiq.")


async def on_admin_wait(m: Message):
    """Admin «reklama», «xabar yozish» yoki /tiklash dan keyin yuborgan xabar."""
    w = WAIT.pop(m.from_user.id)
    if (m.text or "").startswith("/"):
        if m.text.startswith("/bekor"):
            return await m.answer("❌ Bekor qilindi.")
        raise SkipHandler()                   # boshqa buyruq bosildi — u o'z yo'liga ketadi
    if w[0] == "buyruq":
        if await ASK[w[1]][0](m, CommandObject(command=w[1], args=(m.text or "").strip() or "?")) is not None:
            WAIT.setdefault(m.from_user.id, w)   # noto'g'ri yozildi — yana kutamiz
        return
    if w[0] == "tiklash":
        try:
            db = await _read_doc(m.document)
        except Exception as e:
            return await m.answer(f"❌ Bu faylni o‘qib bo‘lmadi: {esc(e)}")
        async with LOAD_LOCK:
            await _activate(db, None)
            changed()
        ok = await save()
        return await m.answer(f"✅ Baza tiklandi: {len(S['users'])} odam." + ("" if ok else " Hali saqlanmadi, qayta urinyapman."))
    if w[0] == "xat":
        try:
            await m.copy_to(w[1])
            return await m.answer("✅ Xabar yuborildi.")
        except TelegramAPIError as e:
            return await m.answer(f"❌ Yuborilmadi: {esc(e)}")
    n = len(targets())
    await m.answer("👇 Reklama shunday ko‘rinadi:")
    p = await m.copy_to(m.chat.id)
    await m.answer(f"📣 Shu xabarni <b>{n} kishiga</b> yuboraymi?",
                   reply_markup=kb([(f"✅ {n} kishiga yuborish", f"p_ad:{p.message_id}"), ("❌ Yo‘q", "p_a:panel")]))


def targets():
    return [int(k) for k, u in S["users"].items() if not u.get("blok") and not u.get("ketdi")]


async def ad_go(c, mid):
    src, ids = c.from_user.id, targets()
    await c.answer()
    try:   # tugma darhol olinadi — ikki marta bosilsa ikki marta ketmasin
        await c.message.edit_text(f"📣 Yuborilyapti: {len(ids)} kishi…", reply_markup=None)
    except TelegramAPIError:
        return

    async def go():
        ok = bad = 0
        for uid in ids:
            for _ in range(2):
                try:
                    await D.bot.copy_message(uid, src, mid)
                    ok += 1
                except TelegramRetryAfter as e:
                    await asyncio.sleep(e.retry_after + 1)
                    continue
                except TelegramForbiddenError:
                    bad += 1
                    S["users"][str(uid)]["ketdi"] = True
                except Exception as e:
                    bad += 1
                    log.info("reklama ketmadi (%s): %r", uid, e)
                break
            await asyncio.sleep(0.05)
        await commit()
        await edit(c, f"📣 Reklama yuborildi: {ok} kishi ✅" + (f"\nYetib bormadi: {bad} (botni bloklagan)" if bad else ""))
    _bg(go())


async def ask_value(m, command):
    """Buyruq yolg'iz o'zi bosilsa — qiymatni keyingi xabarda so'raydi. True — so'raldi."""
    if (command.args or "").strip():
        return False
    WAIT[m.from_user.id] = ("buyruq", command.command)
    await m.answer(ASK[command.command][1] + "\n\nBekor qilish: /bekor")
    return True


async def a_card(m: Message, command: CommandObject):
    if await ask_value(m, command):
        return
    d = re.match(r"\s*((?:\d[ -]?){16})(?!\d)\s*(.*)", command.args or "")
    if not d:
        return await m.answer("Karta raqami 16 xonali bo‘lishi kerak. Masalan:\n<code>0000 0000 0000 0000 Ism Familiya</code>")
    x = re.sub(r"\D", "", d.group(1))
    S["cfg"]["karta"] = " ".join(x[i:i + 4] for i in range(0, 16, 4))
    S["cfg"]["egasi"] = d.group(2).strip()[:60]
    await commit()
    await m.answer(f"✅ Mijozlarga shu ko‘rinadi:\n<code>{S['cfg']['karta']}</code>\n{esc(S['cfg']['egasi'])}\n\n"
                   "Raqamni yana bir marta tekshiring.")


async def a_price(m: Message, command: CommandObject):
    if await ask_value(m, command):
        return
    args = (command.args or "").split()
    g = [re.fullmatch(r"([1-9]\d{0,3})=(\d{3,8})", a) for a in args]
    if not args or not all(g) or len(args) > 8:
        return await m.answer("Shunday yozing: <code>1=1000 10=9000 20=18000</code>\n(jeton soni = narxi, so‘mda)")
    S["cfg"]["paket"] = sorted([int(x[1]), int(x[2])] for x in g)
    await commit()
    await m.answer("✅ Yangi narxlar:\n" + "\n".join(f"• {n} jeton — {som(p)}" for n, p in S["cfg"]["paket"]))


async def a_trial(m: Message, command: CommandObject):
    if await ask_value(m, command):
        return
    if not re.fullmatch(r"\d{1,2}", command.args or ""):
        return await m.answer("Faqat raqam yozing, masalan <code>1</code> (0 — bepul sinovsiz)")
    S["cfg"]["sinov"] = int(command.args)
    await commit()
    await m.answer(f"✅ Yangi odamga {command.args} jeton bepul.")


async def a_contact(m: Message, command: CommandObject):
    if await ask_value(m, command):
        return
    a = (command.args or "").strip()[:64]
    S["cfg"]["aloqa"] = "" if re.fullmatch(r"\?|yo.?q", a, re.I) else a
    await commit()
    await m.answer(f"✅ Aloqa: {esc(S['cfg']['aloqa'] or 'olib tashlandi')}")


ASK = {"karta": (a_card, "💳 Karta raqami va egasining ismini yozing. Masalan:\n<code>0000 0000 0000 0000 Ism Familiya</code>"),
       "narx": (a_price, "📦 Paketlarni yozing: jeton soni = narxi. Masalan:\n<code>1=1000 10=9000 20=18000 50=45000</code>"),
       "sinov": (a_trial, "🎁 Yangi odamga nechta bepul jeton berilsin? Faqat raqam yozing (0 — berilmaydi)."),
       "aloqa": (a_contact, "☎️ Mijozlar savol bilan kimga yozsin? Masalan: <code>@username</code>\nKerak bo‘lmasa «yo‘q» deb yozing.")}


async def a_give(m: Message, command: CommandObject):
    g = re.fullmatch(r"(\d+)\s+([+-]?\d{1,4})", (command.args or "").strip())
    if not g or g.group(1) not in S["users"]:
        return await m.answer("Shunday yozing: <code>/jeton ID 5</code>. Odam botga kamida bir marta yozgan bo‘lishi "
                              "kerak, ID si 👥 Foydalanuvchilar ro‘yxatida turadi.")
    n = await give(g.group(1), int(g.group(2)))
    await m.answer(f"✅ {who(g.group(1))}\n{n:+d} jeton, endi: <b>{S['users'][g.group(1)]['j']}</b>")


async def a_admins(m: Message, command: CommandObject):
    if m.from_user.id != OWNER:
        return await m.answer("Adminni faqat bot egasi qo‘shadi.")
    k, lst = (command.args or "").strip(), S["cfg"]["adminlar"]
    if k not in S["users"]:
        now = "\n".join(who(a) for a in lst) or "yo‘q"
        return await m.answer("Shunday yozing: <code>/admin_qosh ID</code>. U odam avval botga /start bosgan bo‘lishi "
                              f"kerak.\n\nHozirgi adminlar:\n{now}")
    k = int(k)
    if command.command == "admin_olish":
        S["cfg"]["adminlar"] = [a for a in lst if a != k]
    elif k not in lst:
        lst.append(k)
    await commit()
    is_a = k in S["cfg"]["adminlar"]
    await m.answer(f"{'✅ Admin qilindi' if is_a else '❌ Adminlikdan olindi'}: {who(k)}")
    if is_a:
        await tell(k, "🔧 Siz endi adminsiz. Panel: /admin")


async def a_restore(m: Message):
    if m.from_user.id == OWNER:
        WAIT[OWNER] = ("tiklash",)
        await m.answer("🗄 «zaxira_….json» yoki «pullik_baza.json» faylini yuboring (forward ham bo‘ladi).\n"
                       "⚠️ Hozirgi baza shu fayldagisiga almashadi. Bekor qilish: /bekor")


# ---------------------------------------------------------------- ulash

def customer_commands():
    return [BotCommand(command="start", description="Boshlash"), BotCommand(command="hisob", description="Jetonlarim"),
            BotCommand(command="jeton_olish", description="Jeton sotib olish"),
            BotCommand(command="diktor", description="Diktor ovozini tanlash"),
            BotCommand(command="kalit", description="O‘z Gemini kalitini ulash"),
            BotCommand(command="uzunlik", description="Video uzunligi (1–2 daqiqa)"),
            BotCommand(command="yordam", description="Yordam"),
            BotCommand(command="bekor", description="Joriy ishni to‘xtatish")]


async def set_commands(full):
    """Egasida — hamma buyruqlar va /admin, boshqalarda — faqat mijoz buyruqlari."""
    if not OWNER:
        return await D.bot.set_my_commands(full)
    await D.bot.set_my_commands(customer_commands())
    for o in D.owners:
        try:
            await D.bot.set_my_commands(full + [BotCommand(command="admin", description="Admin panel")],
                                        scope=BotCommandScopeChat(chat_id=o))
        except TelegramAPIError as e:
            log.info("admin buyruqlari o'rnatilmadi: %r", e)


def setup(**deps):
    """bot.py dan chaqiriladi — handlerlari hammasidan OLDIN."""
    global D, OWNER
    D = SimpleNamespace(**deps)
    OWNER = min(D.owners) if len(D.owners) == 1 else (D.main_owner or 0)
    dp = D.dp
    if not OWNER:
        return log.warning("pullik: OWNER_IDS yo'q — jeton tizimi o'chiq")
    kalit.setup(D.token)
    dp.message.outer_middleware(Gate())
    dp.callback_query.outer_middleware(Gate())

    async def is_admin(e):
        return admin(e.from_user.id) and S is not None

    async def client(e):
        return not owner(e.from_user.id) and S is not None

    async def waiting(m):
        return m.from_user.id in WAIT and admin(m.from_user.id)

    async def receipt(m):
        return is_receipt(m)

    async def key_msg(m):
        return is_key_msg(m)

    dp.message.register(on_admin_wait, waiting)
    dp.message.register(a_restore, Command("tiklash"), F.from_user.id == OWNER)
    dp.message.register(a_panel, Command("admin"), is_admin)
    dp.message.register(a_card, Command("karta"), is_admin, F.from_user.id == OWNER)
    dp.message.register(a_price, Command("narx"), is_admin)
    dp.message.register(a_trial, Command("sinov"), is_admin)
    dp.message.register(a_contact, Command("aloqa"), is_admin)
    dp.message.register(a_give, Command("jeton"), is_admin)
    dp.message.register(a_admins, Command("admin_qosh", "admin_olish"), is_admin)
    dp.callback_query.register(on_admin_cb, F.data.regexp(r"^p_(a|f|us|u|g|b|x|ad|ok|rad):"), is_admin)

    dp.message.register(c_start, CommandStart(), client)
    dp.message.register(c_make, F.text == B_MAKE, client)
    dp.message.register(c_buy, F.text == B_BUY, client)
    dp.message.register(c_buy, Command("jeton_olish"), client)
    dp.message.register(c_me, F.text == B_ME, client)
    dp.message.register(c_me, Command("hisob"), client)
    dp.message.register(c_help, F.text == B_HELP, client)
    dp.message.register(c_help, Command("yordam"), client)
    dp.message.register(c_diktor, Command("diktor"), client)
    dp.message.register(c_key, Command("kalit"), client)
    dp.message.register(c_key_del, Command("kalit_ochir"), client)
    dp.message.register(c_key_cancel, Command("bekor"), client, F.from_user.id.func(lambda i: time.time() - KWAIT.get(i, 0) < KEY_WAIT))
    dp.message.register(on_key_msg, F.text, client, key_msg)
    dp.callback_query.register(on_key_cb, F.data.in_({"p_key", "p_knew", "p_kdel"}), client)
    dp.message.register(on_receipt, F.photo | F.document, receipt, client)
    dp.message.register(on_photo, F.photo, client)
    dp.callback_query.register(on_diktor, F.data.regexp(r"^p_[vs]:"), client)
    dp.callback_query.register(on_buy, F.data == "p_buy", client)
    dp.callback_query.register(on_pack, F.data.startswith("p_pk:"), client)
    dp.callback_query.register(on_order_cancel, F.data.startswith("p_ox:"), client)


def start():
    if OWNER:
        _bg(keeper())
