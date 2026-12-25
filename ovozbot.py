"""/ovozla — matnni o'zbekcha ovozga aylantirish (Gemini 3.8 Flash TTS, ovoz.py).

Oqim: /ovozla (yoki kinosiz yuborilgan matn tagidagi «🗣 Shu matnni ovozga aylantirish») → matn yuborasiz →
Gemini o'zbekcha o'qiydi → mp3. Tagida: «🔁 Qayta o‘qit», «🗣 Boshqa ovoz», «🎭 Ohang», «⏩ Tezlik».
Uzun matnni Telegram bir necha xabarga bo'lsa — birlashtiriladi; .txt fayl ham bo'ladi.

Ovoz rejimi /bekor, «❌ Chiqish», kino (video/fayl) yuborilishi yoki 1 soat jimlikdan keyin o'chadi.
Sozlamalar (ovoz, ohang, tezlik) qadalgan «musiqalar.json» da saqlanadi (lib["tts"]) — server qayta yonsa ham qoladi.

Hikoya-video («🗣 Gemini ovozida o‘qit») va manga-video ham shu yerdagi narrate() dan foydalanadi.
setup() handlerlarni dp ga kino va manga oqimidan OLDIN qo'shadi; ular faqat ovoz rejimi yoqiq bo'lsagina ishlaydi."""
import asyncio
import html
import logging
import os
import re
import time
from types import SimpleNamespace

from aiogram import F
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

import ovoz

log = logging.getLogger("ovozbot")

D = None                              # setup() to'ldiradi: bot, dp, music, http, key ...
SESS: dict[int, dict] = {}            # uid → ovoz rejimi: {"chat_id", "t", "buf", "buf_t", "task"}
RESULTS: dict[tuple, dict] = {}       # (chat_id, xabar id) → tayyor ovoz: matn, xom wav, sozlamalar
PENDING: dict[tuple, str] = {}        # (uid, xabar id) → kinosiz yuborilgan matn («Ovozga aylantirish» tugmasi)
LOCKS: dict[int, asyncio.Lock] = {}
MODE_TTL = 3600                       # ovoz rejimi oxirgi xabardan keyin shuncha soniya yoqiq turadi
TEXT_WAIT = 2.0                       # uzun matnni Telegram bo'lib yuboradi — 2 soniya kutib birlashtiramiz
KEEP = 12                             # har foydalanuvchi uchun oxirgi shuncha ovozning tugmalari ishlaydi
FILE_HOURS = 24                       # eski xom ovoz fayllari shuncha soatdan keyin o'chiriladi
TXT_EXT = re.compile(r"\.(txt|text|md)$", re.I)
_TASKS: set = set()                   # fon vazifalariga havola (aks holda tugamasdan yo'qolishi mumkin)


def _bg(coro):
    t = asyncio.create_task(coro)
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return t


def esc(s):
    return html.escape(str(s), quote=False)


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row]
                                                 for row in rows if row])


def enabled():
    return bool(D and D.key)


# ---------------------------------------------------------------- ovoz rejimi

def active(uid):
    s = SESS.get(uid)
    if s and time.time() - s["t"] > MODE_TTL:
        SESS.pop(uid, None)
        return None
    return s


def enter(uid, chat_id):
    s = SESS.get(uid) or {"buf": [], "buf_t": 0.0, "task": None}
    s.update(chat_id=chat_id, t=time.time())
    SESS[uid] = s
    return s


def leave(uid):
    return SESS.pop(uid, None) is not None


async def get_settings(chat_id):
    try:
        lib = await D.music.load(D.bot, chat_id, D.work_dir)
    except Exception as e:
        log.warning("sozlamalarni o'qib bo'lmadi: %r", e)
        lib = {}
    if not lib.get("tts_p"):        # yangi standart diktor bir marta qo'yiladi, keyin foydalanuvchi o'zi almashtiradi
        if not lib.get("_tmp"):
            lib["tts"], lib["tts_p"] = dict(ovoz.PRESET), 1
            try:
                D.music.save_soon(D.bot, chat_id, delay=1.0)
            except Exception as e:
                log.warning("standart diktor saqlanmadi: %r", e)
        return ovoz.norm_settings(ovoz.PRESET)
    return ovoz.norm_settings(lib.get("tts"))


async def save_settings(chat_id, st):
    try:
        lib = await D.music.load(D.bot, chat_id, D.work_dir)
        if lib.get("_tmp"):
            return
        lib["tts"] = dict(st)
        D.music.save_soon(D.bot, chat_id, delay=1.0)
    except Exception as e:
        log.warning("sozlamalar saqlanmadi: %r", e)


def settings_text(st):
    return (f"🗣 Ovoz: <b>{st['v']}</b> ({esc(ovoz.voice_desc(st['v']))})\n"
            f"🎭 Ohang: <b>{esc(ovoz.style_name(st['s']))}</b>\n"
            f"⏩ Tezlik: <b>{ovoz.speed_label(st['x'])}</b>")


def intro_text(st):
    return ("🗣 <b>Matnni o‘zbekcha ovozga aylantirish</b> (Gemini)\n\n"
            "Matnni yuboring — o‘qib, mp3 qilib qaytaraman. Uzun matn ham bo‘ladi (Telegram bo‘lib yuborsa, o‘zim "
            "birlashtiraman), <b>.txt</b> fayl ham.\n\n"
            + settings_text(st) +
            "\n\n💡 Raqamlarni o‘zim so‘z bilan o‘qitaman (1991-yil → ming to‘qqiz yuz to‘qson birinchi yil). "
            "Kulgi, xo‘rsinish, pauza uchun matn ichiga inglizcha teg yozsa bo‘ladi: "
            f"{esc('<laugh>')}, {esc('<sigh>')}, {esc('<short pause>')}.\n"
            "ℹ️ Gemini bepul tarifida kunlik limit kichik: har bir o‘qitish (yangi matn, «Qayta o‘qit», boshqa ovoz "
            "yoki ohang) bitta so‘rov. Tezlikni o‘zgartirish limitni sarflamaydi.\n\n"
            "Chiqish: /bekor")


def settings_kb():
    return kb([("🗣 Ovoz", "gt_v"), ("🎭 Ohang", "gt_s"), ("⏩ Tezlik", "gt_x")], [("❌ Chiqish", "gt_exit")])


def result_kb():
    return kb([("🔁 Qayta o‘qit", "gt_r"), ("🗣 Boshqa ovoz", "gt_v")], [("🎭 Ohang", "gt_s"), ("⏩ Tezlik", "gt_x")])


def voices_kb(cur):
    rows, row = [], []
    for name, sex, desc in ovoz.VOICES:
        mark = "✅ " if name == cur else ("👨 " if sex == "erkak" else "👩 ")
        row.append((f"{mark}{name} — {desc.split(',')[0]}", f"gt_v:{name}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    rows.append(row)
    rows.append([("⬅️ Orqaga", "gt_back")])
    return kb(*rows)


def styles_kb(cur):
    items = [(("✅ " if k == cur else "") + name, f"gt_s:{k}") for k, name, _ in ovoz.STYLES]
    return kb(*[items[i:i + 3] for i in range(0, len(items), 3)], [("⬅️ Orqaga", "gt_back")])


def speeds_kb(cur):
    return kb([(("✅ " if x == cur else "") + ovoz.speed_label(x), f"gt_x:{x:g}") for x in ovoz.SPEEDS],
              [("⬅️ Orqaga", "gt_back")])


def offer(m: Message):
    """Kinosiz yuborilgan matn uchun «🗣 Shu matnni ovozga aylantirish» tugmasi (Gemini kaliti bo'lsa)."""
    if not enabled() or not m.text or not re.search(r"\w", m.text):
        return None
    PENDING[(m.from_user.id, m.message_id)] = m.text
    while len(PENDING) > 50:
        PENDING.pop(next(iter(PENDING)))
    return kb([("🗣 Shu matnni ovozga aylantirish", f"gt_say:{m.message_id}")])


# ---------------------------------------------------------------- o'qitish

def _notifier(chat_id, msg_id):
    state = {"t": 0.0, "text": None}

    def cb(text):
        now = time.monotonic()
        if text == state["text"] or now - state["t"] < 4:
            return
        state["t"], state["text"] = now, text

        async def go():
            try:
                await D.bot.edit_message_text(text=text, chat_id=chat_id, message_id=msg_id)
            except Exception:
                pass
        _bg(go())
    return cb


def _title(text):
    t = re.sub(r"\s+", " ", text).strip()
    return (t[:40].rstrip() + "…") if len(t) > 40 else t or "Ovoz"


def _caption(st, dur, model):
    cap = (f"🗣 <b>{st['v']}</b> ({esc(ovoz.voice_desc(st['v']))}) · 🎭 {esc(ovoz.style_name(st['s']))} · "
           f"⏩ {ovoz.speed_label(st['x'])} · ⏱ {int(dur) // 60}:{int(dur) % 60:02d}")
    if model and ovoz.MODELS and model != ovoz.MODELS[0]:
        cap += f"\n🤖 {esc(model)} (asosiy modelning limiti tugagan yoki band)"
    return cap


def _workdir(uid):
    d = os.path.join(D.work_dir, f"ovoz_{uid}")
    os.makedirs(d, exist_ok=True)
    try:   # eski fayllarni tozalash
        now = time.time()
        used = {r.get("raw") for r in RESULTS.values()}
        for n in os.listdir(d):
            p = os.path.join(d, n)
            if p not in used and now - os.path.getmtime(p) > FILE_HOURS * 3600:
                os.remove(p)
    except OSError:
        pass
    return d


def _remember(chat_id, msg_id, uid, data):
    RESULTS[(chat_id, msg_id)] = dict(data, uid=uid, t=time.time())
    mine = sorted((k for k, v in RESULTS.items() if v.get("uid") == uid), key=lambda k: RESULTS[k]["t"])
    for k in mine[:-KEEP]:
        old = RESULTS.pop(k)
        raw = old.get("raw")
        if raw and not any(v.get("raw") == raw for v in RESULTS.values()):
            try:
                os.remove(raw)
            except OSError:
                pass


async def _send(chat_id, mp3, dur, text, st, model):
    name = f"ovoz_{st['v'].lower()}_{time.strftime('%Y%m%d_%H%M%S')}.mp3"
    return await D.bot.send_audio(chat_id, FSInputFile(mp3, filename=name), title=_title(text),
                                  performer=f"Gemini · {st['v']}", duration=max(1, int(round(dur))),
                                  caption=_caption(st, dur, model), reply_markup=result_kb(), request_timeout=300)


async def speak(uid, chat_id, text, st=None):
    """Matnni o'qitib, mp3 ni yuboradi. Bir foydalanuvchining matnlari navbat bilan (Gemini daqiqalik limiti)."""
    lock = LOCKS.setdefault(uid, asyncio.Lock())
    async with lock:
        try:
            await _speak(uid, chat_id, text, st)
        except Exception:
            log.exception("ovoz: kutilmagan xato")


async def _speak(uid, chat_id, text, st):
    st = ovoz.norm_settings(st) if st else await get_settings(chat_id)
    n = len(ovoz.split_chunks(ovoz.prepare(text)))
    note = f", {n} qism — {n} ta so‘rov" if n > 1 else ""
    status = await D.bot.send_message(
        chat_id, f"🗣 Gemini o‘qiyapti… ({st['v']}, {ovoz.style_name(st['s']).lower()}{note})")
    notify = _notifier(chat_id, status.message_id)
    mp3 = None
    try:
        d = _workdir(uid)
        res = await ovoz.make_audio(D.http(), D.key, text, st, d, notify=notify)
        mp3 = os.path.join(d, f"ovoz_{int(time.time() * 1000)}.mp3")
        dur = await ovoz.finalize(res["raw"], mp3, st["x"])
        msg = await _send(chat_id, mp3, dur, text, st, res["model"])
        _remember(chat_id, msg.message_id, uid, {"text": text, "raw": res["raw"], "st": st, "model": res["model"]})
        try:
            await status.delete()
        except Exception:
            pass
    except ovoz.TTSError as e:
        log.warning("ovoz xato: %s %s", e.status, e)
        await _status(status, f"❌ {esc(ovoz.friendly(e))}")
    except Exception as e:
        log.exception("ovoz yaratilmadi")
        await _status(status, f"❌ Ovoz yaratilmadi: {D.short_err(e)}")
    finally:
        if mp3 and os.path.exists(mp3):
            try:
                os.remove(mp3)
            except OSError:
                pass


async def respeed(uid, chat_id, res, st):
    """Faqat tezlik o'zgardi — Gemini'ga so'rov yo'q: tayyor xom ovozdan yangi mp3."""
    if not res.get("raw") or not os.path.exists(res["raw"]):
        return await speak(uid, chat_id, res["text"], st)
    lock = LOCKS.setdefault(uid, asyncio.Lock())
    async with lock:
        mp3 = os.path.join(_workdir(uid), f"ovoz_{int(time.time() * 1000)}.mp3")
        try:
            dur = await ovoz.finalize(res["raw"], mp3, st["x"])
            msg = await _send(chat_id, mp3, dur, res["text"], st, res.get("model"))
            _remember(chat_id, msg.message_id, uid, {"text": res["text"], "raw": res["raw"], "st": st,
                                                     "model": res.get("model")})
        except Exception as e:
            log.exception("tezlik o'zgarmadi")
            await D.bot.send_message(chat_id, f"❌ Tezlikni o‘zgartirib bo‘lmadi: {D.short_err(e)}")
        finally:
            if os.path.exists(mp3):
                try:
                    os.remove(mp3)
                except OSError:
                    pass


async def _status(msg, text):
    try:
        await msg.edit_text(text)
    except Exception:
        try:
            await D.bot.send_message(msg.chat.id, text)
        except Exception:
            pass


async def narrate(chat_id, text, out_mp3, notify=None, story=True, max_sec=None):
    """Hikoya/manga uchun: matnni joriy sozlamalar bilan o'qitib out_mp3 ga yozadi (ohang «Oddiy» bo'lsa —
    «Hikoyachi»). max_sec — ovoz shundan uzun chiqsa, ozgina tezlashtiriladi. Qaytaradi {"label", "dur", "model"}. Xatoda ovoz.TTSError."""
    st = await get_settings(chat_id)
    if story and st["s"] == "oddiy":
        st = dict(st, s="hikoya")
    d = os.path.dirname(out_mp3) or D.work_dir
    res = await ovoz.make_audio(D.http(), D.key, text, st, d, notify=notify)
    try:
        x = st["x"]
        if max_sec:
            raw = await ovoz.video.audio_duration(res["raw"])
            if raw / x > max_sec:
                x = min(max(1.25, x), raw / max_sec)
        dur = await ovoz.finalize(res["raw"], out_mp3, x)
    finally:
        try:
            os.remove(res["raw"])
        except OSError:
            pass
    label = f"Gemini — {st['v']}, {ovoz.style_name(st['s']).lower()}"
    if st["x"] != 1.0:
        label += f", {ovoz.speed_label(st['x'])}"
    return {"label": label, "dur": dur, "model": res["model"]}


# ---------------------------------------------------------------- handlerlar

async def cmd_ovozla(m: Message, command: CommandObject):
    uid = m.from_user.id
    if not D.allowed(uid):
        return await m.answer(f"Bu bot shaxsiy 🙂\nSizning ID: <code>{uid}</code>")
    if not enabled():
        return await m.answer("Gemini kaliti kiritilmagan (Render → GEMINI_API_KEY).")
    enter(uid, m.chat.id)
    text = (command.args or "").strip()
    r = m.reply_to_message
    if not text and r and not (r.from_user and r.from_user.is_bot):   # matnga reply qilib /ovozla — o'sha matn
        text = (r.text or r.caption or "").strip()
    if text:
        _bg(speak(uid, m.chat.id, text))
        return
    st = await get_settings(m.chat.id)
    await m.answer(intro_text(st), reply_markup=settings_kb())


async def cmd_cancel(m: Message):
    leave(m.from_user.id)
    await m.answer("❌ Ovoz rejimi o‘chirildi. Qayta yoqish: /ovozla")


async def on_leave(m: Message):
    """Kino (video/fayl), /manga yoki /4k — ovoz rejimi o'chadi, xabar o'z yo'liga ketadi."""
    leave(m.from_user.id)
    raise SkipHandler()


async def on_text(m: Message):
    s = active(m.from_user.id)
    if not s:
        raise SkipHandler()
    s["t"] = time.time()
    s["buf"].append((m.message_id, m.text or ""))
    s["buf_t"] = time.time()
    if not s.get("task") or s["task"].done():
        s["task"] = _bg(_collect(m.from_user.id, m.chat.id, s))


async def _collect(uid, chat_id, s):
    try:
        while s["buf"]:
            wait = TEXT_WAIT - (time.time() - s["buf_t"])
            if wait > 0:
                await asyncio.sleep(max(0.2, wait))
                continue
            parts = [t for _, t in sorted(s["buf"])]
            s["buf"] = []
            if SESS.get(uid) is not s:       # shu orada /bekor bosilgan
                return
            await speak(uid, chat_id, "\n".join(parts))
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("ovoz matnini yig'ishda xato")


async def on_txt_file(m: Message):
    """Ovoz rejimida .txt fayl — ichidagi matn o'qitiladi."""
    uid = m.from_user.id
    s = active(uid)
    if s:
        s["t"] = time.time()
    doc = m.document
    if (doc.file_size or 0) > 200 * 1024:
        return await m.answer("Matn fayli juda katta (200 KB gacha).")
    path = os.path.join(_workdir(uid), f"matn_{m.message_id}.txt")
    try:
        await D.bot.download(doc.file_id, destination=path, timeout=120)
        with open(path, "rb") as f:
            raw = f.read()
    except Exception as e:
        return await m.answer(f"❌ Faylni o‘qib bo‘lmadi: {D.short_err(e)}")
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    text = None
    for enc in ("utf-8-sig", "utf-16", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text or not text.strip():
        return await m.answer("Faylda matn topilmadi.")
    _bg(speak(uid, m.chat.id, text))


def _is_txt(m: Message):
    d = m.document
    return bool(d and ((d.mime_type or "").startswith("text/") or TXT_EXT.search(d.file_name or "")))


async def on_cb(c: CallbackQuery):
    uid, data, msg = c.from_user.id, c.data, c.message
    if not D.allowed(uid):
        return await c.answer()
    chat_id = msg.chat.id if msg else uid
    res = RESULTS.get((chat_id, msg.message_id)) if msg else None
    is_result = bool(msg and msg.audio)

    async def set_markup(markup):
        try:
            await msg.edit_reply_markup(reply_markup=markup)
        except Exception:
            pass

    if data == "gt_exit":
        leave(uid)
        await c.answer("Ovoz rejimi o‘chirildi")
        await set_markup(None)
        return await D.bot.send_message(chat_id, "❌ Ovoz rejimi o‘chirildi. Qayta yoqish: /ovozla")
    if not enabled():
        return await c.answer("Gemini kaliti kiritilmagan.", show_alert=True)
    if data.startswith("gt_say:"):
        mid = data.split(":", 1)[1]
        text = PENDING.pop((uid, int(mid)), None) if mid.isdigit() else None
        if not text:
            return await c.answer("Matnni qaytadan yuboring.", show_alert=True)
        await c.answer()
        await set_markup(None)
        enter(uid, chat_id)
        _bg(speak(uid, chat_id, text))
        return await D.bot.send_message(
            chat_id, "🗣 Ovoz rejimi yoqildi: endi yuborgan matnlaringizni ovozga aylantiraman. Chiqish: /bekor")
    st = res["st"] if (is_result and res) else await get_settings(chat_id)
    if data in ("gt_v", "gt_s", "gt_x"):
        await c.answer()
        pick = {"gt_v": voices_kb, "gt_s": styles_kb, "gt_x": speeds_kb}[data]
        key = {"gt_v": "v", "gt_s": "s", "gt_x": "x"}[data]
        return await set_markup(pick(st[key]))
    if data == "gt_back":
        await c.answer()
        return await set_markup(result_kb() if is_result else settings_kb())
    if data == "gt_r":
        if not res:
            return await c.answer("Bu ovoz eskirgan (server qayta ishga tushgan) — matnni qaytadan yuboring.",
                                  show_alert=True)
        await c.answer("🔁 Qayta o‘qiyapman…")
        enter(uid, chat_id)
        _bg(speak(uid, chat_id, res["text"], res["st"]))
        return
    if data[:5] in ("gt_v:", "gt_s:", "gt_x:"):
        kind, val = data[3], data[5:]
        new = dict(st)
        if kind == "v":
            new["v"] = val
        elif kind == "s":
            new["s"] = val
        else:
            try:
                new["x"] = float(val)
            except ValueError:
                return await c.answer()
        new = ovoz.norm_settings(new)
        await save_settings(chat_id, new)
        label = {"v": f"Ovoz: {new['v']}", "s": f"Ohang: {ovoz.style_name(new['s'])}",
                 "x": f"Tezlik: {ovoz.speed_label(new['x'])}"}[kind]
        if not is_result:
            await c.answer(f"✅ {label}")
            try:
                return await msg.edit_text(intro_text(new), reply_markup=settings_kb())
            except Exception:
                return
        await set_markup(result_kb())
        if not res:
            await c.answer(f"✅ {label}")
            enter(uid, chat_id)
            return await D.bot.send_message(chat_id, f"✅ {esc(label)}. Bu ovoz eskirgan (server qayta ishga "
                                                     "tushgan) — matnni qaytadan yuboring, yangi sozlama bilan o‘qitaman.")
        enter(uid, chat_id)
        if kind == "x":
            await c.answer(f"✅ {label}")
            _bg(respeed(uid, chat_id, res, new))
            return
        await c.answer(f"✅ {label} — qayta o‘qiyapman…")
        _bg(speak(uid, chat_id, res["text"], new))
        return
    await c.answer()


def setup(**deps):
    """bot.py dan chaqiriladi — handlerlarni dp ga manga va kino oqimidan OLDIN qo'shadi."""
    global D
    D = SimpleNamespace(**deps)
    dp = D.dp

    async def _active(m: Message):
        return active(m.from_user.id) is not None

    dp.message.register(cmd_ovozla, Command("ovozla", "tts"))
    dp.message.register(cmd_cancel, Command("bekor"), _active)
    dp.message.register(on_leave, Command("manga", "4k", "sifat"), _active)
    dp.message.register(on_txt_file, F.document, _active, _is_txt)
    dp.message.register(on_leave, F.video | F.document, _active)
    dp.message.register(on_text, F.text, ~F.text.startswith("/"), _active)
    dp.callback_query.register(on_cb, F.data.startswith("gt_"))
