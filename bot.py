"""Kino-video bot: kinoni yuborasiz → bot hikoya matnini yozadi → siz o'qib ovoz yuborasiz →
bot sahnalarni qirqib, rang berib, ovozingiz bilan qisqa video yasaydi."""
import asyncio
import hashlib
import html
import logging
import os
import random
import re
import shutil
import time
from dataclasses import dataclass, field
from types import SimpleNamespace

import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError, TelegramRetryAfter
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import (BotCommand, CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, Message)
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application

import dublaj
import eleven
import gemini
import kadr
import kalit
import kodyozuv
import mangabot
import music
import ovoz
import ovozbot
import pullik
import vaqt
import video
import yozuv

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bot")
vaqt.install()

# ---------------- Sozlamalar (Render → Environment) ----------------
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
API_ID = os.environ.get("API_ID", "").strip()
API_HASH = os.environ.get("API_HASH", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip() or None
# ElevenLabs ovozi o'chirilgan (2026-12-21, egasining so'rovi bilan; bepul hisob o'zbek diktorlarini API orqali
# bermaydi). Tugmalari ham, /ovoz ham ko'rinmaydi. Qayta yoqish: Render'da ELEVEN_ON=1
ELEVEN_ON = os.environ.get("ELEVEN_ON", "0") == "1"
ELEVEN_KEY = os.environ.get("ELEVEN_API_KEY", "").strip() if ELEVEN_ON else ""
OWNER_IDS = {int(x) for x in re.findall(r"\d+", os.environ.get("OWNER_IDS", ""))}
_own = re.findall(r"\d+", os.environ.get("OWNER_IDS", ""))
MAIN_OWNER = int(_own[0]) if _own else 0   # cheklar va mijozlar bazasi shu odamga boradi
WATERMARK = os.environ.get("WATERMARK", "").strip()  # videodagi qo'shimcha yozuv (standart: yo'q)
if WATERMARK.lower() in ("-", "0", "off", "none", "yoq", "yo'q", "yo‘q"):
    WATERMARK = ""
CTA_TEXT = os.environ.get("CTA_TEXT", "Kinoni ko‘rmoqchi bo‘lsangiz, profilimdagi botga {kod} kodini yuboring.")
CTA_LINE1 = os.environ.get("CTA_LINE1", "@behruzfilmbot").strip()
# Kino/anime kodi videoda (pastdagi yozuv) va ovozda. Standart: O'CHIQ. Yoqish: Render'da CODE_ENABLED=1.
CODE_ENABLED = os.environ.get("CODE_ENABLED", "0") == "1"
# Kod faqat videoga yoziladi (ovozda aytilmaydi): har kinoda 6 ta uslubdan boshqasi (shrift, rang, bezak),
# uslublar aralash tartibda almashadi (kodyozuv.py). Standart: YOQIQ. O'chirish: CODE_ON_VIDEO=0
CODE_ON_VIDEO = os.environ.get("CODE_ON_VIDEO", "1") != "0"
# Kod faqat Instagram tavsifida: bot «Kino kodini yozing» yoki «Anime kodini yozing» deb so'raydi va tavsif boshiga
# «Kino kodi: 125» qo'yadi. O'chirish: CAPTION_CODE=0
CAPTION_CODE = os.environ.get("CAPTION_CODE", "1") != "0"
ASK_CODE = CODE_ENABLED or CAPTION_CODE or CODE_ON_VIDEO
CODE_VIDEO = CODE_ENABLED or CODE_ON_VIDEO   # kod videoga yoziladimi
CODE_WAIT_SEC = int(os.environ.get("CODE_WAIT_SEC", "1800"))   # video yig'ishdan oldin kodni shuncha kutadi
TAG_COUNT = 5   # tavsifdagi heshteglar soni
FILLER_TAGS = "#reels #uzbekistan #uzbek"   # Gemini va janr 5 taga yetmasa
SPOKEN_CTA = CODE_ENABLED and os.environ.get("CTA_SPOKEN", "0") == "1"  # hikoya oxirida «...botga kodni yuboring» gapi
CODE_SPOKEN = CODE_ENABLED and os.environ.get("CODE_SPOKEN", "1") == "1"  # hikoya oxirida kino kodi ovoz bilan aytiladi
CODE_SPOKEN_TEXT = os.environ.get("CODE_SPOKEN_TEXT", "Kino kodi: {kod}.")
CODE_LABEL = {"kino": os.environ.get("CODE_LABEL_KINO", "Kino kodi: {kod}"),
              "anime": os.environ.get("CODE_LABEL_ANIME", "Anime kodi: {kod}")}
# Ovozli (hikoya) videoning oxirgi gapi — tomoshabinni qiziqtirib, kodni botga yuborishga chaqiradi (egasi so'ragan
# andoza, 2026-12-21). Oddiy (ovozsiz) videoga qo'shilmaydi. O'chirish: SPOKEN_END=0.
# Matn: SPOKEN_END_TEXT_KINO / SPOKEN_END_TEXT_ANIME ({kod} = 125); SPOKEN_END_TEXT — ikkalasiga bitta ({label}, {kod})
SPOKEN_END = os.environ.get("SPOKEN_END", "1") != "0"
SPOKEN_END_TEXT = os.environ.get("SPOKEN_END_TEXT", "").strip()
SPOKEN_END_TEXTS = {
    "kino": os.environ.get("SPOKEN_END_TEXT_KINO",
                           "Bu kinoni ko‘rmoqchimisiz? Unda profildagi botga {kod} kodini kiriting."),
    "anime": os.environ.get("SPOKEN_END_TEXT_ANIME",
                            "Bu animeni ko‘rmoqchimisiz? Unda profildagi botga {kod} kodini kiriting."),
}
OLD_END_RE = re.compile(r"(Kino|Anime) kodi: \S+\. Bot manzili profilda\.")   # 21-dekabrdagi birinchi andoza
END_SPOKEN_ON = SPOKEN_END or CODE_SPOKEN or SPOKEN_CTA   # hikoya oxirida biror gap aytiladimi
ANIME_TAGS = os.environ.get("ANIME_HASHTAGS", "#anime #animelar #animeuz")
BASE_TAGS = os.environ.get("BASE_HASHTAGS", "#kino #kinolar #film #filmlar")
PUBLIC_URL = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
# 1 (standart) — server o'zini doim uyg'oq ushlab turadi; 0 — faqat ish ketayotganda va oxirgi ishdan keyin 3 soat
KEEP_AWAKE = os.environ.get("KEEP_AWAKE", "1") != "0"
PORT = int(os.environ.get("PORT", "10000"))
WORK_DIR = os.environ.get("WORK_DIR", "/var/data/kino")
MAX_BYTES = int(float(os.environ.get("MAX_FILE_GB", "2")) * 1024 ** 3)
DL_WORKERS = int(os.environ.get("DOWNLOAD_WORKERS", "6"))
BOT_API_LIMIT = 20 * 1024 * 1024
TAIL = 0.8  # oxirgi gapdan keyin video yana shuncha soniya davom etadi
DEFAULT_LEN = int(os.environ.get("VIDEO_LEN", "120"))  # hikoya uzunligi (soniya), /uzunlik bilan o'zgaradi
LEN_CHOICES = (60, 90, 120)   # 2026-12-25: egasi — ovozli video ko'pi bilan 2 daqiqa
VIDEO_EXT = re.compile(r"\.(mkv|mp4|avi|mov|m4v|webm|ts|wmv|flv|mpg|mpeg|3gp)$", re.I)

bot = Bot(BOT_TOKEN or "0:none", default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
gem = gemini.Gemini(GEMINI_API_KEY, GEMINI_MODEL)


class HeavyLock(asyncio.Semaphore):
    async def __aenter__(self):
        await super().__aenter__()
        video.trim_memory()
        room = video.mem_room()
        if room is not None:
            log.info("og'ir ish boshlandi: bo'sh xotira %d MB", room // 1048576)


HEAVY = HeavyLock(1)  # og'ir ffmpeg ishlari navbat bilan (bepul serverda 0.1 CPU)
HTTP: aiohttp.ClientSession | None = None
BIG = None
if API_ID and API_HASH and BOT_TOKEN:
    import tgdl
    BIG = tgdl.BigFiles(BOT_TOKEN, API_ID, API_HASH, DL_WORKERS)
music.set_big(BIG)   # qadalgan qo'shiqlar ro'yxati adashsa — chat tarixidan tiklash uchun


class RetryConnect(BaseRequestMiddleware):
    """Telegram'ga ulanib bo'lmasa (aloqa bir lahza uzilsa) — 3 marta qayta urinadi. Faqat ulanishning o'zi
    bo'lmaganda: so'rov hali ketmagan, shuning uchun xabar ikki marta yuborilib qolmaydi."""
    async def __call__(self, make_request, bot_, method):
        for wait in (1, 3, 6, None):
            try:
                return await make_request(bot_, method)
            except TelegramNetworkError as e:
                if wait is None or "Cannot connect to host" not in str(e):
                    raise
                log.info("Telegram'ga ulanib bo'lmadi, %d s dan keyin qayta: %s", wait, type(method).__name__)
                await asyncio.sleep(wait)


class SafeCallbackAnswer(BaseRequestMiddleware):
    """Tugma bosilganiga javob (answerCallbackQuery) xato bersa — masalan, server uxlab yotganda bosilgan tugma
    «query is too old» bo'lsa — ish to'xtab qolmasin: xato yutiladi, tugmaning o'zi bajariladi."""

    async def __call__(self, make_request, bot_, method):
        if isinstance(method, AnswerCallbackQuery):
            try:
                return await make_request(bot_, method)
            except Exception as e:
                log.info("tugma javobi o'tkazib yuborildi: %r", e)
                return True
        return await make_request(bot_, method)


bot.session.middleware(SafeCallbackAnswer())
bot.session.middleware(RetryConnect())


@dp.message.outer_middleware()
async def _remember_msg_id(handler, event, data):
    music.seen(event.chat.id, event.message_id)
    return await handler(event, data)


@dp.callback_query.outer_middleware()
async def _remember_cb_msg_id(handler, event, data):
    if event.message:
        music.seen(event.message.chat.id, event.message.message_id)
    return await handler(event, data)


@dataclass
class Job:
    uid: int
    chat_id: int
    dir: str
    msg_id: int
    file_id: str
    size: int
    file_name: str
    status: "Status | None" = None
    name: str | None = None
    code: str | None = None
    asking: str | None = None
    movie: str | None = None
    duration: float = 0.0
    has_audio: bool = True
    out_px: int = 1080
    weak_model: bool = False   # matnni yengil Gemini yozgan (kuchlisining kunlik limiti tugagan)
    boost: bool = False                                # past sifatli kino: kattalashtirishdan oldin tozalanadi
    chunks: list | None = None
    moments: list | None = None
    summary: str = ""
    characters: list = field(default_factory=list)
    target_sec: int = 120
    script: list | None = None
    own_text: str = ""                                 # foydalanuvchi oldindan yuborgan ssenariy (Gemini matni o'rniga)
    title: str = ""
    caption: str = ""
    tags: list = field(default_factory=list)
    voice: str | None = None
    korildi: bool = False                             # lahzalar kinoni ko'rib tuzatilganmi (kadr.watch)
    asl_nomi: str = ""                                # Gemini tanigan asl nomi va yili (syujetni topish uchun)
    kadr_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    kadr_task: asyncio.Task | None = None              # kadrlarni oldindan olish (frames_early)
    kadrlar: list | None = None                       # kinoning kalit kadrlari: [(vaqt, rasm fayli)] (kadr.py)
    voice_script: list | None = None                  # ovoz yozilgan/o'qitilgan paytdagi matn (sahnalar shunga moslanadi)
    voice_parts: list = field(default_factory=list)   # [(fayl, soniya)] — ovoz bir nechta xabarda kelsa
    voice_anchors: dict | None = None                 # ElevenLabs bergan gap boshlanish vaqtlari
    expect_parts: int = 0                              # «1/2», «2/2» izohlaridan: nechta qism kutilyapti
    render_parts: list | None = None                   # joriy yig'ishda ishlatilgan ovoz qismlari
    render_started: float = 0.0
    part_msg: dict = field(default_factory=dict)       # ovoz fayli → Telegram xabar raqami (tartib va takrorni bilish)
    voice_timer: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    concat: str | None = None
    bg: str | None = None
    square: str | None = None
    timing: dict | None = None
    layout: str = "square"
    music_id: str | None = None
    music_name: str = ""
    music_why: str = ""                                # qo'shiq nega qo'shilmadi (oxirgi tanlashda)
    music_miss: str = ""                               # tayyor hikoya-videoda qo'shiq yo'qligi sababi
    no_music: bool = False
    genres: list = field(default_factory=list)         # kino janrlari (qo'shiq tanlash uchun), asosiysi birinchi
    mood: str = ""                                     # qo'shiq qanday kayfiyatda bo'lishi kerak (Gemini aytgan)
    music_tried: list = field(default_factory=list)    # shu kino uchun sinab ko'rilgan qo'shiqlar («Boshqa qo'shiq»)
    genre_tried: bool = False                          # janr alohida so'ralganmi (Gemini band bo'lsa qayta so'ramaymiz)
    busy: str | None = None
    task: asyncio.Task | None = None
    last: float = field(default_factory=time.time)
    variant: int = 0
    style: str = ""                                    # matn uslubi: "" (diktor) yoki "men" (qahramon o'zi aytadi)
    hero: str = ""                                     # «men» uslubida hikoyachi kim (kadr tanlash uchun)
    mode: str = "story"                                # oxirgi video: "story" (hikoya) yoki "plain" (oddiy)
    kind: str = "kino"                                 # "kino" yoki "anime" — videoning pastidagi yozuv uchun
    kind_manual: bool = False                          # foydalanuvchi o'zi tanlagan bo'lsa, Gemini o'zgartirmaydi
    kind_task: asyncio.Task | None = None              # Gemini'dan kino/anime so'rovi (bir marta)
    code_asked: str | None = None                      # kod savolida ko'rsatilgan tur
    code_skipped: bool = False                         # «Kodsiz tavsif» bosilgan — shu kinoga qayta so'ramaymiz
    code_style: int | None = None                      # shu kino videolaridagi kod yozuvi uslubi (kodyozuv.py)
    code_wait: bool = False                            # video yig'ish kodni kutyapti («Kodsiz davom etish» tugmasi)
    caption_wait: tuple | None = None                  # video tayyor, tavsif kodni kutyapti: (matn, heshteglar)
    last_caption: tuple | None = None                  # oxirgi tavsif — /kod bilan qayta yuborish uchun
    plain: dict = field(default_factory=dict)          # oddiy video: sahnalar, kesilgan video, ovoz, tayyor fayl
    last_out: str | None = None                        # oxirgi yuborilgan tayyor video (4K qilish uchun)
    last_total: float = 0.0
    want: str = ""                                     # "plain" — faqat oddiy video kerak: matn yozilmaydi, o'zi boshlanadi
    custom_music: dict | None = None                   # foydalanuvchi o'zi yuborgan musiqa (videoga shu qo'yiladi)
    custom_src: dict | None = None                     # o'sha musiqaning Telegram ma'lumoti (ro'yxatga saqlash uchun)
    result_msgs: dict = field(default_factory=dict)    # tayyor video xabari raqami → "story"/"plain" (reply bilan musiqa)
    done_at: float = 0.0                               # oxirgi tayyor video yuborilgan vaqt
    vert_stamp: dict = field(default_factory=dict)     # 9:16 fayl → u qaysi sahnalar faylidan yasalgan (o'zgarish vaqti)


JOBS: dict[int, Job] = {}
PENDING_AUDIO: dict[int, dict] = {}   # uid → {xabar raqami: fayl} — «diktor ovozimi yoki musiqami?» deb so'ralganlar
RESTART_WINDOW = 120   # yig'ish boshlanganidan keyin shuncha soniya ichida yana qism kelsa — qaytadan yig'amiz
PART_WAIT = 120        # «1/2» kabi belgi bo'lsa, qolgan qismlarni shuncha soniyagacha kutamiz
MUSIC_SEM = asyncio.Semaphore(1)      # qo'shiqlar birma-bir tahlil qilinadi
PLAIN_MIN = int(os.environ.get("PLAIN_MIN_SEC", "45"))    # oddiy video: eng qisqasi (soniya)
PLAIN_MAX = int(os.environ.get("PLAIN_MAX_SEC", "120"))   # oddiy video: eng uzuni (soniya)
MUSIC_DIR = os.path.join(WORK_DIR, "music")
UP_WAIT: dict[int, float] = {}        # uid → /4k bosilgan vaqt: keyingi yuborilgan video 4K qilinadi
UP_ACTIVE: set[str] = set()           # hozir 4K qilinayotgan ishlar (server uxlab qolmasligi uchun)
UP_MAX_SEC = int(os.environ.get("UPSCALE_MAX_SEC", "300"))   # 4K qilinadigan videoning eng uzuni (soniya)
# 3840×2160 uchun kerakli bo'sh xotira (MB). Yetmasa — 2560×1440. UPSCALE_FORCE_4K=1 — tekshirmasdan har doim 4K
UP_BIG_NEED_MB = int(os.environ.get("UPSCALE_BIG_NEED_MB", "380"))
UP_FORCE_4K = os.environ.get("UPSCALE_FORCE_4K", "0") == "1"
MUSIC_WAIT: dict[int, dict] = {}      # uid → {"plain", "t", "job"}: «O'z musiqam» bosilgan — keyingi audio shu videoga
READY: dict[int, Job] = {}            # uid → tayyor video ishi (faqat ovozi o'zgartiriladi); kino ishi (JOBS) saqlanib qoladi
READY_WAIT: dict[int, float] = {}     # uid → /tayyor bosilgan vaqt: keyingi yuborilgan videoning ovozi o'zgartiriladi
READY_ASK: dict[tuple, Message] = {}  # (uid, xabar raqami) → «nima qilay?» deb so'ralgan qisqa video
READY_MAX_SEC = int(os.environ.get("READY_MAX_SEC", "300"))
READY_ISH = "tayyor video ovozi"
OWN_WAIT_SEC = 30 * 60                # «O'z musiqam» bosilgandan keyin shuncha vaqt musiqa kutiladi
OWN_OFFER_SEC = 6 * 3600              # video tayyor bo'lgach shuncha vaqt ichida kelgan audio uchun «videoga qo'yaymi?»
GEMINI_STATUS = "tekshirilmagan"
ELEVEN_STATUS = ""


class Status:
    """Bitta xabarni tahrirlab, jarayonni ko'rsatib turadi (Telegram cheklovlari uchun siyraklashtirilgan)."""

    def __init__(self, chat_id, message_id):
        self.chat_id, self.message_id = chat_id, message_id
        self.text, self.t = None, 0.0
        self._sched = False

    async def set(self, text, force=False):
        now = time.monotonic()
        if text == self.text or (not force and now - self.t < 4):
            return
        self.text, self.t = text, now
        vaqt.stage(self.chat_id, self.message_id, text)
        try:
            await bot.edit_message_text(text=text, chat_id=self.chat_id, message_id=self.message_id)
        except (TelegramBadRequest, TelegramRetryAfter):
            pass
        except Exception as e:
            log.warning("status: %r", e)

    def soon(self, text):
        """Sinxron joydan (masalan, yuklash jarayoni) chaqiriladi; 5 soniyada ko'pi bilan bir marta yangilaydi."""
        if self._sched or time.monotonic() - self.t < 5:
            return
        self._sched = True

        async def go():
            try:
                await self.set(text, force=True)
            finally:
                self._sched = False
        asyncio.create_task(go())

    async def delete(self):
        vaqt.stage(self.chat_id, self.message_id, None)
        try:
            await bot.delete_message(chat_id=self.chat_id, message_id=self.message_id)
        except Exception:
            pass


def allowed(uid):
    return pullik.allowed(uid)   # egasi yoki (bot boshqalarga ochilgan bo'lsa) mijoz


def owner_only(uid):
    return not OWNER_IDS or uid in OWNER_IDS


def esc(s):
    return html.escape(str(s), quote=False)


def short_err(e):
    s = str(e) or type(e).__name__
    return esc(s[:350])


def gemini_err(e):
    """Gemini xatosini tushunarli qilib aytadi."""
    if isinstance(e, gemini.GeminiError):
        text = kalit.explain(e.per_day, kalit.is_bad_key(e), ovoz.reset_info()[1])
        if text:
            return text
        if e.per_day:
            return ("Gemini’ning bugungi bepul limiti tugadi. U Toshkent vaqti bilan tushga yaqin (12:00–13:00) "
                    "yangilanadi.")
        if e.retryable:
            return "Gemini (Google) hozir juda band — 10 daqiqa kutsam ham javob bermadi. Birozdan keyin qayta urining."
    return short_err(e)


def human_mb(n):
    return f"{n / 1024 / 1024:.0f} MB" if n < 1024 ** 3 else f"{n / 1024 ** 3:.2f} GB"


def split_name_code(text):
    """«Nomi, 125» yoki «Nomi | 125» → (nomi, kod). Faqat nom bo'lsa → (nomi, None)."""
    m = re.match(r"^(.*?)\s*[,|;\n]+\s*(?:kod(?:i)?[:\s]*)?#?(\w*\d\w*)\s*$", text.strip(), re.I | re.S)
    if m and m.group(1).strip():
        return m.group(1).strip()[:120], m.group(2)
    return text.strip()[:120], None


def clean_code(text):
    t = re.sub(r"(?i)\bkod(i)?\b[:\s]*", "", text.strip()).lstrip("#").strip()
    return t[:20]


def split_sentences(text):
    lines = [ln.strip(" -•\t") for ln in text.splitlines() if ln.strip(" -•\t")]
    if len(lines) >= 2:
        return lines
    return [s.strip() for s in re.split(r"(?<=[.!?…])\s+", text.strip()) if s.strip()]


OWN_PRE: dict[int, tuple] = {}   # foydalanuvchi → (ssenariy, vaqt): kinodan oldin yuborilgan ssenariy
OWN_PRE_SEC, OWN_PRE_SEC_OLD = 600, 60   # kino shu vaqt ichida kelsa ulanadi (oldingi kino ochiq bo'lsa — faqat 1 daqiqa)


def own_sentences(text):
    """Oldindan yuborilgan ssenariy → gaplar. Sarlavha va chiziqlar olinadi, abzaslar gaplarga bo'linadi,
    juda qisqa gaplar yonidagisiga qo'shiladi (har biriga alohida sahna tanlanadi)."""
    out = []
    for ln in (text or "").splitlines():
        ln = ln.strip(" -–—•*_\t")
        if not re.search(r"\w", ln) or re.match(r"^\W*(ovoz matni|ssenariy|senariy)\b", ln, re.I) and len(ln) < 90:
            continue
        part = []
        for t in re.split(r"(?<=[.!?…])\s+", ln):
            t = re.sub(r"\s+", " ", t).strip()
            if not t:
                continue
            if part and (len(part[-1].split()) < 6 or len(t.split()) < 3):
                part[-1] += " " + t
            else:
                part.append(t)
        if len(part) > 1 and len(part[-1].split()) < 4:
            last = part.pop()
            part[-1] += " " + last
        out += part
    return out


def looks_script(text):
    """Bu kino nomi yoki kodi emas, balki tayyor ssenariymi."""
    return len(text or "") >= 200 and len(own_sentences(text)) >= 3


def take_own_pre(uid, had_old):
    """Kinodan sal oldin (masalan, uzatishdagi izoh bilan) yuborilgan ssenariy; bo'lmasa — bo'sh."""
    text, t = OWN_PRE.pop(uid, ("", 0))
    return text if time.time() - t < (OWN_PRE_SEC_OLD if had_old else OWN_PRE_SEC) else ""


def end_text_for(kind, kod):
    """Ovozli videoning oxirgi gapi shu tur (kino/anime) va kod uchun."""
    if SPOKEN_END_TEXT:
        label = CODE_LABEL.get(kind, CODE_LABEL["kino"]).format(kod=kod)
        return SPOKEN_END_TEXT.format(label=label, kod=kod)
    return SPOKEN_END_TEXTS.get(kind, SPOKEN_END_TEXTS["kino"]).format(kod=kod)


def auto_end(job, matn):
    """Oxirgi gapni bot o'zi qo'yganmi (joriy yoki eski andoza) — foydalanuvchi o'zi yozgan gap emas."""
    if not matn:
        return False
    if job.code and matn in (end_text_for("kino", job.code), end_text_for("anime", job.code)):
        return True
    return bool(OLD_END_RE.fullmatch(matn.strip()))


def spoken_end_text(job):
    """Hikoya oxirida ovoz bilan aytiladigan gap (kino kodi va bot manzili yoki CTA); kerak bo'lmasa None."""
    if not job.code:
        return None
    if SPOKEN_END:
        return end_text_for(job.kind, job.code)
    if CODE_SPOKEN:
        return CODE_SPOKEN_TEXT.format(kod=job.code)
    if SPOKEN_CTA:
        return CTA_TEXT.format(kod=job.code)
    return None


def cta_item(job, matn=None):
    dur = job.duration
    strong = [m["t"] for m in (job.moments or []) if m.get("kuchli") and m["t"] < dur * 0.8]
    if strong:
        t = strong[-1]
        a, b = max(0.0, t - 4), min(dur, t + 26)
    elif job.script:
        story = [s for s in job.script if not s.get("cta")]
        a, b = story[-1]["start"], story[-1]["end"]
    else:
        a, b = dur * 0.7, dur * 0.7 + 30
    return {"matn": matn or CTA_TEXT.format(kod=job.code), "start": a, "end": b, "cta": True}


def update_spoken_end(job, keep_custom=False):
    """Kod yoki kino/anime turi o'zgarsa (yoki matn yangilansa): hikoya matnining oxirgi gapini (kod va bot manzili)
    yangilaydi yoki qo'shadi. keep_custom — foydalanuvchi oxirgi gapni o'zi yozgan bo'lsa (kod bor), tegilmaydi.
    Qaytaradi: yangi oxirgi gap (o'zgarmagan yoki kerak bo'lmasa — None)."""
    if not job.script:
        return None
    end = spoken_end_text(job)
    if not end:
        return None
    last = job.script[-1]
    if last.get("cta"):
        if last["matn"] == end or (keep_custom and not auto_end(job, last["matn"])):
            return None
        last["matn"] = end
    else:
        job.script.append(cta_item(job, end))
    return end


def end_note(job, end):
    """Oxirgi gap qo'shilgani haqida qisqa izoh (ovoz hali yozilmagan bo'lsa)."""
    if not end:
        return ""
    if job.busy == "tts":   # Gemini kodni kutib turibdi — o'qiganda oxirida aytadi
        return f"\n🗣 Ovozning oxirida «{esc(end)}» deb aytiladi."
    if job.voice:
        return f"\n🎙 Keyingi ovozda oxirida «{esc(end)}» deb aytiladi."
    return f"\n🎙 Matn oxiriga qo‘shildi: «{esc(end)}» — o‘zingiz o‘qisangiz, shu gapni ham o‘qing."


async def get_frames(job, st):
    """Kinoning kichik kadrlari (bir marta olinadi, matn yozishda ham, kadr tanlashda ham ishlatiladi)."""
    if not job.kadrlar:
        if st:
            await st.set("👀 Kino kadrlari olinmoqda…", force=True)
        async with job.kadr_lock:        # orqada olinayotgan bo'lsa — o'shani kutamiz, ikki marta olinmaydi
            if not job.kadrlar:
                t0 = time.time()
                async with HEAVY:
                    job.kadrlar = await kadr.index(job.movie, os.path.join(job.dir, "kadrlar"), job.duration)
                log.info("kadrlar olindi: %d ta, %.0fs", len(job.kadrlar), time.time() - t0)
    job.last = time.time()
    return job.kadrlar


async def frames_early(job):
    """Gemini kinoni eshitayotganda server bo'sh turadi — kadrlar shu paytda olib qo'yiladi. Xato bo'lsa, keyin qayta olinadi."""
    try:
        await get_frames(job, None)
    except Exception as e:
        log.warning("kadrlar oldindan olinmadi, keyin olinadi: %r", e)


async def write_story(job, st):
    """Kinoni ko'rish → matn → matnni kino bilan solishtirish. Ko'rish ishlamasa, matn eskicha (ovozdan) yoziladi."""
    blind = False
    if not job.korildi and job.movie:
        try:
            frames = await get_frames(job, st)
            await st.set("👀 Gemini kinoni ko‘ryapti: kim kim, nima bo‘lyapti… (1–4 daqiqa)", force=True)
            await kadr.watch(gem, HTTP, job, frames)
            job.korildi = True
            asyncio.create_task(remember_job(job))
        except Exception as e:
            blind = True
            log.warning("kinoni ko'rib bo'lmadi, matn ovozdan yoziladi: %r", e)
    if job.own_text:
        return await own_story(job, st)
    await st.set("✍️ Hikoya matni yozilmoqda…", force=True)
    script = build_script(job, await write_checked(job))
    if job.own_text:   # Gemini yozayotganda foydalanuvchi o'z ssenariysini yubordi
        return await own_story(job, st)
    if job.movie:
        try:
            frames = await get_frames(job, st)
            await st.set("🔎 Matn kino bilan solishtirilmoqda… (1–3 daqiqa)", force=True)
            await kadr.check_text(gem, HTTP, job, script, frames)
        except Exception as e:
            blind = True
            log.warning("matnni kino bilan solishtirib bo'lmadi: %r", e)
    if job.own_text:
        return await own_story(job, st)
    job.last = time.time()
    if blind:
        await warn(job, "⚠️ Gemini kinoni to‘liq ko‘ra olmadi (limit tugagan yoki Google band). Matnda xato bo‘lishi mumkin: "
                        "ovozga o‘qitishdan oldin tekshiring yoki keyinroq «🔄 Boshqa matn» ni bosing.")
    return script


async def own_story(job, st):
    """Foydalanuvchining o'z ssenariysi: so'zlariga tegilmaydi, faqat har gapga kinodan sahna topiladi."""
    text, dur = job.own_text, job.duration
    job.style = job.hero = ""
    await st.set("📝 Ssenariyingizga kinodan sahnalar tanlanmoqda… (1–3 daqiqa)", force=True)
    sents = own_sentences(text)
    n = len(sents)
    script = []
    for i, t in enumerate(sents):   # taxminiy joy — quyida aniqlanadi
        a = dur * (0.05 + 0.75 * i / max(1, n - 1))
        script.append({"matn": t, "start": round(a, 2), "end": round(min(dur, a + 25), 2)})
    await fit_visuals(job, script)
    if job.movie:
        try:
            await kadr.check_text(gem, HTTP, job, script, await get_frames(job, st))
        except Exception as e:
            log.warning("o'z ssenariysiga sahna ko'rib topilmadi: %r", e)
        for s, t in zip(script, sents):
            if s["matn"] != t:   # Gemini gapni almashtirgan — asl gap qaytariladi, sahnasi yig'ishda qayta topiladi
                s["matn"] = t
                s.pop("joylar", None)
    if not job.title:
        job.title = (job.name or "").strip()
    try:
        d = await asyncio.wait_for(gem.about(HTTP, job.name or "", sents, job.summary), 70)
        if not job.kind_manual and d.get("turi") in CODE_LABEL:
            job.kind = d["turi"]
        genres = music.clean_genres(d.get("janr"))
        if genres:
            job.genres, job.mood = genres, str(d.get("kayfiyat") or "").strip()[:60]
        job.caption = hide_title((d.get("izoh") or "").strip(), job)
        job.tags = clean_tags(d.get("heshteglar") or [], job)
    except Exception as e:
        log.warning("o'z ssenariysiga tavsif yozilmadi: %r", e)
    job.weak_model = False
    if spoken_end_text(job):
        script.append(cta_item(job, spoken_end_text(job)))
    job.last = time.time()
    log.info("o'z ssenariysi: %d gap", n)
    if job.own_text != text:   # shu orada yangilab yuborildi
        return await own_story(job, st)
    return script


async def warn(job, text):
    try:
        await bot.send_message(job.chat_id, text)
    except Exception:
        pass


async def write_checked(job):
    """Qiziqtiruvchi matn: reja → matn → muharrir → kadrlar (gemini.write_script)."""
    name = f"{job.name} ({job.asl_nomi})" if job.asl_nomi else job.name
    res = await gem.write_script(HTTP, name, job.duration, job.moments, job.variant, job.target_sec,
                                 job.summary, job.characters, job.style)
    job.hero = res.get("qahramon") or ""
    items = res.get("jumlalar") or []
    log.info("matn: %d so'z, %d gap, model %s", gemini.count_words([x.get("matn") or "" for x in items]), len(items),
             res.get("model"))
    job.weak_model = "lite" in (res.get("model") or "")
    return res


def build_script(job, res):
    dur = job.duration
    items = []
    for it in res.get("jumlalar") or []:
        t = re.sub(r"\s+", " ", (it.get("matn") or "")).strip()
        if t:
            items.append([t, gemini.parse_ts(it.get("boshlanish")), gemini.parse_ts(it.get("tugash"))])
    if len(items) < 2:
        raise ValueError("Gemini matn qaytarmadi")
    n = len(items)
    for i, it in enumerate(items):
        a, b = it[1], it[2]
        if a is None or a < 0 or a > dur - 2:
            a = dur * (0.05 + 0.85 * i / max(1, n - 1))
        if b is None or b <= a or b > dur:
            b = a + 20
        if b - a < 6:
            b = a + 6
        it[1], it[2] = round(a, 2), round(min(b, dur), 2)
    script = [{"matn": t, "start": a, "end": b} for t, a, b in items]
    job.title = (res.get("nomi") or job.name or "").strip()
    if not job.kind_manual and res.get("turi") in CODE_LABEL:
        job.kind = res["turi"]
    genres = music.clean_genres(res.get("janr"))
    if genres:
        job.genres = genres
        job.mood = str(res.get("kayfiyat") or "").strip()[:60]
    job.caption = hide_title((res.get("izoh") or "").strip(), job)
    job.tags = clean_tags(res.get("heshteglar") or [], job)
    if spoken_end_text(job):
        script.append(cta_item(job, spoken_end_text(job)))
    return script


def _title_words(job):
    """Kino nomi (yilsiz) — tavsif va heshteglarda chiqmasligi uchun."""
    res = []
    for t in (job.title, job.name):
        t = re.sub(r"[\(\[]?\b(19|20)\d\d\b[\)\]]?", "", t or "").strip(" -:,.")
        if len(t) >= 3:
            res.append(t)
    return res


def hide_title(text, job):
    word = "anime" if job.kind == "anime" else "kino"
    for t in _title_words(job):
        text = re.sub(re.escape(t), f"bu {word}", text, flags=re.I)
    # gap boshida bo'lsa — bosh harf bilan
    return re.sub(rf"(^|[.!?…]\s+)bu {word}", lambda m: m.group(1) + f"Bu {word}", text)


def clean_tags(tags, job):
    """Videoga mos 5 ta heshteg: #kino (yoki #anime), so'ng Gemini taklif qilganlari; yetmasa — janr va umumiylari."""
    banned = {re.sub(r"[\W_]+", "", t.lower()) for t in _title_words(job)}
    base, other = (ANIME_TAGS, BASE_TAGS) if job.kind == "anime" else (BASE_TAGS, ANIME_TAGS)
    base = base.split()
    out, seen = [], {t.lstrip("#").lower() for t in other.split()}   # boshqa turning umumiy heshteglari kirmaydi
    for t in base[:1] + [str(x) for x in tags] + [f"#{g}" for g in job.genres] + base[1:] + FILLER_TAGS.split():
        t = "#" + re.sub(r"[^\w]+", "", t.strip().lstrip("#"), flags=re.UNICODE)
        key = t[1:].lower()
        if len(key) < 2 or key in seen or any(b and (b in key or key in b) and len(key) > 3 for b in banned):
            continue
        seen.add(key)
        out.append(t)
    return out[:TAG_COUNT]


def insta_caption(job, text=None, tags=None):
    """Instagram tavsifi: «Kino kodi: 125» (yoki «Anime kodi: 125»), tagida kino haqida qisqa ma'lumot va 5 ta heshteg."""
    parts = []
    if ASK_CODE and job.code:
        parts.append(CODE_LABEL.get(job.kind, CODE_LABEL["kino"]).format(kod=job.code))
    text = text or job.caption
    if text:
        parts.append(text)
    parts.append(" ".join(clean_tags(tags or job.tags, job)))
    return "\n\n".join(parts)


def code_label(job):
    """Videoning pastidagi yozuv: «Kino kodi: 125» yoki «Anime kodi: 125» (kod o'chiq yoki yo'q bo'lsa — bo'sh)."""
    if not (CODE_VIDEO and job.code):
        return ""
    return CODE_LABEL.get(job.kind, CODE_LABEL["kino"]).format(kod=job.code)


def code_parts(job):
    """Uslubli yozuv uchun ikki bo'lak: («Kino kodi», «125»). Yozuv CODE_LABEL dagi «{kod}» dan oldingi qism."""
    tpl = CODE_LABEL.get(job.kind, CODE_LABEL["kino"])
    label = tpl.split("{kod}")[0].strip().rstrip(":—–-").strip()
    return (label or ("Anime kodi" if job.kind == "anime" else "Kino kodi")), str(job.code)


async def pick_code_style(job):
    """Shu kino videolaridagi kod uslubi. Kinoning birinchi videosida navbatdagi uslub olinadi (6 tasi aralash
    tartibda, tartib chatdagi qadalgan ro'yxatda saqlanadi — server qayta ishga tushsa ham davom etadi). Shu kinoning
    boshqa variantlarida (9:16, yangi ovoz, boshqa sahna, boshqa qo'shiq) o'sha uslub qoladi."""
    if isinstance(job.code_style, int) and 0 <= job.code_style < kodyozuv.COUNT:
        return job.code_style
    try:
        lib = await music.load(bot, job.chat_id, WORK_DIR)
        style, state = kodyozuv.next_style(lib.get("kod_uslub"))
        if not lib.get("_tmp"):
            lib["kod_uslub"] = state
            music.save_soon(bot, job.chat_id)
    except Exception as e:
        log.warning("kod uslubi tanlanmadi: %r — tasodifiy uslub", e)
        style = random.randrange(kodyozuv.COUNT)
    job.code_style = style
    log.info("kod yozuvi uslubi: %d (%s)", style + 1, kodyozuv.STYLES[style]["name"])
    asyncio.create_task(remember_job(job))
    return style


async def code_overlay(job, st=None):
    """Video yig'ishdan oldin: kod videoga yozilsa — kod hali yozilmagan bo'lsa so'raydi va kutadi
    («Kodsiz davom etish» tugmasi bor), uslubni tanlaydi. Qaytaradi: text_overlays uchun kalitlar."""
    if not CODE_VIDEO:
        return {}
    if not job.code and not job.code_skipped:
        job.code_wait = True
        pullik.leave(job)   # kod kutilayotganda navbat boshqalarga o'tadi
        try:
            if job.asking != "name":   # nom hali so'ralayotgan bo'lsa — kod savoli undan keyin o'zi keladi
                await ask_code(job)
            if st:
                await st.set("🔢 Kodni kutyapman — u videoga yoziladi. Kodsiz kerak bo‘lsa, "
                             "«➡️ Kodsiz davom etish» ni bosing.", force=True)
            await wait_for(lambda: job.code or job.code_skipped, CODE_WAIT_SEC)
        finally:
            job.code_wait = False
    if not job.code:
        return {"code": ""}
    style = await pick_code_style(job) if CODE_ON_VIDEO else None
    return {"code": code_label(job), "code_style": style, "code_parts": code_parts(job)}


def kind_button(job):
    return (f"🏷 {code_label(job) or ('Anime' if job.kind == 'anime' else 'Kino')}  🔁", "kind")


async def _detect_kind(job):
    try:
        kind = await asyncio.wait_for(gem.detect_kind(HTTP, job.name or "", job.file_name), 25)
    except Exception as e:
        return log.warning("kino/anime aniqlanmadi: %r", e)
    if not job.kind_manual and not job.title and kind in CODE_LABEL:
        job.kind = kind


async def ensure_kind(job):
    """Kino yoki anime ekanini bir marta aniqlaydi (kod savoli va tavsif uchun). Foydalanuvchi tanlaganiga yoki
    hikoya matni yozilganda aniqlanganiga tegmaydi."""
    if job.kind_manual or job.title or not GEMINI_API_KEY:
        return
    if job.kind_task is None:
        job.kind_task = asyncio.create_task(_detect_kind(job))
    await asyncio.shield(job.kind_task)


def code_question(job):
    """Kod savoli: matni va tugmalari (kino/anime almashtirish; video tayyor bo'lsa — kodsiz tavsif)."""
    job.code_asked = job.kind
    word, other = ("Anime", "kino") if job.kind == "anime" else ("Kino", "anime")
    text = (f"🔢 <b>{word} kodini</b> yozing — Instagram tavsifining boshiga qo‘yaman"
            + (" va videoga yozaman." if CODE_VIDEO else " (videoga yozilmaydi).")
            + "\nMasalan: <i>125</i>")
    rows = [[(f"🏷 Bu {word.lower()} emas, {other}", "codekind")]]
    if job.code_wait:
        rows.append([("➡️ Kodsiz davom etish", "nocode")])
    elif job.caption_wait:
        rows.append([("📝 Kodsiz tavsif", "nocode")])
    return text, kb(*rows)


async def ask_code(job):
    job.asking = "code"
    await ensure_kind(job)
    if job.asking != "code" or job.code:   # kod shu orada yozib bo'lingan
        return
    text, markup = code_question(job)
    await bot.send_message(job.chat_id, text, reply_markup=markup)


async def send_caption(job, text=None, tags=None):
    """Instagram tavsifini yuboradi. Kod hali yozilmagan bo'lsa — so'raydi va tavsifni kod kelgach yuboradi."""
    if ASK_CODE and not job.code and not job.code_skipped:
        job.caption_wait = (text, tags)
        return await ask_code(job)
    job.caption_wait = None
    job.last_caption = (text, tags)
    await ensure_kind(job)
    cap = insta_caption(job, text, tags)
    await bot.send_message(job.chat_id, "📝 <b>Instagram uchun tavsif</b> (bosib nusxalang):\n\n"
                                        f"<pre>{esc(cap)[:3800]}</pre>")


async def fit_visuals(job, script):
    """Foydalanuvchi o'z matnini yuborsa — har gapga kinodan mos joy tanlanadi (bo'lmasa eski tartib qoladi)."""
    story = [s for s in script if not s.get("cta")]
    if not job.moments or not job.duration:
        return
    try:
        t = await asyncio.wait_for(gem.pick_visuals(HTTP, [s["matn"] for s in story], {}, job.moments, job.duration, 0), 70)
    except Exception as e:
        log.warning("o'z matniga kadr tanlanmadi: %r", e)
        return
    for i, s in enumerate(story):
        a, b = gemini.parse_ts((t.get(i) or {}).get("boshlanish")), gemini.parse_ts((t.get(i) or {}).get("tugash"))
        if a is not None and 0 <= a < job.duration - 10:
            s["start"], s["end"] = round(a, 2), round(min(job.duration, max(a + 6, b or a + 25)), 2)
    log.info("o'z matni: %d/%d gapga kadr tanlandi", len(t), len(story))


def remap_script(job, sentences):
    """Foydalanuvchi matnni o'zgartirsa, yangi gaplarga eski sahna oraliqlarini tartib bo'yicha beradi."""
    story = [s for s in job.script if not s.get("cta")] or job.script
    cta = next((s for s in job.script if s.get("cta")), None)
    new_cta = None
    if cta and job.code and len(sentences) >= 2 and job.code in sentences[-1]:
        new_cta = dict(cta, matn=sentences[-1])
        sentences = sentences[:-1]
    m, n = len(sentences), len(story)
    out = []
    for j, t in enumerate(sentences):
        k = 0 if m == 1 or n == 1 else round(j * (n - 1) / (m - 1))
        out.append({"matn": t, "start": story[k]["start"], "end": story[k]["end"]})
    if new_cta:
        out.append(new_cta)
    return out


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row]
                                                 for row in rows])


async def remember_job(job):
    """Kino ma'lumotini chatdagi qadalgan faylga yozib qo'yadi — server qayta ishga tushsa, «Davom ettirish» mumkin bo'lsin."""
    try:
        lib = await music.load(bot, job.chat_id, WORK_DIR)
        meta = {"msg_id": job.msg_id, "file_id": job.file_id, "size": job.size, "file_name": job.file_name,
                "name": job.name, "code": job.code, "t": int(time.time()),
                "kind": job.kind, "kind_manual": job.kind_manual}
        if job.code_style is not None:   # davom ettirilganda ham shu kinoning yozuv uslubi o'zgarmasin
            meta["code_style"] = job.code_style
        if job.want:
            meta["want"] = job.want
        if job.own_text:
            meta["own_text"] = job.own_text
        if job.plain.get("cands"):  # oddiy video sahnalari (matnsiz ham) — qayta ishga tushsa o'sha sahna qoladi
            meta["plain"] = {"cands": job.plain["cands"], "idx": job.plain.get("idx", -1),
                             "used": [list(x) for x in job.plain.get("used", [])]}
        if job.moments:  # Gemini topgan lahzalar — davom ettirishda kinoni qayta eshittirish shart emas
            meta.update(moments=job.moments, summary=job.summary, characters=job.characters, korildi=job.korildi,
                        asl_nomi=job.asl_nomi)
        if job.genres:
            meta.update(genres=job.genres, mood=job.mood)
        if job.script:  # matn ham saqlanadi — davom ettirishda Gemini qayta ishlamaydi
            meta.update(style=job.style, hero=job.hero, script=job.script, moments=job.moments, summary=job.summary, characters=job.characters,
                        title=job.title, caption=job.caption, tags=job.tags, target_sec=job.target_sec,
                        kind=job.kind, kind_manual=job.kind_manual, music_id=job.music_id, no_music=job.no_music)
        lib["job"] = meta
        music.save_soon(bot, job.chat_id)
    except Exception as e:
        log.warning("ish ma'lumoti saqlanmadi: %r", e)


async def resume_job(uid, chat_id):
    """Saqlangan kino ma'lumotidan ishni qaytadan boshlaydi (kino Telegram'dan qayta yuklanadi)."""
    lib = await music.load(bot, chat_id, WORK_DIR)
    meta = lib.get("job") or {}
    if not meta.get("msg_id"):
        return await bot.send_message(chat_id, "Davom ettiradigan ish topilmadi. Kinoni qaytadan yuboring 🎬")
    if not await pullik.kino_ok(uid, JOBS.get(uid)):
        return
    old = JOBS.pop(uid, None)
    if old:
        await drop_job(old)
    d = os.path.join(WORK_DIR, f"{uid}_{int(time.time())}")
    os.makedirs(d, exist_ok=True)
    job = Job(uid=uid, chat_id=chat_id, dir=d, msg_id=meta["msg_id"], file_id=meta.get("file_id", ""),
              size=int(meta.get("size") or 0), file_name=meta.get("file_name") or "kino.mp4",
              name=meta.get("name"), code=meta.get("code"))
    job.kind, job.kind_manual = meta.get("kind") or "kino", bool(meta.get("kind_manual"))
    if isinstance(meta.get("code_style"), int):
        job.code_style = meta["code_style"]
    job.genres, job.mood = list(meta.get("genres") or []), meta.get("mood") or ""
    job.want = meta.get("want") or ""
    job.own_text = meta.get("own_text") or ""
    pl = meta.get("plain") or {}
    if pl.get("cands"):
        job.plain.update(cands=pl["cands"], idx=int(pl.get("idx", -1)), used=[tuple(x) for x in pl.get("used") or []])
    if meta.get("moments"):
        job.moments = meta["moments"]
        job.summary, job.characters = meta.get("summary") or "", meta.get("characters") or []
        job.korildi, job.asl_nomi = bool(meta.get("korildi")), meta.get("asl_nomi") or ""
    if meta.get("script"):
        job.script, job.moments = meta["script"], meta.get("moments") or []
        job.style, job.hero = meta.get("style") or "", meta.get("hero") or ""
        job.summary, job.characters = meta.get("summary") or "", meta.get("characters") or []
        job.title, job.caption, job.tags = meta.get("title") or "", meta.get("caption") or "", meta.get("tags") or []
        job.target_sec = min(LEN_CHOICES[-1], int(meta.get("target_sec") or DEFAULT_LEN))
        job.kind, job.kind_manual = meta.get("kind") or "kino", bool(meta.get("kind_manual"))
        job.music_id, job.no_music = meta.get("music_id"), bool(meta.get("no_music"))
        if not END_SPOKEN_ON:
            job.script = [x for x in job.script if not x.get("cta")] or job.script
        else:
            update_spoken_end(job, keep_custom=True)
    JOBS[uid] = job
    pullik.kino_take(job)
    sm = await bot.send_message(chat_id, f"🔁 Davom ettiryapman: kinoni qaytadan yuklab olyapman ({human_mb(job.size)})…")
    job.status = Status(chat_id, sm.message_id)
    job.task = asyncio.create_task(analyse(job))
    await ask_next(job)


async def drop_job(job):
    pullik.dropped(job)
    if job.task and not job.task.done():
        job.task.cancel()
    if job.kadr_task and not job.kadr_task.done():
        job.kadr_task.cancel()
        await asyncio.gather(job.kadr_task, return_exceptions=True)
    shutil.rmtree(job.dir, ignore_errors=True)


BUSY: dict[int, int] = {}   # chat → hozir ketayotgan og'ir ishlar soni (ichma-ich chaqiruvlar uchun)


async def mark_busy(job, what):
    """Og'ir ish boshlandi: belgi chatdagi qadalgan ro'yxatga yoziladi. Server kutilmaganda o'chsa (masalan, xotira
    yetmay) va qayta yonsa — shu belgidan bilib, foydalanuvchiga «ish to'xtab qoldi» deb xabar beramiz."""
    BUSY[job.chat_id] = BUSY.get(job.chat_id, 0) + 1
    try:
        lib = await music.load(bot, job.chat_id, WORK_DIR)
        if not lib.get("_tmp") and (lib.get("ish") or {}).get("nima") != what:
            lib["ish"] = {"nima": what, "t": int(time.time())}   # ichma-ich ishda — oxirgi bosqich nomi
            music.save_soon(bot, job.chat_id)
    except Exception as e:
        log.warning("ish belgisi yozilmadi: %r", e)


async def clear_busy(chat_id):
    n = BUSY.get(chat_id, 0) - 1
    if n > 0:
        BUSY[chat_id] = n
        return
    BUSY.pop(chat_id, None)
    try:
        lib = await music.load(bot, chat_id, WORK_DIR)
        if lib.pop("ish", None) is not None:
            music.save_soon(bot, chat_id)
    except Exception as e:
        log.warning("ish belgisi o'chirilmadi: %r", e)


async def ask_next(job):
    if not job.name:
        job.asking = "name"
        await bot.send_message(job.chat_id, "🎬 Kino nomini yozing.\nMasalan: <i>Pet Sematary 2019</i>")
    elif ASK_CODE and not job.code:
        await ask_code(job)
    else:
        job.asking = None


async def wait_for(cond, seconds):
    end = time.time() + seconds
    while not cond() and time.time() < end:
        await asyncio.sleep(1)
    return cond()


# ---------------- 1-bosqich: kinoni olish va matn yozish ----------------

async def download_movie(job):
    st = job.status
    ext = os.path.splitext(job.file_name)[1].lower() or ".mp4"
    path = os.path.join(job.dir, "movie" + (ext if len(ext) <= 6 else ".mp4"))
    free = shutil.disk_usage(job.dir).free
    if free < job.size + 300 * 1024 * 1024:
        raise RuntimeError(f"Serverda joy yetmayapti (bo‘sh: {human_mb(free)})")
    t0 = time.time()
    if BIG is not None and job.size > 0:
        def progress(done, total):
            job.last = time.time()
            pct = done * 100 // max(1, total)
            speed = done / max(1.0, time.time() - t0)
            st.soon(f"⬇️ Yuklab olinmoqda: {pct}% ({human_mb(done)} / {human_mb(total)}, {speed / 1048576:.1f} MB/s)")
        await BIG.download(job.msg_id, path, progress)
    elif job.size <= BOT_API_LIMIT:
        await bot.download(job.file_id, destination=path, timeout=600)
    else:
        raise RuntimeError("Fayl 20 MB dan katta. Serverga API_ID va API_HASH kiritilmagan.")
    log.info("yuklandi %s %.0fs", human_mb(os.path.getsize(path)), time.time() - t0)
    return path


async def analyse(job):
    """Kinoni yuklash (kerak bo'lsa) → ovozni ajratish → Gemini lahzalar → matn → foydalanuvchiga yuborish."""
    st = job.status
    gemini.NOTIFY.set(st.soon)
    try:
        await mark_busy(job, "kino tahlili")
        await pullik.enter(job, st)
        if not job.movie:
            await st.set("⬇️ Yuklab olinmoqda…", force=True)
            path = await download_movie(job)
            info = await video.probe(path)
            if not info["video"] or info["duration"] < 20:
                raise RuntimeError("Bu fayl kino emasga o‘xshaydi (video topilmadi yoki juda qisqa)")
            job.movie, job.duration, job.has_audio = path, info["duration"], info["audio"]
            job.out_px = video.out_size(info.get("side", 0))
            job.boost = video.needs_boost(info.get("side", 0))
            if not job.has_audio:
                raise RuntimeError("Kinoda ovoz yo‘lagi yo‘q — Gemini voqealarni eshita olmaydi")
        job.last = time.time()
        if not job.chunks and not job.moments:
            await st.set("🎧 Kinoning ovozi ajratilmoqda… (bepul serverda 5–10 daqiqa)", force=True)
            t0 = time.time()
            async with HEAVY:
                job.chunks = await video.extract_audio_chunks(job.movie, job.dir, job.duration)
            log.info("ovoz ajratildi: %d bo'lak, %.0fs", len(job.chunks), time.time() - t0)
        # oddiy video so'ralgan bo'lsa nomni uzoq kutmaymiz (5 daqiqadan keyin fayl nomi olinadi)
        t_wait = time.time()
        await wait_for(lambda: job.name or (job.want == "plain" and time.time() - t_wait > 300),
                       1800 if owner_only(job.uid) else 300)   # mijoz navbatdagi o'rinni uzoq band qilmasin
        if not job.name:
            job.name = os.path.splitext(job.file_name)[0]
        if not job.moments:
            t0 = time.time()
            moments, summaries, chars = [], [], {}
            if job.want != "plain" and not job.kadrlar and not job.script:
                job.kadr_task = asyncio.create_task(frames_early(job))
            for k, (cpath, mime, start, length) in enumerate(job.chunks):
                n = len(job.chunks)
                await st.set(f"🤖 Gemini kinoni eshityapti{f' ({k + 1}/{n})' if n > 1 else ''}… Bu bir necha daqiqa oladi.",
                             force=True)
                part = await gem.scene_log(HTTP, cpath, mime, job.name, k, n, start, length)
                moments += part["moments"]
                if part["summary"]:
                    summaries.append(part["summary"])
                for c in part["characters"]:
                    chars.setdefault(c["ism"].lower(), c)
                job.last = time.time()
            if len(moments) < 3:
                raise RuntimeError("Gemini kinodan yetarli voqea topmadi")
            moments.sort(key=lambda m: m["t"])
            job.moments, job.summary, job.characters = moments, " ".join(summaries), list(chars.values())
            log.info("Gemini lahzalar: %d ta, %.0fs", len(moments), time.time() - t0)
            asyncio.create_task(remember_job(job))
            for cpath, *_ in job.chunks or []:
                try:
                    os.remove(cpath)  # diskni bo'shatish: lahzalar topildi, ovoz bo'laklari endi kerak emas
                except OSError:
                    pass
        if not job.script and job.want != "plain":
            await st.set("✍️ Hikoya matni yozilmoqda…", force=True)
            if CODE_ENABLED and not job.code:
                await wait_for(lambda: job.code, 1800)
            job.target_sec = await get_len(job.chat_id)
            t0 = time.time()
            job.script = await write_story(job, st)
            log.info("matn yozildi: %.0fs", time.time() - t0)
        job.last = time.time()
        asyncio.create_task(remember_job(job))
        if job.want == "plain":
            # «⚡ Oddiy video» bosilgan: matn kutilmaydi, eng qiziq sahna darhol tanlanib, video yasaladi
            await st.set("✅ Kino tahlil qilindi — oddiy video yasalmoqda 👇", force=True)
            if not plain_ready(job):
                await plain_job(job)
            return
        await st.set("✅ Matn tayyor! Pastda 👇", force=True)
        await send_script(job)
    except asyncio.CancelledError:
        if job.kadr_task:
            job.kadr_task.cancel()
        raise
    except Exception as e:
        log.exception("analyse xato")
        pullik.failed(job)
        await st.set(f"❌ Xatolik: {gemini_err(e)}", force=True)
        rows = [[("🔁 Qayta urinish", "retry")]]
        if job.movie and job.moments and not job.script:
            rows.append([("🎵 Oddiy video (ovozsiz)", "plain")])  # unga hikoya matni kerak emas
            text = ("Hikoya matnini yozib bo‘lmadi. «🔁 Qayta urinish» ni bosing yoki hozircha ovozsiz "
                    "«🎵 Oddiy video» yasating.")
        else:
            text = "Qayta urinib ko‘rasizmi?"
        await bot.send_message(job.chat_id, text, reply_markup=kb(*pullik.rows(job.uid, rows)))
    finally:
        pullik.leave(job)
        await clear_busy(job.chat_id)


async def send_script(job):
    body = "\n\n".join(esc(s["matn"]) for s in job.script)
    title = f"🎬 <b>{esc(job.title)}</b>\n" if job.title else ""
    if job.genres:
        title += f"🎭 Janr: {esc(', '.join(job.genres))} — qo‘shiq shunga mos tanlanadi\n"
    title += "\n" if title else ""
    text = (f"{title}🎙 <b>Shu matnni o‘qib, ovozli xabar yuboring:</b>\n\n{body}\n\n"
            "💡 <i>Har gapdan keyin bir lahza to‘xtab o‘qing — sahnalar ovozga aniq mos tushadi. "
            "Matnni o‘zgartirmoqchi bo‘lsangiz, o‘zgartirilgan matnni yozib yuboring.</i>")
    if SPOKEN_END and ASK_CODE and not job.code and not job.code_skipped:
        word = "Anime" if job.kind == "anime" else "Kino"
        text += (f"\n\n🔢 <i>{word} kodini yozsangiz, matn oxiriga «{esc(end_text_for(job.kind, '…'))}» gapi "
                 "qo‘shiladi.</i>")
    if job.weak_model and owner_only(job.uid):
        text += ("\n\n⚠️ <i>Kuchli Gemini’ning bugungi bepul limiti tugagan, matnni yengil model yozdi. Yoqmasa — "
                 "«🔄 Boshqa matn» ni bosing (limit har kuni soat 13:00 da yangilanadi).</i>")
    text += "\n\n🎵 <i>Ovozsiz video kerak bo‘lsa — «Oddiy video»: kinoning eng qiziq sahnasi + qo‘shiq.</i>"
    rows = [[("🎵 Oddiy video (ovozsiz)", "plain")], [("🔄 Boshqa matn", "regen")],
            [("🙋 «Men» uslubida matn", "regen_men")]]
    if CODE_VIDEO and job.code:
        rows.append([kind_button(job)])
    if ELEVEN_KEY:
        rows.insert(0, [("🤖 ElevenLabs ovozida o‘qit", "tts")])
    if GEMINI_API_KEY:
        rows.insert(0, [("🗣 Gemini ovozida o‘qit", "gtts")])
    await bot.send_message(job.chat_id, text, reply_markup=kb(*pullik.rows(job.uid, rows)))


async def regen(job, style=""):
    if job.script and not await pullik.regen_ok(job):
        return
    st = Status(job.chat_id, (await bot.send_message(job.chat_id, "✍️ Yangi matn yozilmoqda…")).message_id)
    gemini.NOTIFY.set(st.soon)
    try:
        job.variant += 1
        job.style = style
        if job.script:   # «🔄 Boshqa matn» — endi Gemini'ning o'z matni kerak
            job.own_text = ""
        job.target_sec = await get_len(job.chat_id)
        job.script = await write_story(job, st)
        asyncio.create_task(remember_job(job))
        await st.delete()
        await send_script(job)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("regen xato")
        await st.set(f"❌ Xatolik: {gemini_err(e)}", force=True)


# ---------------- 2-bosqich: ovoz kelgach videoni yig'ish ----------------

async def render(job):
    if not await pullik.video_start(job):
        job.busy = None
        return
    job.busy = "render"
    job.mode = "story"
    vlen = await video.audio_duration(job.voice)
    st = Status(job.chat_id, (await bot.send_message(
        job.chat_id, f"🎙 Ovoz qabul qilindi ({fmt_sec(vlen)}). Video yig‘ilmoqda…")).message_id)
    try:
        await mark_busy(job, "hikoya-video")
        wav = os.path.join(job.dir, "voice.wav")
        await video.voice_to_wav(job.voice, wav)
        vs, ve, pauses, level = video.speech_layout(wav)
        script = job.voice_script or job.script   # ovozda aynan qaysi gaplar o'qilgan
        weights = [video.text_weight(s["matn"]) for s in script]
        segs = None
        if job.voice_anchors:
            segs = video.bounds_from_anchors(vs, ve, job.voice_anchors, weights, pauses)
            if segs:
                log.info("ovoz moslash: ElevenLabs vaqtlari ishlatildi")
        if not segs:
            try:
                await st.set("🎧 Ovozingizdagi har bir gap qayerda boshlanishi aniqlanmoqda…", force=True)
                amp3 = os.path.join(job.dir, "voice_align.mp3")
                await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", wav, "-c:a", "libmp3lame", "-b:a",
                                 "48k", amp3], timeout=300)
                anchors = await gemini.align_voice(gem, HTTP, amp3, [s["matn"] for s in script])
                segs = video.bounds_from_anchors(vs, ve, anchors, weights, pauses)
                log.info("ovoz moslash: %d/%d gap topildi", len(anchors), len(weights))
            except Exception as e:
                log.warning("ovozni Gemini bilan moslab bo'lmadi: %r", e)
        if not segs:
            segs = video.sentence_bounds(vs, ve, pauses, weights)
        log.info("gaplar (ovoz): %s", [round(a, 1) for a, _ in segs])
        log.info("oraliqlar (kino): %s", [(round(s["start"]), round(s["end"])) for s in script])
        seg_durs = [b - a for a, b in segs]
        seg_durs[-1] += TAIL
        total = float(sum(seg_durs))
        windows = [(s["start"], s["end"]) for s in script]
        shots = video.plan_shots(seg_durs, windows, job.duration, base_len=2.0 if total < 75 else 2.4 if total < 130 else 2.8)
        maxrate = video.video_maxrate(total, video_mb())
        has_cta = False  # oxirida «@bot / KOD» yozuvi yo'q (kod yoqilgan bo'lsa — butun video davomida pastda)
        cta = None
        last = len(script) - 1
        vfiles, afiles, used = [], [], []
        kod = await code_overlay(job, st)   # kod videoga yoziladi: uslubi shu kino uchun tanlanadi
        await st.set("⏳ Navbat kutilmoqda…", force=True)
        await match_shots(job, st, script, shots)
        async with HEAVY:
            t0 = time.time()
            starts = []
            cta_first = next((i for i, sh in enumerate(shots) if has_cta and sh["sentence"] == last), None)

            async def render_one(i):
                is_cta = has_cta and shots[i]["sentence"] == last
                ov = video.text_overlays(job.dir, WATERMARK, cta if is_cta else None, fade=i == cta_first,
                                         size=job.out_px, **kod)
                vo, ao = os.path.join(job.dir, f"shot_{i:03d}.mp4"), os.path.join(job.dir, f"shot_{i:03d}.wav")
                await video.render_shot(job.movie, starts[i], shots[i]["frames"], vo, ao, job.has_audio, ov, maxrate,
                                        job.out_px, boost=job.boost, thumbs=thumb_path(job, i))
                return vo, ao

            for i, sh in enumerate(shots):
                d = sh["frames"] / video.FPS
                if sh.get("aniq") and not video._overlaps(sh["t"], d, used, gap=0.0):
                    t = sh["t"]                 # ko'rib tanlangan kadr — siljitilmaydi
                else:                           # taxminiy joy keyingi gaplarga tanlangan kadrlarni band qilmasin
                    keep = [(x["t"], x["t"] + x["frames"] / video.FPS) for x in shots[i + 1:] if x.get("aniq")]
                    t = await video.choose_start(job.movie, sh["t"], d, job.duration, used + keep)
                used.append((t, t + d))
                starts.append(t)
                vo, ao = await render_one(i)
                vfiles.append(vo)
                afiles.append(ao)
                job.last = time.time()
                left = (time.time() - t0) / (i + 1) * (len(shots) - i - 1)
                eta = f" (taxminan {max(1, round(left / 60))} daqiqa qoldi)" if i >= 2 else ""
                await st.set(f"✂️ Sahnalar qirqilmoqda: {i + 1}/{len(shots)}{eta}")
        await clean_shots(job, st, shots, starts, used, render_one)
        async with HEAVY:
            job.concat = os.path.join(job.dir, "video.mp4")
            job.bg = os.path.join(job.dir, "bg.wav")
            await video.concat(vfiles, job.concat)
            await video.concat(afiles, job.bg)
            for f in vfiles + afiles + [thumb_path(job, i) for i in range(len(shots))]:
                if os.path.exists(f):
                    os.remove(f)
            log.info("sahnalar: %d ta, %.0fs", len(shots), time.time() - t0)
        job.timing = {"vs": vs, "ve": ve, "total": total, "level": level}
        job.square = None
        await finish(job, job.layout, st)
    except asyncio.CancelledError:
        try:  # eski holat xabari «qotib» qolmasin
            await asyncio.wait_for(st.set("⏹ Bu yig‘ish to‘xtatildi.", force=True), 10)
        except Exception:
            pass
        raise
    except Exception as e:
        log.exception("render xato")
        pullik.failed(job)
        await st.set(f"❌ Video yig‘ishda xatolik: {short_err(e)}", force=True)
    finally:
        job.busy = None
        await clear_busy(job.chat_id)


async def vertical_from(job, square, out, concat, total, plain, st):
    """9:16 variant. Sahnalar o'zgarmagan bo'lsa (faqat musiqa almashgan) — eski 9:16 videoning tasviri olinib, yangi
    ovoz qo'yiladi (bir necha soniya). Aks holda to'liq qayta kodlanadi (bepul serverda bir necha daqiqa)."""
    stamp = os.path.getmtime(concat) if concat and os.path.exists(concat) else None
    if stamp is not None and os.path.exists(out) and job.vert_stamp.get(out) == stamp:
        tmp = out + ".yangi.mp4"
        await video.swap_audio(out, square, tmp)
        os.replace(tmp, out)
        return
    if st:
        await st.set("📐 9:16 variant tayyorlanmoqda…", force=True)
    await video.make_vertical(square, out, total, job.out_px, plain=plain, mb=video_mb())
    job.vert_stamp[out] = stamp


def remember_result(job, ids, mode):
    """Tayyor video xabarlarini eslab qoladi: ularga reply qilib yuborilgan musiqa shu videoga qo'yiladi."""
    for mid in ids or []:
        if mid:
            job.result_msgs[mid] = mode
    while len(job.result_msgs) > 30:
        job.result_msgs.pop(next(iter(job.result_msgs)))
    job.done_at = time.time()


async def finish(job, layout, st=None, caption=True):
    """Ovozlarni aralashtirib 4:5 videoni yasaydi (kerak bo'lsa 9:16 variantini ham) va yuboradi.
    caption=False — Instagram tavsifi qayta yuborilmaydi (masalan, faqat musiqa almashganda)."""
    job.busy = "render"
    job.mode = "story"
    delivered, ready_out = False, None   # Telegram'ga ketdimi / qaysi tayyor fayl yuborilayotgan edi
    try:
        await mark_busy(job, "hikoya-video")
        if st is None:
            st = Status(job.chat_id, (await bot.send_message(job.chat_id, "🎞 Video tayyorlanmoqda…")).message_id)
        await st.set("🎞 Yakuniy video tayyorlanmoqda…", force=True)
        mus = None
        if not (job.square and os.path.exists(job.square)):
            mus = await ensure_music(job)
        async with HEAVY:
            t0 = time.time()
            if not (job.square and os.path.exists(job.square)):
                sq = os.path.join(job.dir, "kino_1x1.mp4")
                tm = job.timing
                await video.final_mux(job.concat, job.bg, job.voice, tm["vs"], tm["ve"], tm["total"], sq, tm["level"],
                                      music=mus, size=job.out_px)
                job.square = sq
                job.music_name = music_label(mus)
                job.music_miss = "" if mus else job.music_why
            out, w, h = job.square, job.out_px, video.frame_h(job.out_px)
            if layout == "vertical":
                out = os.path.join(job.dir, "kino_9x16.mp4")
                if not os.path.exists(out) or os.path.getmtime(out) < os.path.getmtime(job.square):
                    await vertical_from(job, job.square, out, job.concat, job.timing["total"], False, st)
                w, h, _ = video.vertical_dims(job.out_px)
            log.info("yakuniy %s %.0fs", layout, time.time() - t0)
        job.layout = layout
        note = "✅ Tayyor!"
        if job.genres:
            note += f"\n🎭 Janr: {esc(', '.join(job.genres))}"
        if job.music_name:
            note += f"\n🎵 Musiqa: {esc(job.music_name)}"
        elif job.music_miss and not job.no_music:
            note += f"\n🔇 Musiqa qo‘shilmadi: {esc(job.music_miss)}"
        note += ("\n🎙 Boshqa ovoz yuborsangiz — qayta yig‘aman.\n✏️ Matnni o‘zgartirish uchun yangi matnni yozing."
                 "\n🎶 O‘z musiqangiz: pastdagi tugmani bosing yoki musiqani shu videoga reply qiling.")
        other = ("📐 9:16 (Reels)", "v916") if layout == "square" else ("🖼 4:5 (lenta)", "v11")
        rows = [[other]]
        if job.music_name:
            rows.append([("🎵 Boshqa musiqa", "mnext"), ("🔇 Musiqasiz", "mnone")])
        elif job.no_music or job.music_miss:
            rows.append([("🎵 Musiqa qo‘shish", "mback")])
        rows.append([("🎶 O‘z musiqamni qo‘yish", "mown")])
        if job.custom_music and job.custom_src and not job.no_music:
            rows.append([("💾 Bu musiqani ro‘yxatga saqlash", "msave")])
        rows.append([("🔄 Boshqa matn", "regen"), ("🎵 Oddiy video", "plain")])
        rows.append([("🙋 «Men» uslubida matn", "regen_men")])
        rows.append([("🔼 4K qilish", "up4k")])
        job.last_out, job.last_total = out, job.timing["total"]
        ready_out = out
        ids = await send_result(job, out, job.timing["total"], w, h, note, rows, st)
        delivered = True
        pullik.video_done(job)
        remember_result(job, ids, "story")
        await st.delete()
        if caption:
            await send_caption(job)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("finish xato")
        pullik.failed(job)
        net = isinstance(e, TelegramNetworkError)
        if st:
            await st.set("❌ Telegram bilan ulanish uzildi." if net else
                         f"❌ Video tayyorlashda xatolik: {short_err(e)}", force=True)
        if net and not delivered and ready_out and os.path.exists(ready_out) and story_ready(job):
            await offer_resend(job, "v916" if job.layout == "vertical" else "v11")
    finally:
        job.busy = None
        job.last = time.time()
        await clear_busy(job.chat_id)


# ---------------- Oddiy video: eng qiziq sahna + qo'shiq, effektsiz ----------------

def story_ready(job):
    return bool(job.concat and os.path.exists(job.concat) and job.bg and job.timing)


def plain_ready(job):
    p = job.plain
    return bool(p.get("concat") and os.path.exists(p["concat"]) and p.get("bg") and p.get("total"))


def clamp_len(s, e, dur):
    """Sahna uzunligini PLAIN_MIN–PLAIN_MAX oralig'iga va kino ichiga keltiradi."""
    s = max(0.0, s)
    e = min(e, dur - 0.5)
    if e - s > PLAIN_MAX:
        e = s + PLAIN_MAX
    if e - s < PLAIN_MIN:
        e = min(dur - 0.5, s + PLAIN_MIN)
        s = max(0.0, e - PLAIN_MIN)
    return s, e


def fallback_scenes(job, excl):
    """Gemini band bo'lsa: kuchli lahzalar eng zich joylashgan oraliqlardan sahna tanlaymiz."""
    dur = job.duration
    lo, hi = min(120.0, dur * 0.05), dur * 0.85
    moms = [m for m in job.moments or [] if lo <= m["t"] <= hi]
    strong = [m["t"] for m in moms if m.get("kuchli")]
    density = {id(m): sum(1 for x in strong if m["t"] - 5 <= x <= m["t"] + 75) for m in moms}
    pool = sorted(moms, key=lambda m: (not m.get("kuchli"), -density[id(m)]))  # avval kuchlilar, zichi birinchi
    res = []
    for m in pool:
        a = max(0.0, m["t"] - 8)
        b = min(dur - 1, a + 75)
        taken = list(excl) + [(r["start"], r["end"]) for r in res]
        if b - a < PLAIN_MIN or any(a < ue and b > us for us, ue in taken):
            continue
        res.append({"start": a, "end": b, "nima": m.get("voqea") or "", "izoh": ""})
        if len(res) == 3:
            break
    return res


async def match_shots(job, st, script, shots):
    """Kadrlarni kinoni ko'rib, diktor gaplariga moslaydi (kadr.py). Ishlamasa — taxminiy joylar qoladi."""
    try:
        t0 = time.time()
        await get_frames(job, st)
        await st.set("👀 Har bir gapga mos kadr tanlanmoqda… (1–4 daqiqa)", force=True)
        await kadr.match(gem, HTTP, job, script, shots, job.kadrlar)
        log.info("kadr moslash: %.0fs", time.time() - t0)
    except Exception as e:
        log.warning("kadrlarni ko'rib moslab bo'lmadi, taxminiy joylar qoladi: %r", e)
        try:
            await bot.send_message(job.chat_id, "⚠️ Gemini kadrlarni ko‘rib chiqa olmadi, shuning uchun bu videoda kadrlar "
                                                "taxminan tanlanadi. Gapga mos kelmaydigan joylar bo‘lishi mumkin.")
        except Exception:
            pass
    job.last = time.time()


async def clean_shots(job, st, shots, starts, used, render_one):
    """Qirqilgan sahnalarda begona yozuv (kinoga kuydirilgan reklama, titr) bo'lsa — o'sha sahnalar boshqa joydan
    qayta olinadi. Avval arzon belgilar, keyin Gemini kadrlarga qarab tasdiqlaydi. Ko'pi bilan 3 aylana."""
    todo, avoid = list(range(len(shots))), []
    for rnd in range(4):
        frames, owner, bad = [], [], {}
        for i in todo:
            try:
                th = yozuv.read_thumbs(thumb_path(job, i))
            except OSError:
                continue
            kinds = list(yozuv.bad_frames(th).values())
            if kinds:
                bad[i] = kinds[0]
            elif len(th):
                for f in ([th[0]] if len(th) < 3 else [th[0], th[-1]]):
                    frames.append(f)
                    owner.append(i)
        for n, k in (await yozuv.ask(gem, HTTP, frames)).items():
            bad.setdefault(owner[n], k)
        if not bad:
            break
        log.info("begona yozuv: %s", {i: (k, round(starts[i], 1)) for i, k in bad.items()})
        if rnd == 3:
            break
        await st.set(f"🧹 {len(bad)} ta kadrda reklama yoki titr topildi — boshqa kadr bilan almashtirilyapti…", force=True)
        for i in bad:
            avoid.append((starts[i] - 12.0, starts[i] + 14.0))
        async with HEAVY:
            for i in bad:
                d = shots[i]["frames"] / video.FPS
                busy = [u for j, u in enumerate(used) if j != i] + avoid
                t0 = starts[i]
                best = next((t for t in shots[i].get("zaxira") or [] if not video._overlaps(t, d, busy)), None)
                for off in () if best is not None else (18, -22, 40, -45, 75, -80, 130, -140, 220):
                    t = t0 + off
                    if not min(150.0, job.duration * 0.03) <= t <= job.duration * 0.85:
                        continue
                    c = await video.choose_start(job.movie, t, d, job.duration, busy)
                    if not video._overlaps(c, d, busy):
                        best = c
                        break
                if best is None:
                    continue
                starts[i], used[i] = best, (best, best + d)
                await render_one(i)
                job.last = time.time()
        todo = list(bad)


def thumb_path(job, i):
    return os.path.join(job.dir, f"kichik_{i:03d}.raw")


async def refine_bounds(job, cand):
    """Gemini taxminiy oralig'ini aniqlaydi: sahna atrofini eshittirib aniq boshi/oxirini so'raydi, keyin
    kesish joylarini kadr almashgan va jim (gap o'rtasi bo'lmagan) nuqtalarga yopishtiradi."""
    a, b = cand["start"], cand["end"]
    A, B = max(0.0, a - 40), min(job.duration, b + 40)
    wav = os.path.join(job.dir, "scene.wav")
    async with HEAVY:
        await video.extract_wav(job.movie, A, B - A, wav)
    s, e = a, b
    try:
        mp3 = os.path.join(job.dir, "scene.mp3")
        await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", wav, "-c:a", "libmp3lame", "-b:a", "48k",
                         mp3], timeout=300)
        r = await gemini.refine_scene(gem, HTTP, mp3, job.name or job.title or "", A, cand.get("nima") or "",
                                      PLAIN_MIN, PLAIN_MAX)
        if r:
            rs, rend = A + r[0], A + r[1]
            if PLAIN_MIN * 0.8 <= rend - rs <= PLAIN_MAX * 1.15 and abs(rs - a) < 90:
                s, e = rs, rend
        log.info("sahna aniqlandi: %.1f–%.1f (taxmin %.1f–%.1f)", s, e, a, b)
    except Exception as ex:
        log.warning("sahna chegarasini Gemini aniqlay olmadi: %r", ex)
    s, e = clamp_len(s, e, job.duration)
    env = video.rms_envelope(wav)
    async with HEAVY:
        cs = await video.scene_cuts(job.movie, s - 3.0, 5.0)
        ce = await video.scene_cuts(job.movie, e - 2.5, 5.5)
    s2 = video.best_cut(s, cs, env, A, lo=-2.5, hi=1.5)
    e2 = video.best_cut(e, ce, env, A, lo=-2.0, hi=2.5)
    if e2 - s2 < PLAIN_MIN:
        e2 = s2 + PLAIN_MIN
    s, e = clamp_len(s2, e2, job.duration)
    for f in (wav, os.path.join(job.dir, "scene.mp3")):
        try:
            os.remove(f)
        except OSError:
            pass
    return round(s + 0.01, 3), round(e - 0.02, 3)


async def plain_job(job, new=False):
    """Oddiy video: Gemini tanlagan eng qiziq sahna effektsiz kesiladi. Ovoz: qo'shiq doim bir xil balandlikda,
    gap paytida ham pasaymaydi; kinodan faqat personajlar ovozi qoladi (video.plain_voice_mix)."""
    if not await pullik.video_start(job):
        return
    job.busy = "plain"
    job.mode = "plain"
    p = job.plain
    st = Status(job.chat_id, (await bot.send_message(
        job.chat_id, "🎞 Kinoning eng qiziq sahnasi qidirilmoqda…")).message_id)
    gemini.NOTIFY.set(st.soon)
    try:
        await mark_busy(job, "oddiy video")
        cands = p.get("cands") or []
        idx = p.get("idx", -1) + 1 if new or not cands else max(0, p.get("idx", 0))
        if idx >= len(cands):
            excl = [tuple(x) for x in p.get("used", [])]
            try:
                cands = await gem.pick_scenes(HTTP, job.name or job.title or "", job.duration, job.moments or [],
                                              job.summary, job.characters, PLAIN_MIN, PLAIN_MAX, excl)
            except Exception as e:
                log.warning("Gemini sahna tanlay olmadi: %r — lahzalardan tanlanadi", e)
                cands = []
            if not cands:
                cands = fallback_scenes(job, excl)
            if not cands:
                raise RuntimeError("kinodan mos sahna topilmadi")
            idx = 0
        await ensure_kind(job)   # videodagi va tavsifdagi «Anime kodi» yoki «Kino kodi»
        kod = await code_overlay(job, st)
        ov = video.text_overlays(job.dir, WATERMARK, size=job.out_px, **kod)
        cv, cb = os.path.join(job.dir, "plain.mp4"), os.path.join(job.dir, "plain_bg.wav")
        th = thumb_path(job, 999)
        for attempt in range(4):   # sahnada reklama yoki titr chiqsa — toza bo'lagi yoki keyingi sahna olinadi
            p["cands"], p["idx"] = cands, idx
            cand = cands[idx]
            if cand.get("exact"):  # avval aniqlangan (masalan, qayta ishga tushgandan keyin) — o'sha chegaralar
                start, end = float(cand["exact"][0]), float(cand["exact"][1])
            else:
                await st.set(f"🎞 Sahna: {esc(cand.get('nima') or '')}\n✂️ Aniq boshlanishi va oxiri aniqlanmoqda…",
                             force=True)
                start, end = await refine_bounds(job, cand)
            final = attempt == 3

            def without(bad):
                """Yomon vaqtlarsiz bo'lakni belgilaydi yoki keyingi sahnaga o'tadi. Iloji bo'lmasa — False."""
                nonlocal idx
                span = yozuv.clean_span(start, end, bad, PLAIN_MIN)
                if span:
                    cand["exact"] = list(span)
                elif idx + 1 < len(cands):
                    idx += 1
                else:   # boshqa sahna yo'q — qisqaroq bo'lsa ham toza bo'lak
                    span = yozuv.clean_span(start, end, bad, 20)
                    if not span:
                        return False
                    cand["exact"] = list(span)
                log.info("begona yozuv: sahna %.1f–%.1f, %s → %s", start, end, [round(x, 1) for x in bad][:12],
                         span or "keyingi sahna")
                return True

            if not final:   # kesishdan oldin arzon tekshiruv: faqat kalit kadrlar
                async with HEAVY:
                    bad = [t for t, lum in await video.scan_keyframes(job.movie, start, end - start) if lum < 0]
                if bad and without(bad):
                    continue
            cand["exact"] = [start, end]
            fps = video.FPS
            total_frames = int((end - start) * fps)
            total = total_frames / fps
            maxrate = video.video_maxrate(total, video_mb())
            await st.set(f"⏳ Navbat kutilmoqda… (sahna {fmt_sec(total)})", force=True)
            async with HEAVY:
                t0 = time.time()
                await st.set(f"✂️ Sahna kesilmoqda ({fmt_sec(total)})…", force=True)

                def progress(sec):
                    job.last = time.time()
                    if sec < 1:
                        return
                    spent = time.time() - t0
                    left = spent / sec * (total - sec)
                    eta = f", taxminan {max(1, round(left / 60))} daqiqa qoldi" if spent > 20 else ""
                    st.soon(f"✂️ Sahna kesilmoqda: {int(sec * 100 / total)}%{eta}")

                await video.render_shot(job.movie, start, total_frames, cv, cb, job.has_audio, ov, maxrate, job.out_px,
                                        grade=False, progress=progress, boost=job.boost, thumbs=th, thumb_fps=1)
                log.info("oddiy video: %.1f–%.1f (%.1fs), %.0fs", start, end, total, time.time() - t0)
            if final:
                break
            frames = yozuv.read_thumbs(th)
            bad = set(yozuv.bad_frames(frames))
            pick = list(range(0, len(frames), 3))
            bad |= {pick[n] for n in await yozuv.ask(gem, HTTP, [frames[i] for i in pick])}
            if not bad or not without([start + i for i in sorted(bad)]):
                break
            await st.set("🧹 Sahnada reklama yoki titr bor ekan — tozasi bilan almashtirilyapti…", force=True)
        if os.path.exists(th):
            os.remove(th)
        p.setdefault("used", []).append((start, end))
        await ensure_kind(job)   # tavsifda «Anime kodi» yoki «Kino kodi»
        p.update(concat=cv, bg=cb, total=total, scene=(start, end), nima=cand.get("nima") or "",
                 izoh=hide_title(cand.get("izoh") or "", job), tags=cand.get("heshteglar") or [], square=None)
        asyncio.create_task(remember_job(job))
        await finish_plain(job, job.layout, st)
    except asyncio.CancelledError:
        try:
            await asyncio.wait_for(st.set("⏹ Bu yig‘ish to‘xtatildi.", force=True), 10)
        except Exception:
            pass
        raise
    except Exception as e:
        log.exception("oddiy video xato")
        pullik.failed(job)
        await st.set(f"❌ Oddiy videoni yasashda xatolik: {gemini_err(e)}", force=True)
    finally:
        job.busy = None
        await clear_busy(job.chat_id)


async def finish_plain(job, layout, st=None, caption=True):
    """Oddiy video: qo'shiqni qo'shadi (kerak bo'lsa 9:16 variantini ham yasaydi) va yuboradi.
    caption=False — Instagram tavsifi qayta yuborilmaydi (masalan, faqat musiqa almashganda)."""
    job.busy = "plain"
    job.mode = "plain"
    p = job.plain
    ready = p.get("tayyor")   # foydalanuvchi o'zi yuborgan tayyor video: sahna, tavsif va 9:16 yo'q
    delivered, ready_out = False, None   # Telegram'ga ketdimi / qaysi tayyor fayl yuborilayotgan edi
    try:
        await mark_busy(job, READY_ISH if ready else "oddiy video")
        if st is None:
            st = Status(job.chat_id, (await bot.send_message(job.chat_id, "🎞 Video tayyorlanmoqda…")).message_id)
        await st.set("🎙 Ovoz ajratilyapti va o‘zgartirilyapti…" if job.no_music else
                     "🎵 Qo‘shiq qo‘shilmoqda, personajlar ovozi ajratilmoqda…", force=True)
        mus = None
        if not (p.get("square") and os.path.exists(p["square"])):
            mus = await ensure_music(job, f"{p.get('nima') or ''} {job.summary or ''}".strip() or None)
        async with HEAVY:
            t0 = time.time()
            if not (p.get("square") and os.path.exists(p["square"])):
                sq = os.path.join(job.dir, "oddiy_1x1.mp4")
                src = (job.movie, p["scene"][0]) if getattr(job, "movie", None) and p.get("scene") else None
                await video.plain_mux(p["concat"], p["bg"], p["total"], sq, music=mus, size=job.out_px, src=src,
                                      pitch=video.PLAIN_PITCH if p.get("ovoz", False) else 1.0)
                p["square"], p["music_name"] = sq, music_label(mus)
                p["music_miss"] = "" if mus else job.music_why
            out, w, h = p["square"], job.out_px, video.frame_h(job.out_px)
            if ready:
                w, h = ready
            elif layout == "vertical":
                out = os.path.join(job.dir, "oddiy_9x16.mp4")
                if not os.path.exists(out) or os.path.getmtime(out) < os.path.getmtime(p["square"]):
                    await vertical_from(job, p["square"], out, p["concat"], p["total"], True, st)
                w, h, _ = video.vertical_dims(job.out_px)
            log.info("oddiy yakuniy %s %.0fs", layout, time.time() - t0)
        job.layout = layout
        a, b = p["scene"]
        note = (f"✅ Videongiz tayyor ({fmt_sec(p['total'])})" if ready else
                f"✅ Oddiy video tayyor ({fmt_sec(p['total'])})\n🎞 Sahna: {gemini.fmt_ts(a)} – {gemini.fmt_ts(b)}")
        if job.genres:
            note += f"\n🎭 Janr: {esc(', '.join(job.genres))}"
        if p.get("music_name"):
            note += f"\n🎵 Qo‘shiq: {esc(p['music_name'])}"
        elif p.get("music_miss") and not job.no_music:
            note += f"\n🔇 Qo‘shiq qo‘shilmadi: {esc(p['music_miss'])}"
        if video.PLAIN_PITCH != 1 and p.get("ovoz", False):
            note += "\n🎙 Personajlar ovozi: o‘zgartirilgan"
        note += "\n🎶 O‘z musiqangiz: pastdagi tugmani bosing yoki musiqani shu videoga reply qiling."
        other = ("📐 9:16 (Reels)", "v916:p") if layout == "square" else ("🖼 4:5 (lenta)", "v11:p")
        rows = [] if ready else [[other, ("🎞 Boshqa sahna", "pnext")]]
        if p.get("music_name"):
            rows.append([("🎵 Boshqa qo‘shiq", "mnext:p"), ("🔇 Qo‘shiqsiz", "mnone:p")])
        elif job.no_music or p.get("music_miss"):
            rows.append([("🎵 Fonini olib, qo‘shiq qo‘yish" if ready else "🎵 Qo‘shiq qo‘shish", "mback:p")])
        rows.append([("🎶 O‘z musiqamni qo‘yish", "mown:p")])
        if video.PLAIN_PITCH != 1:
            rows.append([("🎙 Asl ovoz" if p.get("ovoz", False) else "🎙 Ovozni o‘zgartirish", "pvoice")])
        if job.custom_music and job.custom_src and not job.no_music:
            rows.append([("💾 Bu musiqani ro‘yxatga saqlash", "msave")])
        if not job.script and not ready:
            rows.append([("✍️ Hikoya-video uchun matn yozish", "regen")])
        rows.append([("🔼 4K qilish", "up4k")])
        job.last_out, job.last_total = out, p["total"]
        ready_out = out
        ids = await send_result(job, out, p["total"], w, h, note, rows, st)
        delivered = True
        pullik.video_done(job)
        remember_result(job, ids, "plain")
        await st.delete()
        if caption and not ready:
            await send_caption(job, p.get("izoh"), p.get("tags"))
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("oddiy finish xato")
        pullik.failed(job)
        net = isinstance(e, TelegramNetworkError)
        if st:
            await st.set("❌ Telegram bilan ulanish uzildi." if net else
                         f"❌ Video tayyorlashda xatolik: {short_err(e)}", force=True)
        if net and not delivered and ready_out and os.path.exists(ready_out) and plain_ready(job) and not ready:
            await offer_resend(job, "plain")
    finally:
        job.busy = None
        job.last = time.time()
        await clear_busy(job.chat_id)


# ---------------- Sozlamalar ----------------

async def get_len(chat_id):
    try:
        lib = await music.load(bot, chat_id, WORK_DIR)
        if chat_id == MAIN_OWNER and int(lib.get("uz_v") or 0) < 3 and not lib.get("_tmp"):
            lib["uzunlik"], lib["uz_v"] = DEFAULT_LEN, 3   # 2026-12-25: egasi — ko'pi bilan 2 daqiqa, qiziqtiruvchi
            music.save_soon(bot, chat_id)
        v = int(lib.get("uzunlik") or DEFAULT_LEN)
        return v if v in LEN_CHOICES else DEFAULT_LEN
    except Exception:
        return DEFAULT_LEN


def len_label(sec):
    return f"{sec // 60} daqiqa" if sec % 60 == 0 else f"{sec / 60:.1f}".replace(".", ",") + " daqiqa"


# ---------------- Musiqa ----------------

def video_mb():
    """Kino videosi qancha MB gacha bo'lishi mumkin: katta fayllar (2 GB gacha) ulangan bo'lsa — BIG_VIDEO_MB
    (yuqori bitreyt), aks holda oddiy bot chegarasi (MAX_VIDEO_MB)."""
    return video.BIG_MB if BIG is not None else None


NET_RETRY_DELAYS = (5, 20, 60)   # Telegram bilan ulanish bir zum uzilsa — shuncha soniyadan keyin qayta yuboramiz


def net_retryable(e):
    """So'rov Telegram'ga yetib bormagan tarmoq xatosi (ulanib bo'lmadi / ulanish uzildi) — qayta yuborsa bo'ladi.
    Vaqt tugashi (timeout) qayta urinilmaydi: video yetib borgan bo'lishi mumkin, ikki marta ketmasin."""
    if not isinstance(e, TelegramNetworkError):
        return False
    orig = getattr(e, "original", None)
    if orig is not None:
        return isinstance(orig, (aiohttp.ClientOSError, aiohttp.ServerDisconnectedError))
    msg = str(e)
    return any(s in msg for s in ("ClientConnectorError", "ServerDisconnectedError", "ClientOSError",
                                  "Cannot connect to host", "Connection reset by peer"))


async def tg_retry(call, what):
    """Telegram'ga yuborish: tarmoq bir zum uzilsa (2026-12-20 da tayyor video shu sabab yo'qolgan) — 5, 20 va
    60 soniyadan keyin qayta urinadi. Boshqa xatolar o'zgarishsiz chiqadi."""
    for i in range(len(NET_RETRY_DELAYS) + 1):
        try:
            return await call()
        except TelegramNetworkError as e:
            if i == len(NET_RETRY_DELAYS) or not net_retryable(e):
                raise
            log.warning("%s Telegram'ga ketmadi (%s), %d soniyadan keyin qayta urinaman", what, e,
                        NET_RETRY_DELAYS[i])
            await asyncio.sleep(NET_RETRY_DELAYS[i])


async def offer_resend(job, cb):
    """Video tayyor, lekin Telegram'ga ketmadi — «Qayta yuborish» tugmasi (video qayta yasalmaydi)."""
    try:
        await tg_retry(lambda: bot.send_message(job.chat_id, "📦 Video tayyor turibdi, faqat Telegram'ga yuborishda "
                                                             "ulanish uzildi. Tugmani bosing — qayta yuboraman.",
                                                reply_markup=kb([("🔁 Qayta yuborish", cb)])), "qayta yuborish tugmasi")
    except Exception as e:
        log.warning("qayta yuborish tugmasi ketmadi: %r", e)


async def send_result(job, out, total, w, h, note, rows, st=None):
    """Tayyor videoni yuboradi. 49 MB dan katta bo'lsa — MTProto orqali (2 GB gacha), izoh va tugmalar alohida
    xabarda. U ishlamasa — video 45 MB ga siqiladi va oddiy yo'l bilan yuboriladi (video baribir yetib boradi).
    Qaytaradi: yuborilgan xabarlar raqamlari (video va izoh) — ularga reply qilingan musiqani tanish uchun."""
    rows = pullik.rows(job.chat_id, rows)
    name = os.path.basename(out)
    if os.path.getsize(out) > 49 * 1024 * 1024:
        if BIG is not None:
            th = None
            try:
                th = await video.thumb(out, os.path.join(job.dir, "muqova.jpg"), at=min(1.0, total / 3))
            except Exception as e:
                log.warning("muqova yasalmadi: %r", e)
            try:
                vm = await BIG.send_video(job.chat_id, out, total, w, h, hint_msg_id=job.msg_id, thumb=th)
            except Exception as e:
                log.warning("katta video MTProto orqali ketmadi, siqib yuboraman: %r", e)
            else:
                try:
                    nm = await tg_retry(lambda: bot.send_message(job.chat_id, note,
                                                                 reply_markup=kb(*rows) if rows else None), "izoh")
                except Exception as e:   # video yetib bordi — izoh ketmasa ham ishni xato demaymiz
                    log.warning("video ostidagi izoh ketmadi: %r", e)
                    return [getattr(vm, "id", None)]
                return [getattr(vm, "id", None), nm.message_id]
        if st:
            await st.set("📦 Video Telegram uchun siqilmoqda…", force=True)
        small = os.path.join(job.dir, "kichik_" + name)
        async with HEAVY:
            await video.shrink(out, small, total)
        out = small
    sent = await tg_retry(lambda: bot.send_video(job.chat_id, FSInputFile(out, filename=name),
                                                 duration=int(round(total)), width=w, height=h,
                                                 supports_streaming=True, caption=note,
                                                 reply_markup=kb(*rows) if rows else None, request_timeout=900),
                          "video")
    return [sent.message_id]


def music_label(mus):
    """«Qo'shiq nomi — kayfiyati» (qo'shiqsiz bo'lsa — bo'sh)."""
    if not mus:
        return ""
    return mus["name"] + (f" — {mus['desc']}" if mus.get("desc") else "")


def start_retag(chat_id, lib):
    """Janri aniqlanmagan qo'shiqlar bo'lsa — ularni fonda tahlil qildiradi (keyingi videolar uchun)."""
    if GEMINI_API_KEY and music.untagged(lib):
        kalit.server_task(music.retag(bot, BIG, gem, HTTP, lib, chat_id, MUSIC_DIR, MUSIC_SEM))


async def job_genre(job):
    """Kino janri va qo'shiq kayfiyati: matn yozilganda Gemini aytgan; bo'lmasa — bir marta alohida so'raladi."""
    if job.genres or job.genre_tried:
        return job.genres, job.mood
    job.genre_tried = True
    text = job.summary or " ".join(m.get("voqea", "") for m in (job.moments or [])[:60])
    if not text and job.script:
        text = " ".join(s["matn"] for s in job.script if not s.get("cta"))
    genres, mood = await music.detect_genre(gem, HTTP, job.title or job.name or "", text)
    if genres:
        job.genres, job.mood = genres, mood
        asyncio.create_task(remember_job(job))
    return job.genres, job.mood


async def song_lib(job):
    """(ro'yxat, u kimniki): o'z qo'shig'i yo'q mijozga — egasining qo'shiqlari (admin panelda yoqilgan bo'lsa)."""
    lib, cid = await music.load(bot, job.chat_id, WORK_DIR), job.chat_id
    if not lib.get("songs") and not owner_only(job.uid) and pullik.on(job.uid, "qoshiq") and not lib.get("off"):
        lib, cid = await music.load(bot, pullik.OWNER, WORK_DIR), pullik.OWNER
    return lib, cid


async def ensure_music(job, text=None):
    """Videoga qo'shiq tanlaydi: kino janriga mos va oxirgi videolarda ishlatilmaganlardan (kutubxona bo'sh yoki
    o'chirilgan bo'lsa — qo'shiqsiz). Bitta kinoning hamma variantlarida o'sha qo'shiq qoladi. Xato videoni to'xtatmaydi."""
    job.music_why = ""
    if job.no_music:
        return None
    if job.custom_music and os.path.exists(job.custom_music.get("path") or ""):
        return job.custom_music   # foydalanuvchi o'zi yuborgan musiqa — kutubxonadan tanlanmaydi
    try:
        lib, cid = await song_lib(job)
        if music.recovering(cid):
            await music.wait_ready(cid, 600)
        if lib.get("_tmp"):
            job.music_why = "qo‘shiqlar ro‘yxatini hozir o‘qib bo‘lmadi (Telegram javob bermadi)"
            return None
        if lib.get("off") and cid == job.chat_id:
            job.music_why = "musiqa o‘chirilgan — /musiqa → «🔊 Musiqani yoqish»"
            return None
        if not lib.get("songs"):
            job.music_why = "ro‘yxatda qo‘shiq yo‘q — qo‘shiq (mp3) faylini yuboring"
            return None
        start_retag(cid, lib)
        song = music.find(lib, job.music_id) if job.music_id else None
        if song is None:
            genres, mood = await job_genre(job)
            text = text or " ".join(s["matn"] for s in (job.script or []) if not s.get("cta"))
            song = await music.pick(gem, HTTP, lib, job.title or job.name or "", text, genres=genres, mood=mood)
            if not song:
                job.music_why = "mos qo‘shiq topilmadi"
                return None
            job.music_id = song["id"]
            if song["id"] not in job.music_tried:
                job.music_tried.append(song["id"])
            music.record_use(lib, song)
            music.save_soon(bot, cid)
            log.info("qo'shiq: %s | kino janri: %s, kayfiyat: %s | qo'shiq janri: %s", song.get("name"),
                     ",".join(genres) or "?", mood or "?", ",".join(music.song_genres(song)) or "?")
        path = await music.fetch(bot, BIG, song, MUSIC_DIR)
        if await music.ensure_best(path, song, MUSIC_DIR):
            music.save_soon(bot, cid)
        return {"path": path, "start": music.music_start(song), "name": song.get("name", "qo‘shiq"),
                "desc": music.short_desc(song),
                "gain_db": music.TARGET_RMS - float(song.get("rms", -20)), "rms": float(song.get("rms", -20))}
    except Exception as e:
        log.warning("musiqa qo'shilmadi: %r", e)
        job.music_why = f"xatolik: {(str(e) or type(e).__name__)[:200]}"
        return None


def audio_info(m: Message):
    a = m.audio or m.document
    name = ""
    if m.audio:
        name = " — ".join(x for x in ((m.audio.performer or "").strip(), (m.audio.title or "").strip()) if x)
    fname = getattr(a, "file_name", None) or ""
    if not name:
        name = os.path.splitext(fname)[0] or "Qo‘shiq"
    ext = os.path.splitext(fname)[1].lower()
    if not ext or len(ext) > 6:
        ext = ".mp3" if "mpeg" in (a.mime_type or "") else ".m4a"
    return {"id": a.file_unique_id, "file_id": a.file_id, "name": name[:80], "size": a.file_size or 0,
            "msg_id": m.message_id, "ext": ext}


async def add_song(chat_id, a):
    lib = await music.load(bot, chat_id, WORK_DIR)
    if lib.get("_tmp"):
        return await bot.send_message(chat_id, f"⚠️ «{esc(a['name'])}» saqlanmadi: qo‘shiqlar ro‘yxatini hozir o‘qib "
                                               "bo‘lmadi (Telegram javob bermadi). 1 daqiqadan keyin qayta yuboring.")
    if music.recovering(chat_id):
        await bot.send_message(chat_id, "⏳ Qo‘shiqlar ro‘yxati tiklanmoqda, tugashi bilan bu qo‘shiqni ham qo‘shaman…")
        await music.wait_ready(chat_id)
    if music.find(lib, a["id"]):
        return await bot.send_message(chat_id, f"🎵 «{esc(a['name'])}» ro‘yxatda allaqachon bor.")
    st = Status(chat_id, (await bot.send_message(chat_id, f"🎵 «{esc(a['name'])}» qabul qilindi. Navbatda…")).message_id)
    async with MUSIC_SEM:
        try:
            await st.set(f"🎧 «{esc(a['name'])}» tinglanmoqda — kayfiyatini aniqlayapman…", force=True)
            path = await music.fetch(bot, BIG, a, MUSIC_DIR)
            info = await music.analyse(gem, HTTP, path, MUSIC_DIR, a["id"])
            if music.find(lib, a["id"]):   # shu orada ikki marta yuborilgan bo'lsa
                return await st.set(f"🎵 «{esc(a['name'])}» ro‘yxatda allaqachon bor.", force=True)
            song = {**a, **info, "used": 0}
            music.undelete(lib, a["id"])
            lib.setdefault("songs", []).append(song)
            music.save_soon(bot, chat_id)
            g = music.song_genres(song)
            extra = "; ".join(x for x in (song.get("kayfiyat"), song.get("janr"), song.get("temp")) if x)
            about = (f"🎭 Mos janrlar: {esc(', '.join(g))}" + (f"\n🎶 {esc(extra)}" if extra else "") if g else
                     "🎭 Janri hozir aniqlanmadi (Gemini band edi) — keyinroq o‘zim qayta aniqlayman")
            await st.set(f"✅ Saqlandi: <b>{esc(song['name'])}</b>\n{about}\n"
                         f"Jami: {len(lib['songs'])} ta qo‘shiq. /musiqa — ro‘yxat", force=True)
        except Exception as e:
            log.exception("qo'shiq xato")
            await st.set(f"❌ «{esc(a['name'])}» saqlanmadi: {short_err(e)}", force=True)


def expected_voice_sec(job):
    """Matnni o'qish uchun taxminiy vaqt (soniya): o'zbekcha diktor ~2.2 so'z/soniya."""
    words = sum(len((s.get("matn") or "").split()) for s in (job.script or []))
    return max(10.0, words / 2.2)


def fmt_sec(x):
    x = int(round(x))
    return f"{x // 60}:{x % 60:02d}"


PART_RE = re.compile(r"(?<![\d/])(\d{1,2})\s*/\s*(\d{1,2})(?![\d/])")


def part_of(text):
    """«1/2», «2 / 3» kabi belgidan (qism, jami) ni qaytaradi, bo'lmasa None."""
    m = PART_RE.search(text or "")
    if m and 1 <= int(m.group(1)) <= int(m.group(2)) <= 10:
        return int(m.group(1)), int(m.group(2))
    return None


def can_restart(job):
    """Video yig'ila boshlaganiga hali ko'p bo'lmadimi (kech kelgan qism bilan qaytadan yig'sa bo'ladimi)."""
    return (job.busy == "render" and job.render_parts is not None
            and time.time() - job.render_started < RESTART_WINDOW)


async def take_voice(job, a, caption=""):
    """Diktor ovozini (yoki uning bir qismini) qabul qiladi. «1/2» kabi izoh bo'lsa — qolgan qismlarni kutadi.
    Video yig'ila boshlaganiga ko'p bo'lmagan bo'lsa va yana qism kelsa — hamma qismlar bilan qaytadan yig'adi."""
    async with job.lock:
        mid = a.get("msg_id") or 0
        if mid and mid in job.part_msg.values():
            return  # shu xabar allaqachon olingan (Telegram qayta yuborgan)
        restarted = False
        if job.busy:
            if not can_restart(job):
                await bot.send_message(job.chat_id, "⏳ Video yig‘ilyapti. Tugagach, yangi ovozni yuborishingiz mumkin.")
                return
            if job.task and not job.task.done():
                job.task.cancel()
                await asyncio.gather(job.task, return_exceptions=True)
            job.busy = None
            job.voice_parts = list(job.render_parts)
            job.render_parts = None
            restarted = True
        path = os.path.join(job.dir, f"voice_{int(time.time() * 1000)}{a.get('ext') or '.ogg'}")
        if (a.get("size") or 0) <= BOT_API_LIMIT:
            await bot.download(a["file_id"], destination=path, timeout=300)
        elif BIG is not None:
            await BIG.download(a["msg_id"], path)
        else:
            raise RuntimeError("Ovoz fayli juda katta")
        dur = await video.audio_duration(path)
        part = part_of(caption)
        if part:
            job.expect_parts = max(job.expect_parts, part[1])
        job.part_msg[path] = mid
        job.voice_parts.append((path, dur))
        job.voice_parts.sort(key=lambda x: job.part_msg.get(x[0], 0))  # yuborilgan tartibda
        job.last = time.time()
        if restarted:
            await bot.send_message(job.chat_id, "➕ Ovozning yana bir qismi keldi — videoni hamma qismlar bilan "
                                                "qaytadan yig‘aman.")
        if job.voice_timer and not job.voice_timer.done():
            job.voice_timer.cancel()
        job.voice_timer = asyncio.create_task(decide_voice(job))


async def decide_voice(job, wait=8.0):
    """Ovoz matnga yetarli bo'lsa — videoni yig'adi, juda qisqa bo'lsa — davomini so'raydi."""
    try:
        await asyncio.sleep(wait)
        # «2/3» kabi izoh bo'lsa — qolgan qismlarni 2 daqiqagacha kutamiz
        waited = 0.0
        while job.expect_parts and len(job.voice_parts) < job.expect_parts and waited < PART_WAIT:
            await asyncio.sleep(3)
            waited += 3
    except asyncio.CancelledError:
        return
    async with job.lock:
        if job.busy or not job.voice_parts:
            return
        total = sum(d for _, d in job.voice_parts)
        need = expected_voice_sec(job)
        missing = job.expect_parts and len(job.voice_parts) < job.expect_parts
        if total < 0.6 * need or missing:
            n = len(job.voice_parts)
            extra = f" {job.expect_parts} ta qismdan {n} tasi keldi." if missing else ""
            await bot.send_message(
                job.chat_id,
                f"🎙 Ovoz qabul qilindi{f' ({n} ta qism)' if n > 1 else ''}: jami <b>{fmt_sec(total)}</b>.{extra} "
                f"Matnni o‘qish esa taxminan <b>{fmt_sec(need)}</b> oladi.\n\n"
                "Davomini yuboring (bir nechta ovozli xabarga bo‘lib yuborsangiz ham bo‘ladi) "
                "yoki shu ovoz bilan yig‘ishni tanlang.",
                reply_markup=kb([("✅ Shu bilan yig‘", "vgo"), ("🗑 Qaytadan yozaman", "vclear")]))
            return
        await start_render(job)


async def start_render(job):
    """Qismlarni birlashtirib, videoni yig'ishni boshlaydi (job.lock ichida chaqiriladi)."""
    parts = [p for p, _ in job.voice_parts]
    job.render_parts, job.render_started = list(job.voice_parts), time.time()
    job.voice_parts, job.expect_parts = [], 0
    if len(parts) == 1:
        job.voice = parts[0]
    else:
        job.voice = await video.concat_voice(parts, os.path.join(job.dir, f"voice_all_{int(time.time())}.ogg"))
    job.square = None
    job.voice_anchors = None
    job.voice_script = [dict(x) for x in job.script] if job.script else None
    job.busy = "render"  # darhol — ikkinchi ovoz kelsa, ikki marta yig'ilmasin
    job.task = asyncio.create_task(render(job))


async def tts_job(job):
    """ElevenLabs bilan matnni o'qitib, videoni yig'ishni boshlaydi."""
    st = Status(job.chat_id, (await bot.send_message(job.chat_id, "🤖 ElevenLabs matnni o‘qiyapti…")).message_id)
    try:
        lib = await music.load(bot, job.chat_id, WORK_DIR)
        vid = lib.get("ovoz") or eleven.VOICES[0][1]
        snap = [dict(x) for x in job.script]
        sentences = [s["matn"] for s in snap]
        path = os.path.join(job.dir, f"eleven_{int(time.time())}.mp3")
        alignment = await eleven.tts(HTTP, ELEVEN_KEY, vid, "\n\n".join(sentences), path)
        anchors = eleven.sentence_starts(sentences, alignment)
        dur = await video.audio_duration(path)
        left = await eleven.credits_left(HTTP, ELEVEN_KEY)
        log.info("elevenlabs: %s, %.0fs, gaplar %d/%d, kredit %s", eleven.voice_name(vid), dur, len(anchors),
                 len(sentences), left)
        await st.set(f"✅ Ovoz tayyor: {eleven.voice_name(vid)}, {fmt_sec(dur)}"
                     + (f". ElevenLabs krediti qoldi: {left:,}".replace(",", " ") if left is not None else ""), force=True)
        async with job.lock:
            job.voice, job.voice_parts, job.voice_anchors = path, [], anchors or None
            job.voice_script = snap
            job.render_parts, job.expect_parts = None, 0
            job.square = None
            job.busy = "render"
            job.task = asyncio.create_task(render(job))
    except eleven.ElevenError as e:
        job.busy = None
        log.warning("elevenlabs xato: %s %s %s", e.status, e.code, e)
        await st.set(f"❌ ElevenLabs: {esc(eleven.friendly(e))}", force=True)
    except Exception as e:
        job.busy = None
        log.exception("tts xato")
        await st.set(f"❌ Ovoz yaratilmadi: {short_err(e)}", force=True)


async def code_before_voice(job, st):
    """Gemini o'qishidan oldin: kod hali yozilmagan bo'lsa — so'raydi va kutadi, toki ovozning oxirida «Bu kinoni
    ko'rmoqchimisiz? Unda profildagi botga N kodini kiriting» aytilsin. «➡️ Kodsiz davom etish» bosilsa (yoki 30 daqiqa javob bo'lmasa) — kodsiz o'qiladi."""
    if SPOKEN_END and ASK_CODE and not job.code and not job.code_skipped:
        job.code_wait = True
        try:
            if job.asking != "name":   # nom so'ralayotgan bo'lsa — kod savoli undan keyin o'zi keladi
                await ask_code(job)
            await st.set("🔢 Avval kino kodini yozing — ovozning oxirida aytiladi. Kodsiz kerak bo‘lsa, "
                         "«➡️ Kodsiz davom etish» ni bosing.", force=True)
            await wait_for(lambda: job.code or job.code_skipped, CODE_WAIT_SEC)
        finally:
            job.code_wait = False
        await st.set("🗣 Gemini matnni o‘qiyapti…", force=True)
    update_spoken_end(job, keep_custom=True)


async def gemini_tts_job(job):
    """Gemini (TTS) bilan hikoya matnini o'qitib, videoni yig'ishni boshlaydi. Sozlamalar — /ovozla dagi ovoz,
    ohang («Oddiy» bo'lsa — «Hikoyachi») va tezlik."""
    st = Status(job.chat_id, (await bot.send_message(job.chat_id, "🗣 Gemini matnni o‘qiyapti…")).message_id)
    try:
        await code_before_voice(job, st)
        snap = [dict(x) for x in job.script]
        sentences = [s["matn"] for s in snap]
        path = os.path.join(job.dir, f"gemini_{int(time.time())}.mp3")
        info = await ovozbot.narrate(job.chat_id, "\n\n".join(sentences), path, notify=st.soon, story=True,
                                     max_sec=LEN_CHOICES[-1] - TAIL - 0.5)
        log.info("gemini ovoz: %s, %.0fs, %s", info["label"], info["dur"], info["model"])
        await st.set(f"✅ Ovoz tayyor: {esc(info['label'])}, {fmt_sec(info['dur'])}", force=True)
        async with job.lock:
            job.voice, job.voice_parts, job.voice_anchors = path, [], None
            job.voice_script = snap
            job.render_parts, job.expect_parts = None, 0
            job.square = None
            job.busy = "render"
            job.task = asyncio.create_task(render(job))
    except ovoz.TTSError as e:
        job.busy = None
        pullik.failed(job)
        if e.per_day and not owner_only(job.uid) and not kalit.own():
            await pullik.alert("tts", "⚠️ Gemini ovozining kunlik limiti tugadi, mijozlarga diktor ovozi berilmayapti.")
        log.warning("gemini ovoz xato: %s %s", e.status, e)
        await st.set(f"❌ Gemini ovoz: {esc(ovoz.friendly(e))}\n\n🎙 O‘zingiz o‘qib ovozli xabar yuborsangiz ham "
                     "bo‘ladi.", force=True)
    except Exception as e:
        job.busy = None
        log.exception("gemini ovoz xato")
        pullik.failed(job)
        await st.set(f"❌ Ovoz yaratilmadi: {short_err(e)}", force=True)


# ---------------- O'z musiqangizni videoga qo'yish ----------------

TIME_RE = re.compile(r"(?<![\d:])(\d{1,2}):([0-5]\d)(?![\d:])")


def result_mode(job):
    """Oxirgi tayyor video turi ("plain" yoki "story"), agar uni qaytadan yig'ish mumkin bo'lsa; aks holda None."""
    if job.mode == "plain" and plain_ready(job):
        return "plain"
    if job.mode == "story" and story_ready(job):
        return "story"
    return None


def job_of(c):
    """Tugma qaysi tayyor video ostida bosilgan bo'lsa, o'sha ish: tayyor video (READY) yoki kino (JOBS)."""
    r = READY.get(c.from_user.id)
    return r if r and c.message and c.message.message_id in r.result_msgs else JOBS.get(c.from_user.id)


def latest_job(uid):
    """Oxirgi video qaysi ishdan chiqqan bo'lsa — o'sha (musiqa yuborilsa, shunga taklif qilinadi)."""
    r, job = READY.get(uid), JOBS.get(uid)
    return r if r and r.done_at > (job.done_at if job else 0) and recent_result(r) else job


def recent_result(job):
    """Yaqinda (OWN_OFFER_SEC ichida) tayyor bo'lgan va hali qayta yig'sa bo'ladigan video bormi."""
    return bool(job and job.done_at and time.time() - job.done_at < OWN_OFFER_SEC and result_mode(job))


def own_start(caption, dur, best, start, total):
    """Musiqa qayerdan boshlansin. Izohda «1:20» bo'lsa — o'sha joydan, «boshidan» bo'lsa — boshidan (jim kirishsiz),
    aks holda eng qiziq joyidan (odatda naqarot) 1 soniya oldin; qo'shiq videoga yetmasa — ertaroq (takrorlanmasin).
    Qaytaradi: (soniya, izoh)."""
    cap = (caption or "").lower()
    m = TIME_RE.search(cap)
    if m:
        s = int(m.group(1)) * 60 + int(m.group(2))
        if s < dur - 3:
            return float(s), f"{int(m.group(1))}:{m.group(2)} dan"
    if "boshidan" in cap:
        return float(start or 0.0), "boshidan"
    s = max(0.0, float(best) - 1.0) if best is not None else float(start or 0.0)
    if dur - s < total <= dur:
        s = max(0.0, dur - total - 0.5)
    return s, "eng qiziq joyidan"


async def start_own_music(job, a, plain, chat_id):
    """Foydalanuvchi yuborgan musiqani (audio, ovozli xabar yoki videoning ovozi) oxirgi videoga qo'yishni boshlaydi."""
    if not (plain_ready(job) if plain else story_ready(job)):
        return await bot.send_message(chat_id, "Bu video eskirgan — musiqani qo‘yib bo‘lmaydi. Kinoni qaytadan yuboring 🎬")
    if job.busy or (job.task and not job.task.done()):
        return await bot.send_message(chat_id, "⏳ Hozir boshqa ish ketyapti. Tugagach, musiqani qayta yuboring.")
    job.busy = "music"
    job.last = time.time()
    job.task = asyncio.create_task(own_music_job(job, a, plain))


async def own_music_job(job, a, plain):
    """Musiqani yuklab oladi, balandligi va «eng qiziq joyi»ni topadi, videoni o'sha musiqa bilan qayta yig'adi.
    Video qayta kodlanmaydi — faqat ovoz aralashtiriladi, shuning uchun tez (bepul serverda ~0.5–1 daqiqa)."""
    st = Status(job.chat_id, (await bot.send_message(
        job.chat_id, f"🎵 «{esc(a['name'])}» qabul qilindi — videoga qo‘yilmoqda…")).message_id)
    tmp = []
    wav = None
    try:
        stamp = int(time.time() * 1000)
        src = os.path.join(job.dir, f"own_src_{stamp}{a.get('ext') or '.mp3'}")
        tmp.append(src)
        if (a.get("size") or 0) <= BOT_API_LIMIT:
            await bot.download(a["file_id"], destination=src, timeout=300)
        elif BIG is not None and a.get("msg_id"):
            await BIG.download(a["msg_id"], src)
        else:
            raise RuntimeError("fayl 20 MB dan katta, katta fayllar ulanmagan")
        info = await video.probe(src)
        if not info["audio"]:
            raise RuntimeError("bu faylda ovoz yo‘q")
        wav = os.path.join(job.dir, f"own_{stamp}.wav")
        mono = os.path.join(job.dir, f"own_{stamp}_mono.wav")
        tmp.append(mono)
        await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-map", "0:a:0", "-vn", "-sn", "-dn",
                         "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", wav], timeout=900)
        await video.voice_to_wav(wav, mono)
        dur, rms, start, best = music._wav_stats(mono)
        if dur < 3:
            raise RuntimeError("musiqa juda qisqa (3 soniyadan kam)")
        total = float(job.plain["total"] if plain else job.timing["total"])
        s, how = own_start(a.get("user_caption"), dur, best, start, total)
        old = (job.custom_music or {}).get("path")
        job.custom_music = {"path": wav, "start": s, "name": a.get("name") or "Musiqa", "desc": f"siz yuborgan, {how}",
                            "gain_db": music.TARGET_RMS - rms, "rms": rms}
        job.custom_src = dict(a) if a.get("kind") == "audio" else None
        job.no_music = False
        if old and old != wav:
            tmp.append(old)
        log.info("o'z musiqasi: %s, %.0fs, rms %.1f, %.1f s dan (%s)", a.get("name"), dur, rms, s, how)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("o'z musiqasini qo'yish xato")
        job.busy = None
        if wav and (job.custom_music or {}).get("path") != wav:
            tmp.append(wav)
        await st.set(f"❌ Musiqani qo‘yib bo‘lmadi: {short_err(e)}", force=True)
        return
    finally:
        for f in tmp:
            try:
                os.remove(f)
            except OSError:
                pass
    if plain:
        job.plain["square"] = None
        await finish_plain(job, job.layout, st, caption=False)
    else:
        job.square = None
        await finish(job, job.layout, st, caption=False)


async def own_music_route(job, a, m):
    """«🎶 O'z musiqam» bosilgan bo'lsa yoki audio tayyor videoga reply qilingan bo'lsa — darhol videoga qo'yadi."""
    w = MUSIC_WAIT.get(job.uid)
    if w and time.time() - w["t"] < OWN_WAIT_SEC:
        MUSIC_WAIT.pop(job.uid, None)
        await start_own_music(job, a, w["plain"], m.chat.id)
        return True
    r = m.reply_to_message
    mode = job.result_msgs.get(r.message_id) if r else None
    if mode:
        await start_own_music(job, a, mode == "plain", m.chat.id)
        return True
    return False


async def ask_audio(job, a, m, voice_ok):
    """Audio nima uchun yuborilganini so'raydi: videoga qo'yishmi, diktor ovozimi yoki ro'yxatga saqlashmi."""
    pend = PENDING_AUDIO.setdefault(m.from_user.id, {})
    pend[m.message_id] = a
    while len(pend) > 10:
        pend.pop(next(iter(pend)))
    rows = []
    if recent_result(job) and not job.busy:
        rows.append([("🎬 Shu videoga qo‘yish", f"as_video:{m.message_id}")])
    rows.append(([("🎙 Diktor ovozi", f"as_voice:{m.message_id}")] if voice_ok else [])
                + [("💾 Ro‘yxatga saqlash", f"as_music:{m.message_id}")])
    await m.answer(f"«{esc(a['name'])}» — nima qilay?", reply_markup=kb(*rows))


# ---------------- Xabarlar ----------------

# Boshqalarga pullik ochish (jeton, chek, admin panel): handlerlari hammasidan oldin
pullik.setup(bot=bot, dp=dp, owners=OWNER_IDS, main_owner=MAIN_OWNER, music=music, work_dir=WORK_DIR, jobs=JOBS,
             http=lambda: HTTP, public_url=PUBLIC_URL, ovoz=ovoz, ovozbot=ovozbot, token=BOT_TOKEN)

# O'zbekcha dublaj (/dublaj): handlerlari pullik'dan keyin birinchi, faqat /dublaj bosilgan yoki videoga «dublaj» yozilgan bo'lsa ishlaydi
dublaj.setup(bot=bot, dp=dp, allowed=owner_only, gemini_err=gemini_err, work_dir=WORK_DIR, max_bytes=MAX_BYTES, gem=gem,
             http=lambda: HTTP, key=GEMINI_API_KEY, heavy=HEAVY, active=UP_ACTIVE, Status=Status,
             download=lambda *a: download_any(*a),   # quyiroqda aniqlangan
             mark_busy=mark_busy, clear_busy=clear_busy, send_result=send_result)

# Matnni ovozga aylantirish (/ovozla, Gemini TTS): handlerlari hammasidan OLDIN, faqat ovoz rejimi yoqiq bo'lsa ishlaydi
ovozbot.setup(bot=bot, dp=dp, allowed=owner_only, short_err=short_err, work_dir=WORK_DIR, music=music,
              http=lambda: HTTP, key=GEMINI_API_KEY)

# Manga-video (/manga): handlerlari kino oqimidan OLDIN ro'yxatdan o'tadi, lekin faqat /manga seansi ochiq bo'lsagina ishlaydi
mangabot.setup(bot=bot, dp=dp, allowed=owner_only, short_err=short_err, work_dir=WORK_DIR, music_dir=MUSIC_DIR,
               music=music, gem=gem, http=lambda: HTTP, heavy=HEAVY, big=BIG,
               eleven=eleven, gemini=gemini, eleven_key=ELEVEN_KEY, retag=start_retag,
               ovoz=ovozbot if GEMINI_API_KEY else None, ovoz_err=ovoz.TTSError, ovoz_friendly=ovoz.friendly)

WELCOME = (
    "Salom! 🎬 Men kinodan 2 daqiqagacha qiziqtiruvchi ovozli video yasayman.\n\n"
    "1) Kinoni shu yerga <b>fayl qilib</b> yuboring yoki kanalingizdan forward qiling (2 GB gacha).\n"
    + ("2) Kino nomini va kodini yozasiz.\n" if ASK_CODE else "2) Kino nomini yozasiz.\n") +
    "3) Men hikoya matnini yozib beraman — uni o‘qib, <b>ovozli xabar</b> yuborasiz.\n"
    "4) Sahnalarni qirqib, ovozingiz bilan tayyor videoni yuboraman.\n\n"
    "🎞 Ovozsiz video kerak bo‘lsa — «Oddiy video»: kinoning eng qiziq sahnasini (45–120 soniya) effektsiz kesib, "
    "mos qo‘shiq bilan yasayman. Kino yuborgach «⚡ Oddiy video yasash» ni bossangiz — matn yozilishini kutmayman, "
    "video tezroq tayyor bo‘ladi.\n"
    "🎶 Video tayyor bo‘lgach, «O‘z musiqamni qo‘yish» ni bosib (yoki videoga reply qilib) musiqa yuborsangiz — "
    "videoni o‘sha musiqa bilan qayta yig‘aman.\n"
    "🎵 Qo‘shiq (mp3) yuborsangiz, saqlab qo‘yaman va har videoga kino janriga mosini o‘zim tanlayman — "
    "bitta qo‘shiq ketma-ket videolarda takrorlanmaydi.\n"
    "🤖 Ovozni o‘zingiz yozmasangiz, matn tagidagi «🗣 Gemini ovozida o‘qit» tugmasini bosing.\n"
    + (f"🔢 Ovozli videoning oxirida tomoshabinni qiziqtiradigan gap aytiladi: «{end_text_for('kino', '125')}» "
       "(oddiy videoda yo‘q).\n"
       if SPOKEN_END and ASK_CODE else "") +
    "🗣 Matnni ovozga aylantirish: /ovozla — matn yuborasiz, Gemini o‘zbekcha o‘qib, mp3 qaytaradi (ovoz, ohang va "
    "tezlikni tanlaysiz).\n"
    "🎙 Tayyor videoning ovozini o‘zgartirish: videoni (5 daqiqagacha) yuborib, tugmani bosing yoki /tayyor.\n"
    "🎙 O‘zbekcha dublaj: /dublaj — video yuborasiz, gaplarni o‘zbekchaga o‘girib, har personajga mos ovoz beraman; "
    "asl gaplar o‘chadi, musiqa qoladi.\n"
    "📖 Manga-video: /manga — manga sahifalarini yuborasiz, men panellarni qirqaman, Gemini har panelga "
    "o‘zbekcha matn yozadi va subtitrli vertikal video yasayman.\n\n"
    "Buyruqlar: /dublaj — videoni o‘zbekcha dublaj qilish, /ovozla — matnni ovozga aylantirish, /4k (yoki /sifat) — videoni 4K qilish, /manga — manga-video, "
    "/uzunlik — video uzunligi, /musiqa — qo‘shiqlar ro‘yxati, "
    "/janr — qo‘shiq janrini to‘g‘rilash, "
    + ("/kod 125 — kodni o‘zgartirish, " if ASK_CODE else "") +
    "/bekor — joriy ishni to‘xtatish."
)


@dp.message(CommandStart())
async def cmd_start(m: Message):
    if not allowed(m.from_user.id):
        return await m.answer(f"Bu bot shaxsiy 🙂\nSizning ID: <code>{m.from_user.id}</code>")
    warn = []
    if not GEMINI_STATUS.startswith("ishlaydi"):
        warn.append(f"⚠️ Gemini: {esc(GEMINI_STATUS)}")
    if not BIG:
        warn.append("⚠️ API_ID/API_HASH kiritilmagan — 20 MB dan katta fayllar olinmaydi")
    if GEMINI_API_KEY and ovoz.AVAILABLE is not None and not any(x in ovoz.AVAILABLE for x in ovoz.MODELS):
        warn.append("⚠️ Gemini ovoz (TTS) modellari bu kalit uchun ro‘yxatda ko‘rinmadi — /ovozla ishlamasligi mumkin")
    if ELEVEN_KEY and not ELEVEN_STATUS.startswith("ishlaydi"):
        warn.append(f"⚠️ ElevenLabs: {esc(ELEVEN_STATUS)}")
    await m.answer(WELCOME + f"\n\nSizning ID: <code>{m.from_user.id}</code>" + ("\n\n" + "\n".join(warn) if warn else ""))


@dp.message(Command("vaqt"))
async def on_vaqt(m: Message):
    """Egasi uchun: qaysi bosqich qancha vaqt oldi, Gemini nechta so'rovga qancha javob berdi."""
    if owner_only(m.from_user.id):
        await m.answer(esc(vaqt.report(m.chat.id)))


@dp.message(Command("bekor"))
async def cmd_cancel(m: Message):
    if UP_WAIT.pop(m.from_user.id, None):
        return await m.answer("❌ 4K kutish bekor qilindi.")
    if MUSIC_WAIT.pop(m.from_user.id, None):
        return await m.answer("❌ Musiqa kutish bekor qilindi. Video o‘zgarmadi.")
    if READY_WAIT.pop(m.from_user.id, None):
        return await m.answer("❌ Video kutish bekor qilindi.")
    ready = READY.get(m.from_user.id)
    if ready and (ready.busy or (ready.task and not ready.task.done())):
        READY.pop(m.from_user.id, None)
        await drop_job(ready)
        return await m.answer("❌ Video ovozini o‘zgartirish to‘xtatildi.")
    job = JOBS.pop(m.from_user.id, None)
    if job:
        await drop_job(job)
        return await m.answer("❌ Bekor qilindi. Yangi kino yuborishingiz mumkin.")
    await m.answer("Hozir hech qanday ish yo‘q.")


@dp.message(Command("kod"))
async def cmd_code(m: Message, command: CommandObject):
    if not ASK_CODE:
        return await m.answer("Kino kodi o‘chirilgan.")
    job = JOBS.get(m.from_user.id)
    if not job:
        return await m.answer("Avval kinoni yuboring 🎬")
    code = clean_code(command.args or "")
    if not code:
        return await m.answer("Masalan: <code>/kod 125</code>")
    job.code, job.asking = code, (None if job.asking == "code" else job.asking)
    extra = end_note(job, update_spoken_end(job))   # ovozli videoning oxirgi gapi (kod va bot manzili)
    asyncio.create_task(remember_job(job))
    if not CODE_ENABLED:   # kod videoga yozilishi mumkin (CODE_ON_VIDEO), ovozda — SPOKEN_END
        note = ("🎞 Tayyor videodagi yozuv o‘zgarmaydi — shu kinoning keyingi videolariga yangi kod yoziladi."
                if CODE_ON_VIDEO and job.done_at and not job.code_wait else "")
        note = (note + extra).strip()
        waiting = job.caption_wait or job.last_caption
        if waiting:
            await send_caption(job, *waiting)
            return await m.answer(note) if note else None
        line = CODE_LABEL[job.kind].format(kod=code)
        if CODE_ON_VIDEO:
            tail = "videoga yozaman, yig‘ish davom etyapti." if job.code_wait else "videoga yozaman va tavsifga qo‘yaman."
        else:
            tail = "video tayyor bo‘lganda tavsifga qo‘yaman."
        return await m.answer(f"✅ {esc(line)} — {tail}" + (f"\n{note}" if note else ""))
    if job.script and spoken_end_text(job):
        return await m.answer(f"✅ Kod: {esc(code)}\nOxirgi gap: <i>{esc(job.script[-1]['matn'])}</i>\n"
                              "Ovozni shu gap bilan o‘qib yuboring.")
    await m.answer(f"✅ Kod: {esc(code)}. Videoning pastida «{esc(code_label(job))}» deb yoziladi.")


@dp.message(Command("4k", "sifat"))
async def cmd_4k(m: Message):
    if not owner_only(m.from_user.id):
        return
    UP_WAIT[m.from_user.id] = time.time()
    await m.answer("🔼 <b>4K qilish</b>\nEndi videoni yuboring (fayl yoki video qilib, "
                   f"{UP_MAX_SEC // 60} daqiqagacha) — uni 4K o‘lchamga kattalashtirib, tiniqlashtirib qaytaraman.\n\n"
                   "💡 Keyinchalik shunchaki videoga «4k» deb izoh yozib yuborsangiz ham bo‘ladi.\n"
                   "Bekor qilish: /bekor")


async def download_any(src, d, st):
    """Foydalanuvchi yuborgan videoni (2 GB gacha) papkaga yuklab oladi."""
    ext = os.path.splitext(src.name)[1].lower()
    path = os.path.join(d, "asl" + (ext if VIDEO_EXT.search(ext or "") else ".mp4"))
    free = shutil.disk_usage(d).free
    if free < src.size * 4 + 300 * 1024 * 1024:
        raise RuntimeError(f"Serverda joy yetmayapti (bo‘sh: {human_mb(free)})")
    if BIG is not None and src.size > 0:
        def progress(done, total):
            st.soon(f"⬇️ Yuklab olinmoqda: {done * 100 // max(1, total)}% ({human_mb(done)} / {human_mb(total)})")
        await BIG.download(src.msg_id, path, progress)
    elif src.size <= BOT_API_LIMIT:
        await bot.download(src.file_id, destination=path, timeout=600)
    else:
        raise RuntimeError("Fayl 20 MB dan katta. Serverga API_ID va API_HASH kiritilmagan.")
    return path


async def upscale_job(uid, chat_id, src=None, path=None, job=None):
    """Videoni 4K ga kattalashtiradi. src — foydalanuvchi yuborgan fayl, path — bot o'zi yasagan tayyor video."""
    key = f"{uid}:{time.time()}"
    UP_ACTIVE.add(key)
    st = Status(chat_id, (await bot.send_message(chat_id, "🔼 4K: tayyorlanmoqda…")).message_id)
    d = os.path.join(WORK_DIR, f"4k_{uid}_{int(time.time())}")
    os.makedirs(d, exist_ok=True)
    try:
        await mark_busy(SimpleNamespace(chat_id=chat_id), "4K qilish")
        if path is None:
            await st.set("⬇️ Video yuklab olinmoqda…", force=True)
            path = await download_any(src, d, st)
        info = await video.video_info(path)
        w, h, dur = info["width"], info["height"], info["duration"]
        if not w or not h:
            return await st.set("❌ Bu faylda video topilmadi.", force=True)
        if dur > UP_MAX_SEC + 1:
            return await st.set(f"❌ Video juda uzun ({fmt_sec(dur)}). 4K uchun ko‘pi bilan {fmt_sec(UP_MAX_SEC)} — "
                                "bepul serverda uzunroq video soatlab ishlanadi.", force=True)
        W, H, f = video.dims_4k(w, h)
        if f <= 1.05:
            return await st.set(f"✅ Bu video allaqachon 4K ({w}×{h}) — kattalashtirishga hojat yo‘q.", force=True)
        if HEAVY.locked():
            await st.set("⏳ Boshqa video yig‘ilyapti — navbat kelishi bilan 4K ni boshlayman…", force=True)
        out = os.path.join(d, "video_4k.mp4")
        mem_note = ""
        async with HEAVY:
            # 3840×2160 (gorizontal/vertikal) ffmpeg 7 da ~330 MB xotira so'raydi; bot o'zi ~200 MB. 512 MB li bepul
            # serverda yetmaydi va server o'chib qoladi — shunda 2560×1440 (2K) qilinadi. Kvadrat 2160×2160 — ~190 MB.
            if W * H > 2160 * 2160 and not UP_FORCE_4K:
                room = video.mem_room()
                need = UP_BIG_NEED_MB * W * H / (3840 * 2160)   # 4:5 (2160×2700) kamroq xotira so'raydi
                if room is None or room < need * 1048576:
                    W2, H2, f2 = video.dims_4k(w, h, 2560, 1440)
                    log.info("4K: xotira yetmaydi (bo'sh: %s MB) — %dx%d", room // 1048576 if room else "?", W2, H2)
                    if f2 <= 1.05:
                        return await st.set(f"ℹ️ Bu video {w}×{h}. Bepul serverda xotira (512 MB) 3840×2160 uchun "
                                            "yetmaydi, video esa allaqachon 2K dan katta — kattalashtirib bo‘lmadi.",
                                            force=True)
                    W, H = W2, H2
                    mem_note = ("\nℹ️ Serverda hozir bo‘sh xotira 4K uchun yetmadi, shuning uchun 2K "
                                "qildim.")
            t0 = time.time()

            def prog(sec):
                if job:
                    job.last = time.time()
                pct = sec / max(1.0, dur)
                el = time.time() - t0
                eta = ""
                if pct > 0.03:
                    left = el / pct - el
                    eta = f", qoldi ~{int(left // 60) + 1} daqiqa"
                st.soon(f"🔼 Kattalashtirilmoqda ({w}×{h} → {W}×{H}): {int(pct * 100)}%{eta}")

            await st.set(f"🔼 Kattalashtirilmoqda ({w}×{h} → {W}×{H})… Bepul serverda bu biroz vaqt oladi.", force=True)
            await video.upscale_4k(path, out, W, H, dur, info["fps"], prog)
            log.info("4K %dx%d→%dx%d %.0fs ichida", w, h, W, H, time.time() - t0)
        label = "4K" if W * H >= 2160 * 2160 else "2K"
        note = f"✅ {label} tayyor: {W}×{H} ({human_mb(os.path.getsize(out))})" + mem_note
        if min(w, h) < 720:
            note += f"\n⚠️ Asl video past sifatli edi — o‘lcham {label}, lekin mayda detallar baribir xiraroq."
        await st.set("📤 Yuborilmoqda…", force=True)
        holder = SimpleNamespace(dir=d, chat_id=chat_id, msg_id=src.msg_id if src else (job.msg_id if job else None))
        await send_result(holder, out, dur, W, H, note, [], st)
        await st.delete()
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("4K xato")
        await st.set(f"❌ 4K qilishda xatolik: {short_err(e)}", force=True)
    finally:
        UP_ACTIVE.discard(key)
        await clear_busy(chat_id)
        if job:
            job.busy = None
            job.last = time.time()
        shutil.rmtree(d, ignore_errors=True)


@dp.callback_query(F.data == "up4k")
async def on_up4k(c: CallbackQuery):
    await c.answer()
    job = job_of(c)
    if not job or not owner_only(c.from_user.id) or not (job.last_out and os.path.exists(job.last_out)):
        return await bot.send_message(c.from_user.id, "Bu video eskirgan. Uni qaytadan yuboring va /4k ni bosing 🎬")
    if job.busy or (job.task and not job.task.done()):
        return await bot.send_message(job.chat_id, "⏳ Hozir ishlayapman, biroz kuting…")
    job.busy = "4k"
    job.task = asyncio.create_task(upscale_job(job.uid, job.chat_id, path=job.last_out, job=job))


@dp.message(F.video | F.document)
async def on_file(m: Message):
    if not allowed(m.from_user.id):
        return
    media = m.video or m.document
    fname = getattr(media, "file_name", None) or ("kino.mp4" if m.video else "fayl")
    mime = (media.mime_type or "").lower()
    if m.document and not (mime.startswith("video/") or VIDEO_EXT.search(fname)):
        if mime.startswith("audio/") or mime == "application/ogg" or re.search(r"\.(mp3|m4a|wav|ogg|aac|flac|opus)$", fname, re.I):
            return await on_audio(m)
        return await m.answer("Bu video faylga o‘xshamaydi. Kinoni video yoki fayl qilib yuboring 🎬")
    size = media.file_size or 0
    if size > MAX_BYTES:
        return await m.answer(f"Fayl juda katta ({human_mb(size)}). Ko‘pi bilan {human_mb(MAX_BYTES)}.")
    if size > BOT_API_LIMIT and BIG is None:
        return await m.answer("Bu fayl 20 MB dan katta. Katta fayllar uchun serverga API_ID va API_HASH kiritilishi kerak.")
    caption4k = re.match(r"^\s*4\s*k\b", m.caption or "", re.I)
    w = MUSIC_WAIT.get(m.from_user.id)
    job = (w or {}).get("job") or JOBS.get(m.from_user.id)
    if w and job and not caption4k and time.time() - w["t"] < OWN_WAIT_SEC:
        # «🎶 O'z musiqam» bosilgan: qisqa video — musiqa manbai (ovozi olinadi); uzun fayl — yangi kino
        short = (m.video.duration or 0) <= 900 if m.video else size <= 150 * 1024 * 1024
        MUSIC_WAIT.pop(m.from_user.id, None)
        if short:
            ext = os.path.splitext(fname)[1].lower()
            a = {"file_id": media.file_id, "size": size, "msg_id": m.message_id,
                 "ext": ext if VIDEO_EXT.search(ext or "") else ".mp4", "kind": "video",
                 "name": (os.path.splitext(fname)[0] if getattr(media, "file_name", None) else "") or "Videodagi musiqa",
                 "user_caption": m.caption or ""}
            return await start_own_music(job, a, w["plain"], m.chat.id)
    want4k = owner_only(m.from_user.id) and (time.time() - UP_WAIT.get(m.from_user.id, 0) < 30 * 60 or caption4k)
    if want4k:
        UP_WAIT.pop(m.from_user.id, None)
        src = SimpleNamespace(msg_id=m.message_id, file_id=media.file_id, size=size, name=fname)
        asyncio.create_task(upscale_job(m.from_user.id, m.chat.id, src=src))
        return
    if owner_only(m.from_user.id):
        word = re.match(r"^\s*(ovoz|tayyor)\w*\s*$", m.caption or "", re.I)
        if word or time.time() - READY_WAIT.get(m.from_user.id, 0) < 30 * 60:
            READY_WAIT.pop(m.from_user.id, None)
            return await start_ready(m)
        dur = (m.video.duration or 0) if m.video else 0
        if 0 < dur <= READY_MAX_SEC or (not dur and size <= 100 * 1024 * 1024):   # qisqa — kino emasdir
            READY_ASK[(m.from_user.id, m.message_id)] = m
            while len(READY_ASK) > 50:
                READY_ASK.pop(next(iter(READY_ASK)))
            return await m.reply("Bu qisqa video ekan. Nima qilay?", reply_markup=kb(
                [("🎙 Ovozini o‘zgartirish", f"tv:{m.message_id}")], [("🔼 4K qilish", f"tv4:{m.message_id}")],
                [("🎬 Kino deb olib, video yasash", f"tvk:{m.message_id}")]))
    await start_kino(m, media, fname, size)


async def start_kino(m, media, fname, size):
    """Yuborilgan fayl — kino: yuklab olib, tahlil qilishni boshlaydi."""
    if not GEMINI_API_KEY:
        return await m.answer("⚠️ Serverga GEMINI_API_KEY kiritilmagan.")
    if not await pullik.kino_ok(m.from_user.id, JOBS.get(m.from_user.id)):
        return
    old = JOBS.pop(m.from_user.id, None)
    if old:
        await drop_job(old)
    d = os.path.join(WORK_DIR, f"{m.from_user.id}_{int(time.time())}")
    os.makedirs(d, exist_ok=True)
    job = Job(uid=m.from_user.id, chat_id=m.chat.id, dir=d, msg_id=m.message_id, file_id=media.file_id,
              size=size, file_name=fname)
    if m.caption and m.caption.strip():
        job.name, code = split_name_code(m.caption)
        if code:
            job.code = clean_code(code)
    job.own_text = take_own_pre(job.uid, bool(old))
    JOBS[job.uid] = job
    pullik.kino_take(job)
    asyncio.create_task(remember_job(job))
    if job.own_text:
        await m.answer(OWN_SAVED)
    sm = await m.answer(f"🎬 Kino qabul qilindi ({human_mb(size)}). Yuklab olyapman…")
    job.status = Status(m.chat.id, sm.message_id)
    job.task = asyncio.create_task(analyse(job))
    if pullik.on(job.uid, "oddiy") and job.want != "plain":
        await m.answer("⚡ Faqat <b>oddiy video</b> kerakmi (kinoning eng qiziq sahnasi + qo‘shiq)? Tugmani bosing — "
                       "matn yozilishini kutmasdan, kino tahlil qilinishi bilan o‘zim yasab yuboraman.",
                       reply_markup=kb([("⚡ Oddiy video yasash", "want_plain")]))
    await ask_next(job)


# ---------------- Tayyor video: faqat ovozi o'zgartiriladi (2026-12-28) ----------------

@dp.message(Command("tayyor"))
async def cmd_ready(m: Message):
    if not owner_only(m.from_user.id):
        return
    READY_WAIT[m.from_user.id] = time.time()
    await m.answer(f"🎙 <b>Tayyor video ovozini o‘zgartirish</b>\nEndi videoni yuboring ({READY_MAX_SEC // 60} daqiqagacha). "
                   "Gapirayotganlarning ovozi o‘zgaradi, tasviri va musiqasi o‘z holicha qoladi.\n\n"
                   "💡 Keyinchalik shunchaki videoni yuborsangiz ham bo‘ladi, nima qilishni o‘zim so‘rayman.\n"
                   "Bekor qilish: /bekor")


@dp.callback_query(F.data.startswith("tv"))
async def on_ready_choice(c: CallbackQuery):
    """Qisqa video ostidagi «nima qilay?» tugmalari: ovozini o'zgartirish, 4K yoki kino sifatida olish."""
    await c.answer()
    kind, _, mid = c.data.partition(":")
    m = READY_ASK.pop((c.from_user.id, int(mid)), None) if mid.isdigit() and owner_only(c.from_user.id) else None
    if c.message:   # tanlov qilindi — ikki marta bosilmasin
        try:
            await bot.delete_message(c.message.chat.id, c.message.message_id)
        except Exception:
            pass
    if not m:
        return await bot.send_message(c.from_user.id, "Bu video eskirgan. Uni qaytadan yuboring 🎬")
    media = m.video or m.document
    fname = getattr(media, "file_name", None) or "video.mp4"
    if kind == "tv":
        await start_ready(m)
    elif kind == "tv4":
        src = SimpleNamespace(msg_id=m.message_id, file_id=media.file_id, size=media.file_size or 0, name=fname)
        asyncio.create_task(upscale_job(m.from_user.id, m.chat.id, src=src))
    else:
        await start_kino(m, media, fname, media.file_size or 0)


async def start_ready(m):
    old = READY.get(m.from_user.id)
    if old and (old.busy or (old.task and not old.task.done())):
        return await m.answer("⏳ Oldingi videoning ovozi hali tayyorlanyapti. Tugagach, buni qaytadan yuboring.")
    if old:
        await drop_job(old)
    media = m.video or m.document
    fname = getattr(media, "file_name", None) or "video.mp4"
    d = os.path.join(WORK_DIR, f"tayyor_{m.from_user.id}_{int(time.time())}")
    os.makedirs(d, exist_ok=True)
    job = Job(uid=m.from_user.id, chat_id=m.chat.id, dir=d, msg_id=m.message_id, file_id=media.file_id,
              size=media.file_size or 0, file_name=fname, busy="plain", mode="plain", no_music=True)
    READY[job.uid] = job
    st = Status(m.chat.id, (await m.answer("⬇️ Video yuklab olinmoqda…")).message_id)
    job.task = asyncio.create_task(ready_job(job, st))


async def ready_job(job, st):
    """Tayyor video: yuklab olib, tasviri va ovozini ajratadi, so'ng finish_plain() ovozini o'zgartirib yuboradi."""
    try:
        await mark_busy(job, READY_ISH)
        try:
            src = SimpleNamespace(msg_id=job.msg_id, file_id=job.file_id, size=job.size, name=job.file_name)
            path = await download_any(src, job.dir, st)
            job.last = time.time()
            try:
                info, tr = await video.video_info(path), await video.probe(path)
            except video.FFError as e:
                log.warning("tayyor video ochilmadi: %r", e)
                raise RuntimeError("fayl ochilmadi, video buzilgan bo‘lishi mumkin")
            dur = float(info["duration"] or tr["duration"] or 0)
            if not info["width"] or not dur:
                raise RuntimeError("bu faylda video topilmadi")
            if not tr["audio"]:
                raise RuntimeError("bu videoda ovoz yo‘q")
            if dur > READY_MAX_SEC + 1:
                raise RuntimeError(f"video juda uzun ({fmt_sec(dur)}), ko‘pi bilan {fmt_sec(READY_MAX_SEC)} bo‘lsin")
            if HEAVY.locked():
                await st.set("⏳ Boshqa video yig‘ilyapti, navbat kelishi bilan boshlayman…", force=True)
            async with HEAVY:
                cv, cb = await video.split_ready(path, job.dir, dur)
            job.movie, job.duration = path, dur
            job.plain = {"concat": cv, "bg": cb, "total": dur, "scene": (0.0, dur), "square": None, "ovoz": True,
                         "tayyor": (info["width"], info["height"])}
        finally:
            await clear_busy(job.chat_id)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.exception("tayyor video xato")
        job.busy = None
        return await st.set(f"❌ Videoning ovozini o‘zgartirib bo‘lmadi: {short_err(e)}", force=True)
    await finish_plain(job, "square", st, caption=False)


@dp.message(F.voice)
async def on_voice(m: Message):
    if not allowed(m.from_user.id):
        return
    job = JOBS.get(m.from_user.id)
    w = MUSIC_WAIT.get(m.from_user.id)
    own = (w or {}).get("job") or job
    if own and w and time.time() - w["t"] < OWN_WAIT_SEC:   # «🎶 O'z musiqam» bosilgan — ovozli xabar ham musiqa
        MUSIC_WAIT.pop(m.from_user.id, None)
        a = {"file_id": m.voice.file_id, "size": m.voice.file_size or 0, "msg_id": m.message_id, "ext": ".ogg",
             "name": "Ovozli xabar", "kind": "voice", "user_caption": m.caption or ""}
        return await start_own_music(own, a, w["plain"], m.chat.id)
    if not job or not job.movie:
        return await m.answer("Avval kinoni yuboring 🎬")
    if not job.script:
        if job.want == "plain":
            return await m.answer("Bu kino uchun oddiy video tanlangan (diktor ovozi kerak emas). Hikoya-video kerak "
                                  "bo‘lsa, video tagidagi «✍️ Hikoya-video uchun matn yozish» ni bosing.")
        return await m.answer("⏳ Matn hali tayyor emas. Tayyor bo‘lgach, o‘shani o‘qib yuborasiz.")
    a = {"file_id": m.voice.file_id, "size": m.voice.file_size or 0, "msg_id": m.message_id, "ext": ".ogg"}
    try:
        await take_voice(job, a, m.caption or "")
    except Exception as e:
        await m.answer(f"❌ Ovozni yuklab bo‘lmadi: {short_err(e)}")


@dp.message(F.audio)
async def on_audio(m: Message):
    """Audio fayl. «🎶 O'z musiqam» bosilgan yoki tayyor videoga reply qilingan bo'lsa — videoga qo'yiladi.
    Matn kutilayotgan yoki yaqinda video tayyor bo'lgan bo'lsa — nima qilishni so'raymiz, aks holda ro'yxatga saqlanadi."""
    if not allowed(m.from_user.id):
        return
    a = audio_info(m)
    media = m.audio or m.document
    a["caption"] = " ".join(x for x in (m.caption, getattr(media, "title", None), getattr(media, "file_name", None)) if x)
    a["user_caption"], a["kind"] = m.caption or "", "audio"
    job = JOBS.get(m.from_user.id)
    own = (MUSIC_WAIT.get(m.from_user.id) or {}).get("job") or job
    ready = READY.get(m.from_user.id)
    if ready and m.reply_to_message and m.reply_to_message.message_id in ready.result_msgs:
        own = ready
    if own and await own_music_route(own, a, m):
        return
    if job and job.script and job.movie and (not job.busy or can_restart(job)):
        if part_of(a["caption"]):
            # «1/2» kabi belgisi bor — bu diktor ovozining bir qismi, so'ramasdan olamiz
            try:
                await take_voice(job, a, a["caption"])
            except Exception as e:
                await m.answer(f"❌ Ovozni yuklab bo‘lmadi: {short_err(e)}")
            return
        return await ask_audio(job, a, m, voice_ok=True)
    last = latest_job(m.from_user.id)
    if recent_result(last) and not last.busy:
        return await ask_audio(last, a, m, voice_ok=False)
    asyncio.create_task(add_song(m.chat.id, a))


@dp.message(Command("uzunlik"))
async def cmd_len(m: Message):
    if not allowed(m.from_user.id):
        return
    cur = await get_len(m.chat.id)
    await m.answer(f"⏱ Video uzunligi hozir: <b>{len_label(cur)}</b>\nKeyingi videolar uchun tanlang:",
                   reply_markup=kb([((("✅ " if s == cur else "") + len_label(s)), f"len:{s}") for s in LEN_CHOICES]))


@dp.callback_query(F.data.startswith("len:"))
async def on_len(c: CallbackQuery):
    await c.answer()
    if not allowed(c.from_user.id):
        return
    sec = int(c.data.split(":", 1)[1])
    chat_id = c.message.chat.id if c.message else c.from_user.id
    lib = await music.load(bot, chat_id, WORK_DIR)
    lib["uzunlik"] = sec
    music.save_soon(bot, chat_id, delay=0.5)
    await bot.send_message(chat_id, f"✅ Endi videolar taxminan <b>{len_label(sec)}</b> bo‘ladi. "
                                    "Hozirgi kino uchun ham kerak bo‘lsa, «🔄 Boshqa matn» ni bosing.")


@dp.message(Command("musiqa"))
async def cmd_music(m: Message):
    if not allowed(m.from_user.id):
        return
    await show_music(m.chat.id)


def song_line(i, x):
    g = music.song_genres(x)
    mood = (x.get("kayfiyat") or "").strip()
    return (f"{i + 1}. <b>{esc(x['name'])}</b> — 🎭 {esc(', '.join(g)) if g else 'janri aniqlanmagan'}"
            + (f" · {esc(mood)}" if mood else "") + f" ({x.get('used', 0)} marta)")


async def show_music(chat_id):
    lib = await music.load(bot, chat_id, WORK_DIR)
    if lib.get("_tmp"):
        return await bot.send_message(chat_id, "⚠️ Qo‘shiqlar ro‘yxatini hozir o‘qib bo‘lmadi (Telegram javob bermadi). "
                                               "1 daqiqadan keyin /musiqa ni qayta bosing.")
    if music.recovering(chat_id):
        await bot.send_message(chat_id, "⏳ Qo‘shiqlar ro‘yxati eski xabarlardan tiklanmoqda (1–5 daqiqa)…")
        await music.wait_ready(chat_id)
    songs = lib.get("songs") or []
    if not songs:
        return await bot.send_message(chat_id, "🎵 Hali qo‘shiq yo‘q.\nQo‘shiq (mp3) faylini shu yerga yuboring — "
                                               "saqlab qo‘yaman va har videoga kino janriga mosini o‘zim tanlayman.")
    start_retag(chat_id, lib)
    lines, size = [], 0
    for i, x in enumerate(songs[:60]):
        ln = song_line(i, x)
        if size + len(ln) > 3000:
            lines.append(f"… va yana {len(songs[:60]) - i} ta")
            break
        lines.append(ln)
        size += len(ln) + 1
    state = "🔇 o‘chirilgan" if lib.get("off") else "🔊 yoqilgan"
    rows = [[(f"🗑 {i + 1}", f"mdel:{x['id']}") for i, x in enumerate(songs[j:j + 5], start=j)]
            for j in range(0, min(len(songs), 60), 5)]
    rows.append([("🔊 Musiqani yoqish" if lib.get("off") else "🔇 Musiqani o‘chirish", "mtoggle")])
    bare = len(music.untagged(lib)) if GEMINI_API_KEY else 0
    text = (f"🎵 <b>Musiqalar</b> ({len(songs)} ta), musiqa {state}\n"
            "Har videoga kino janriga mos, oxirgi videolarda ishlatilmagan qo‘shiq tanlanadi.\n\n"
            + "\n".join(lines)
            + "\n\n🗑 — o‘chirish. Yangi qo‘shiq qo‘shish uchun faylni yuboring."
            + "\n🎭 Janrni o‘zingiz to‘g‘rilash: <code>/janr 3 ujas triller</code>"
            + (f"\n⏳ {bare} ta qo‘shiqning janri hozir aniqlanyapti." if bare else ""))
    await bot.send_message(chat_id, text, reply_markup=kb(*rows))


@dp.message(Command("janr"))
async def cmd_genre(m: Message, command: CommandObject):
    """Qo'shiq janrini qo'lda belgilash: /janr 3 ujas triller."""
    if not allowed(m.from_user.id):
        return
    lib = await music.load(bot, m.chat.id, WORK_DIR)
    songs = lib.get("songs") or []
    args = (command.args or "").replace(",", " ").split()
    usage = ("🎭 Qo‘shiq janrini o‘zingiz belgilash: <code>/janr 3 ujas triller</code>\n"
             "(3 — /musiqa ro‘yxatidagi raqam)\n\nJanrlar: " + ", ".join(gemini.GENRES))
    if not args or not args[0].isdigit():
        return await m.answer(usage)
    k = int(args[0]) - 1
    if not 0 <= k < len(songs):
        return await m.answer(f"Bunday raqamli qo‘shiq yo‘q (jami {len(songs)} ta). Ro‘yxat: /musiqa")
    song = songs[k]
    if len(args) == 1:
        g = music.song_genres(song)
        return await m.answer(f"🎵 <b>{esc(song['name'])}</b>\n🎭 Janri: {esc(', '.join(g)) if g else 'aniqlanmagan'}"
                              f"\n\n{usage}")
    g = music.clean_genres(args[1:], limit=4)
    if not g:
        return await m.answer("Janr tushunilmadi.\n\n" + usage)
    song["mos"] = g
    music.save_soon(bot, m.chat.id, delay=0.5)
    await m.answer(f"✅ <b>{esc(song['name'])}</b> — 🎭 {esc(', '.join(g))}\nEndi shu janrdagi kinolarga qo‘yiladi.")


OWN_SAVED = ("📝 Ssenariyingiz saqlandi. Gemini matn yozmaydi, video shu ssenariy bo‘yicha yasaladi. "
             "Sahnalar tanlangach, matnni ovoz tugmalari bilan yuboraman.\n"
             "O‘zgartirmoqchi bo‘lsangiz, yangisini yuboring.")


@dp.message(F.text & ~F.text.startswith("/"))
async def on_text(m: Message):
    if not allowed(m.from_user.id):
        return await m.answer(f"Bu bot shaxsiy 🙂\nSizning ID: <code>{m.from_user.id}</code>")
    job = JOBS.get(m.from_user.id)
    text = (m.text or "").strip()
    if looks_script(text):
        working = job and not job.script and job.task and not job.task.done()
        if job and not job.script:   # matn hali yozilmagan
            job.own_text, job.last = text, time.time()
            asyncio.create_task(remember_job(job))
            await m.answer(OWN_SAVED)
            if job.want == "plain":
                await m.answer("Hozir «oddiy video» tanlangan. Ssenariy bo‘yicha video uchun keyin "
                               "«✍️ Hikoya-video uchun matn yozish» ni bosing.")
            elif job.asking == "name":
                await m.answer("🎬 Endi kino nomini yozing.")
            elif not working:
                await m.answer("Endi yuqoridagi «🔁 Qayta urinish» ni bosing.")
            return
        OWN_PRE[m.from_user.id] = (text, time.time())
        if not job:
            mk = ovozbot.offer(m) if owner_only(m.from_user.id) else None
            return await m.answer("📝 Bu kino ssenariysi bo‘lsa, 10 daqiqa ichida kinoni yuboring: video shu matn "
                                  "bo‘yicha yasaladi 🎬", reply_markup=mk)
    if not job:
        try:
            meta = (await music.load(bot, m.chat.id, WORK_DIR)).get("job") or {}
        except Exception:
            meta = {}
        if meta.get("msg_id") and time.time() - meta.get("t", 0) < 48 * 3600:
            return await m.answer("Server qayta ishga tushgani uchun avvalgi ish to‘xtab qolgan bo‘lishi mumkin. "
                                  f"«{esc(meta.get('name') or meta.get('file_name') or 'kino')}» bilan davom ettiraymi?",
                                  reply_markup=kb([("🔁 Davom ettirish", "resume")]))
        mk = ovozbot.offer(m) if owner_only(m.from_user.id) else None
        return await m.answer("Kinoni fayl qilib yuboring 🎬 (/start — yo‘riqnoma)"
                              + ("\n\n🗣 Yoki shu matnni o‘zbekcha ovozga aylantiraymi?" if mk else ""), reply_markup=mk)
    job.last = time.time()
    if job.asking == "name":
        job.name, code = split_name_code(text)
        if code and not job.code:
            job.code = clean_code(code)
            update_spoken_end(job)
        await ask_next(job)
        asyncio.create_task(remember_job(job))
        if not job.asking:
            await m.answer("✅ Rahmat! Matn tayyor bo‘lgach yuboraman.")
        return
    if job.asking == "code" and len(text) <= 24:   # uzunroq matn kod emas (masalan, yangi hikoya matni)
        if not re.search(r"\d", text):
            return await m.answer("Kodni raqam bilan yozing, masalan <code>125</code>")
        job.code, job.asking = clean_code(text), None
        if job.code_asked:   # savolda ko'rsatilgan turga rozi
            job.kind, job.kind_manual = job.code_asked, True
        extra = end_note(job, update_spoken_end(job))   # ovozli videoning oxirgi gapi (kod va bot manzili)
        asyncio.create_task(remember_job(job))
        if job.caption_wait:
            await send_caption(job, *job.caption_wait)
            return await m.answer(extra.strip()) if extra else None
        line = CODE_LABEL[job.kind].format(kod=job.code)
        if CODE_VIDEO:
            tail = "videoga yozaman, yig‘ish davom etyapti." if job.code_wait else "videoga yozaman va tavsifga qo‘yaman."
        else:
            tail = "video tayyor bo‘lganda tavsifga qo‘yaman."
        return await m.answer(f"✅ {esc(line)} — {tail}{extra}")
    if job.script and not job.busy:
        sentences = split_sentences(text)
        if len(sentences) < 2:
            return await m.answer("Matnni kamida 2 ta gap qilib yuboring.")
        job.script = script = remap_script(job, sentences)
        await fit_visuals(job, script)
        end = update_spoken_end(job, keep_custom=True)   # yangi matnda kodli gap bo'lmasa — oxiriga qo'shiladi
        asyncio.create_task(remember_job(job))
        return await m.answer("✅ Matn yangilandi. Endi shu matnni o‘qib, ovozli xabar yuboring 🎙"
                              + (f"\n🎙 Oxiriga «{esc(end)}» gapi qo‘shildi — uni ham o‘qing." if end else ""))
    if not job.busy and not (job.task and not job.task.done()):
        return await m.answer("Yangi kino yuboring yoki video tagidagi tugmalardan foydalaning 🙂")
    await m.answer("⏳ Ishlayapman, biroz kuting…")


@dp.callback_query(F.data.startswith("mdel:") | F.data.startswith("as_music") | F.data.startswith("as_voice")
                   | F.data.startswith("as_video") | (F.data == "mtoggle"))
async def on_music_button(c: CallbackQuery):
    await c.answer()
    uid, chat_id = c.from_user.id, c.message.chat.id if c.message else c.from_user.id
    if not allowed(uid):
        return
    if c.data.startswith(("as_music", "as_voice", "as_video")):
        kind, _, mid = c.data.partition(":")
        pend = PENDING_AUDIO.get(uid) or {}
        if mid.isdigit():
            a = pend.pop(int(mid), None)
        else:  # eski tugma
            a = pend.pop(next(reversed(pend)), None) if pend else None
        if not a:
            return await bot.send_message(chat_id, "Faylni qaytadan yuboring.")
        if c.message:   # tanlov qilindi — tugmalar olib tashlanadi (ikki marta bosilmasin)
            try:
                await bot.edit_message_reply_markup(chat_id=chat_id, message_id=c.message.message_id, reply_markup=None)
            except Exception:
                pass
        if kind == "as_music":
            asyncio.create_task(add_song(chat_id, a))
            return
        job = JOBS.get(uid)
        if kind == "as_video":
            job = latest_job(uid)
            mode = result_mode(job) if job else None
            if not mode:
                return await bot.send_message(chat_id, "Bu video eskirgan — musiqani qo‘yib bo‘lmaydi. "
                                                       "Kinoni qaytadan yuboring 🎬")
            return await start_own_music(job, a, mode == "plain", chat_id)
        if not job or not job.script:
            return await bot.send_message(chat_id, "⏳ Hozir ovoz qabul qila olmayman, biroz kuting.")
        try:
            await take_voice(job, a, a.get("caption", ""))
        except Exception as e:
            await bot.send_message(chat_id, f"❌ Ovozni yuklab bo‘lmadi: {short_err(e)}")
        return
    lib = await music.load(bot, chat_id, WORK_DIR)
    if c.data == "mtoggle":
        lib["off"] = not lib.get("off")
    else:
        sid = c.data.split(":", 1)[1]
        song = music.forget_song(lib, sid)
        if song:
            await bot.send_message(chat_id, f"🗑 O‘chirildi: {esc(song['name'])}")
    music.save_soon(bot, chat_id, delay=0.5)
    await show_music(chat_id)


@dp.callback_query(F.data == "tts")
async def on_tts(c: CallbackQuery):
    await c.answer()
    job = JOBS.get(c.from_user.id)
    if not job or not allowed(c.from_user.id) or not job.script or not job.movie:
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    if not ELEVEN_KEY:   # eski xabardagi tugma bosildi (ElevenLabs o'chirilgan)
        return await bot.send_message(job.chat_id, "🤖 ElevenLabs ovozi o‘chirilgan. Matn tagidagi «🗣 Gemini ovozida o‘qit» ni bosing yoki o‘zingiz o‘qib ovozli xabar yuboring 🎙")
    async with job.lock:
        if job.busy:
            return await bot.send_message(job.chat_id, "⏳ Hozir ishlayapman, biroz kuting…")
        job.busy = "tts"
    asyncio.create_task(tts_job(job))


@dp.callback_query(F.data == "gtts")
async def on_gemini_tts(c: CallbackQuery):
    await c.answer()
    job = JOBS.get(c.from_user.id)
    if not job or not allowed(c.from_user.id) or not job.script or not job.movie:
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    if not GEMINI_API_KEY:
        return await bot.send_message(job.chat_id, "Gemini kaliti kiritilmagan.")
    async with job.lock:
        if job.busy:
            return await bot.send_message(job.chat_id, "⏳ Hozir ishlayapman, biroz kuting…")
        if not await pullik.video_start(job):   # ovoz limiti bekorga ketmasin — jeton oldindan tekshiriladi
            return
        job.busy = "tts"
    asyncio.create_task(gemini_tts_job(job))


@dp.message(Command("ovoz"))
async def cmd_voice(m: Message):
    if not allowed(m.from_user.id):
        return
    if not ELEVEN_KEY:
        return await m.answer("🤖 ElevenLabs ovozi o‘chirilgan. Matn tagidagi «🗣 Gemini ovozida o‘qit» ni bosing yoki o‘zingiz o‘qib ovozli xabar yuboring 🎙")
    lib = await music.load(bot, m.chat.id, WORK_DIR)
    cur = lib.get("ovoz") or eleven.VOICES[0][1]
    lines = [f"{'✅' if v == cur else '▫️'} <b>{n}</b> — {d}" for n, v, d in eleven.VOICES]
    await m.answer("🎙 <b>ElevenLabs diktori</b>\n\n" + "\n".join(lines),
                   reply_markup=kb(*[[((("✅ " if v == cur else "") + n), f"voice:{v}")] for n, v, _ in eleven.VOICES]))


@dp.callback_query(F.data.startswith("voice:"))
async def on_voice_pick(c: CallbackQuery):
    await c.answer()
    if not allowed(c.from_user.id):
        return
    vid = c.data.split(":", 1)[1]
    chat_id = c.message.chat.id if c.message else c.from_user.id
    lib = await music.load(bot, chat_id, WORK_DIR)
    lib["ovoz"] = vid
    music.save_soon(bot, chat_id, delay=0.5)
    await bot.send_message(chat_id, f"✅ Diktor: <b>{eleven.voice_name(vid)}</b>")


@dp.callback_query(F.data == "kind")
async def on_kind(c: CallbackQuery):
    job = JOBS.get(c.from_user.id)
    if not job or not allowed(c.from_user.id):
        await c.answer()
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    job.kind = "anime" if job.kind == "kino" else "kino"
    job.kind_manual = True
    other = {t.lower() for t in (BASE_TAGS if job.kind == "anime" else ANIME_TAGS).split()}
    job.tags = clean_tags([t for t in job.tags if t.lower() not in other], job)
    end = update_spoken_end(job)   # ovozli videoning oxirgi gapi: «Kino kodi» ↔ «Anime kodi»
    asyncio.create_task(remember_job(job))
    await c.answer(f"Endi videoda «{code_label(job)}» deb yoziladi" if code_label(job)
                   else ("Anime" if job.kind == "anime" else "Kino"), show_alert=False)
    if end and not job.voice:
        await bot.send_message(job.chat_id, end_note(job, end).strip())
    if c.message and c.message.reply_markup:
        rows = [[(b.text, b.callback_data) for b in row] for row in c.message.reply_markup.inline_keyboard]
        rows = [[kind_button(job) if d == "kind" else (t, d) for t, d in row] for row in rows]
        try:
            await bot.edit_message_reply_markup(chat_id=c.message.chat.id, message_id=c.message.message_id,
                                                reply_markup=kb(*rows))
        except Exception as e:
            log.warning("tugmani yangilab bo'lmadi: %r", e)


@dp.callback_query(F.data.in_({"codekind", "nocode"}))
async def on_code_button(c: CallbackQuery):
    await c.answer()
    job = JOBS.get(c.from_user.id)
    if not job or not allowed(c.from_user.id):
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    if c.data == "nocode":
        if job.asking == "code":
            job.asking = None
        job.code_skipped = True
        if job.code_wait:
            await bot.send_message(job.chat_id, "➡️ Kodsiz davom etyapman — videoga kod yozilmaydi.")
        if job.caption_wait:
            await send_caption(job, *job.caption_wait)
        return
    job.kind, job.kind_manual = ("kino" if job.kind == "anime" else "anime"), True
    end = update_spoken_end(job)   # ovozli videoning oxirgi gapi: «Kino kodi» ↔ «Anime kodi»
    asyncio.create_task(remember_job(job))
    if job.code:   # kod yozib bo'lingan: tavsif yuborilgan bo'lsa, yangi tur bilan qayta yuboramiz
        if job.last_caption:
            await send_caption(job, *job.last_caption)
        if end and not job.voice:
            await bot.send_message(job.chat_id, end_note(job, end).strip())
        return
    text, markup = code_question(job)
    if c.message:
        try:
            await bot.edit_message_text(text=text, chat_id=c.message.chat.id, message_id=c.message.message_id,
                                        reply_markup=markup)
        except Exception as e:
            log.warning("kod savolini yangilab bo'lmadi: %r", e)


@dp.callback_query(F.data == "resume")
async def on_resume(c: CallbackQuery):
    await c.answer()
    if not allowed(c.from_user.id):
        return
    chat_id = c.message.chat.id if c.message else c.from_user.id
    job = JOBS.get(c.from_user.id)
    if job and job.task and not job.task.done():
        return await bot.send_message(chat_id, "⏳ Ish allaqachon davom etyapti.")
    await resume_job(c.from_user.id, chat_id)


@dp.callback_query(F.data.in_({"vgo", "vclear"}))
async def on_voice_choice(c: CallbackQuery):
    await c.answer()
    job = JOBS.get(c.from_user.id)
    if not job or not allowed(c.from_user.id):
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    async with job.lock:
        if job.busy:
            return await bot.send_message(job.chat_id, "⏳ Video yig‘ilyapti…")
        if c.data == "vclear":
            for p, _ in job.voice_parts:
                try:
                    os.remove(p)
                except OSError:
                    pass
            job.voice_parts, job.expect_parts = [], 0
            if job.voice_timer and not job.voice_timer.done():
                job.voice_timer.cancel()
            return await bot.send_message(job.chat_id, "🗑 Mayli, ovoz o‘chirildi. Matnni qaytadan o‘qib yuboring 🎙")
        if not job.voice_parts:
            return await bot.send_message(job.chat_id, "Avval ovozli xabar yuboring 🎙")
        await start_render(job)


@dp.callback_query(F.data.in_({"mnext", "mnone", "mback", "mnext:p", "mnone:p", "mback:p"}))
async def on_music_choice(c: CallbackQuery):
    await c.answer()
    action, _, kind = c.data.partition(":")
    plain = kind == "p"
    job = job_of(c)
    if not job or not allowed(c.from_user.id) or not (plain_ready(job) if plain else story_ready(job)):
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    if job.busy or (job.task and not job.task.done()):
        return await bot.send_message(job.chat_id, "⏳ Hozir ishlayapman, biroz kuting…")
    job.custom_music = job.custom_src = None   # kutubxonaga (yoki musiqasizga) qaytamiz
    if action == "mnone":
        job.no_music = True
    elif action == "mback":
        job.no_music, job.music_id = False, None
    else:
        lib, cid = await song_lib(job)
        if job.music_id and job.music_id not in job.music_tried:
            job.music_tried.append(job.music_id)
        genres, mood = await job_genre(job)
        song = music.next_match(lib, genres, mood, job.music_tried)
        if not song and len(lib.get("songs") or []) > 1:   # hammasi sinab ko'rildi — yana boshidan
            job.music_tried = [job.music_id] if job.music_id else []
            song = music.next_match(lib, genres, mood, job.music_tried)
        if not song:
            return await bot.send_message(job.chat_id, "Ro‘yxatda boshqa qo‘shiq yo‘q. Yangi qo‘shiq yuboring 🎵")
        music.record_use(lib, song)
        job.music_tried.append(song["id"])
        music.save_soon(bot, cid)
        job.no_music, job.music_id = False, song["id"]
    if plain:
        job.plain["square"] = None
        job.task = asyncio.create_task(finish_plain(job, job.layout))
    else:
        job.square = None
        job.task = asyncio.create_task(finish(job, job.layout))


@dp.callback_query(F.data == "pvoice")
async def on_plain_voice(c: CallbackQuery):
    """«🎙 Asl ovoz» / «🎙 Ovozni o'zgartirish»: shu oddiy video ovozi almashtirilib qayta yuboriladi (sahna va qo'shiq
    o'sha, tasvir qayta kodlanmaydi — tez)."""
    await c.answer()
    job = job_of(c)
    if not job or not allowed(c.from_user.id) or not plain_ready(job):
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    if job.busy or (job.task and not job.task.done()):
        return await bot.send_message(job.chat_id, "⏳ Hozir ishlayapman, biroz kuting…")
    job.plain["ovoz"] = not job.plain.get("ovoz", False)
    job.plain["square"] = None
    job.task = asyncio.create_task(finish_plain(job, job.layout, caption=False))


@dp.callback_query(F.data.in_({"mown", "mown:p"}))
async def on_own_music(c: CallbackQuery):
    """«🎶 O'z musiqamni qo'yish»: keyingi yuborilgan audio (yoki qisqa video, ovozli xabar) shu videoga qo'yiladi."""
    await c.answer()
    plain = c.data.endswith(":p")
    job = job_of(c)
    if not job or not allowed(c.from_user.id) or not (plain_ready(job) if plain else story_ready(job)):
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    MUSIC_WAIT[job.uid] = {"plain": plain, "t": time.time(), "job": job}
    await bot.send_message(job.chat_id,
                           "🎶 Musiqa faylini yuboring (mp3, m4a yoki boshqa audio; qisqa videodan ham ovozini olaman) — "
                           "shu videoga qo‘yaman.\n\n"
                           "💡 Qo‘shiq odatda eng qiziq joyidan (naqarotdan) boshlanadi. Izohga «boshidan» deb yozsangiz — "
                           "boshidan, «1:20» deb yozsangiz — o‘sha joydan.\nBekor qilish: /bekor")


@dp.callback_query(F.data == "msave")
async def on_own_save(c: CallbackQuery):
    """Videoga qo'yilgan o'z musiqasini qo'shiqlar ro'yxatiga ham saqlaydi (keyingi videolarda tanlanishi uchun)."""
    await c.answer()
    job = job_of(c)
    if not job or not allowed(c.from_user.id) or not job.custom_src:
        return await bot.send_message(c.from_user.id, "Saqlash uchun musiqa topilmadi. Faylni qaytadan yuboring 🎵")
    asyncio.create_task(add_song(job.chat_id, dict(job.custom_src)))


@dp.callback_query(F.data == "want_plain")
async def on_want_plain(c: CallbackQuery):
    """«⚡ Oddiy video yasash»: matn yozilmaydi, kino tahlil qilinishi bilan oddiy video o'zi yasaladi."""
    await c.answer()
    job = JOBS.get(c.from_user.id)
    if not job or not allowed(c.from_user.id):
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    if c.message:
        try:
            await bot.edit_message_text(chat_id=c.message.chat.id, message_id=c.message.message_id,
                                        text="⚡ Oddiy video yasayman: kino tahlil qilinishi bilan o‘zi boshlanadi.")
        except Exception:
            pass
    if job.want == "plain":
        return
    job.want = "plain"
    asyncio.create_task(remember_job(job))
    # tahlil allaqachon tugagan bo'lsa (matn yuborilgan) — darhol boshlaymiz; aks holda tahlil oxirida o'zi boshlanadi
    if job.movie and job.moments and not job.busy and not (job.task and not job.task.done()):
        if plain_ready(job):
            job.task = asyncio.create_task(finish_plain(job, job.layout))
        else:
            job.task = asyncio.create_task(plain_job(job))


@dp.callback_query(F.data.in_({"regen", "regen_men", "retry", "v916", "v11", "v916:p", "v11:p", "plain", "pnext"}))
async def on_button(c: CallbackQuery):
    await c.answer()
    job = JOBS.get(c.from_user.id)
    if not job or not allowed(c.from_user.id):
        return await bot.send_message(c.from_user.id, "Bu ish eskirgan. Kinoni qaytadan yuboring 🎬")
    if job.busy or (job.task and not job.task.done()):
        return await bot.send_message(job.chat_id, "⏳ Hozir ishlayapman, biroz kuting…")
    job.last = time.time()
    if c.data == "retry":
        if not job.status:
            job.status = Status(job.chat_id, (await bot.send_message(job.chat_id, "🔁 Qayta urinilmoqda…")).message_id)
        job.task = asyncio.create_task(analyse(job))
    elif c.data in ("regen", "regen_men"):
        if not job.moments:
            return await bot.send_message(job.chat_id, "⏳ Matn hali yozilmoqda…")
        job.task = asyncio.create_task(regen(job, "men" if c.data == "regen_men" else ""))
    elif c.data in ("v916:p", "v11:p"):
        if not plain_ready(job):
            return await bot.send_message(job.chat_id, "Avval «🎵 Oddiy video» ni bosing.")
        job.task = asyncio.create_task(finish_plain(job, "vertical" if c.data == "v916:p" else "square"))
    elif c.data in ("v916", "v11"):
        if not story_ready(job):
            return await bot.send_message(job.chat_id, "Avval ovozli xabar yuboring 🎙")
        job.task = asyncio.create_task(finish(job, "vertical" if c.data == "v916" else "square"))
    elif c.data in ("plain", "pnext"):
        if not (job.movie and job.moments):
            return await bot.send_message(job.chat_id, "⏳ Kino hali tahlil qilinyapti, biroz kuting…")
        if c.data == "plain" and plain_ready(job):
            job.task = asyncio.create_task(finish_plain(job, job.layout))  # tayyori bor — qaytadan yuboramiz
        else:
            job.task = asyncio.create_task(plain_job(job, new=c.data == "pnext"))


# ---------------- Server ----------------

async def keepalive():
    """Bepul Render 15 daqiqa so'rov bo'lmasa serverni uxlatadi (yuklangan kino ham o'chadi).
    2026-12-19 dan beri Telegram xabari uxlagan serverni uyg'otmayapti: xabarlar Telegram navbatida qolib, faqat server
    boshqa yo'l bilan uyg'onganda yetib keladi. Shuning uchun KEEP_AWAKE=1 (standart) da server o'zini doim uyg'oq
    ushlab turadi: har 4 daqiqada o'z manziliga so'rov yuboradi, xato bo'lsa 1 daqiqadan keyin qayta uradi.
    Bepul tarifning oylik 750 soati shu bitta xizmatga yetadi (31 kunlik oy — 744 soat).
    KEEP_AWAKE=0 — eski holat: faqat ish ketayotganda (yoki ovoz kutilayotganda) va oxirgi ishdan keyin 3 soat."""
    fails = 0
    while True:
        await asyncio.sleep(60 if fails else 240)
        now = time.time()
        try:
            for table in (JOBS, READY):
                for uid, job in list(table.items()):
                    if now - job.last > pullik.idle_limit(uid):
                        table.pop(uid, None)
                        await drop_job(job)
        except Exception as e:
            log.warning("eski ishlarni tozalab bo'lmadi: %r", e)
        if not (PUBLIC_URL and (KEEP_AWAKE or UP_ACTIVE or any(now - j.last < 3 * 3600 for j in JOBS.values()))):
            continue
        try:
            async with HTTP.get(PUBLIC_URL + "/health", timeout=aiohttp.ClientTimeout(total=30)) as r:
                await r.read()
            fails = 0
        except Exception as e:
            fails += 1
            log.warning("keepalive (%d): %r", fails, e)


async def check_gemini():
    """Kalit ishlashini va qaysi modellar ochiqligini tekshiradi (ishga tushganda bir marta)."""
    global GEMINI_STATUS
    if not GEMINI_API_KEY:
        GEMINI_STATUS = "kalit kiritilmagan"
        return
    try:
        async with HTTP.get(f"{gemini.BASE}/v1beta/models?pageSize=1000", headers={"x-goog-api-key": GEMINI_API_KEY},
                            timeout=aiohttp.ClientTimeout(total=30)) as r:
            txt = await r.text()
            if r.status != 200:
                GEMINI_STATUS = f"xato {r.status}: {re.sub(chr(10), ' ', txt)[:160]}"
                return
            data = await r.json(content_type=None)
        names = {m.get("name", "").split("/")[-1] for m in data.get("models", [])}
        ovoz.set_available(names)
        log.info("Gemini ovoz (TTS): %s", ovoz.models_status())
        avail = [m for m in gem.models if m in names]
        if avail:
            gem.models = avail
        GEMINI_STATUS = "ishlaydi ✅ (" + ", ".join(gem.models[:4]) + ")"
    except Exception as e:
        GEMINI_STATUS = f"tekshirib bo‘lmadi: {e!r}"[:200]
    finally:
        log.info("Gemini: %s", GEMINI_STATUS)


TTS_TEST_VER = "1"   # ovoz kodi o'zgarsa oshiriladi — yangi kod bilan bir marta haqiqiy so'rov bilan tekshiriladi


async def tts_selftest():
    """Yangi kod bilan birinchi ishga tushganda Gemini ovozini bitta qisqa so'rov bilan tekshiradi (natija logda:
    «Gemini ovoz sinovi ✅/❌»). Asosiy modelning limitini tejash uchun avval Flash-Lite. Muvaffaqiyatli natija
    qadalgan ro'yxatda saqlanadi — keyingi qayta ishga tushishlarda takrorlanmaydi (bepul limit kichik)."""
    await asyncio.sleep(30)
    if not (GEMINI_API_KEY and OWNER_IDS):
        return
    oid = next(iter(OWNER_IDS))
    try:
        lib = await music.load(bot, oid, WORK_DIR)
        if lib.get("_tmp") or lib.get("tts_test") == TTS_TEST_VER:
            return
        d = os.path.join(WORK_DIR, "tts_selftest")
        os.makedirs(d, exist_ok=True)
        order = sorted(ovoz.MODELS, key=lambda m: "lite" not in m)
        for model in order:
            t0 = time.time()
            try:
                parts = await ovoz._request(HTTP, GEMINI_API_KEY, model, "Salom! Bu ovoz sinovi: 2026-yil.", "Charon",
                                            ovoz.style_prompt("hikoya"))
            except ovoz.TTSError as e:
                log.warning("Gemini ovoz sinovi: %s — %s %s", model, e.status, str(e)[:300])
                if e.status in (401, 403) or (e.retryable and not e.per_day):
                    return
                continue
            data, mime = parts[0]
            f = ovoz._write_audio(data, mime, os.path.join(d, "t"))
            dur = await video.audio_duration(f)
            shape = "eski (prebuiltVoiceConfig)" if model in ovoz.LEGACY else "yangi (voice + speech_metadata)"
            log.info("Gemini ovoz sinovi ✅ %s: %.1f s ovoz, %s, %d bayt, so'rov shakli: %s, %.0fs", model, dur,
                     mime or ("WAV" if data[:4] == b"RIFF" else "?"), len(data), shape, time.time() - t0)
            if dur > 0.3:
                lib["tts_test"] = TTS_TEST_VER
                music.save_soon(bot, oid)
            return
        log.warning("Gemini ovoz sinovi ❌: hech bir model ovoz bermadi")
    except Exception as e:
        log.warning("Gemini ovoz sinovi o'tkazilmadi: %r", e)
    finally:
        shutil.rmtree(os.path.join(WORK_DIR, "tts_selftest"), ignore_errors=True)


MATN_TEST_VER = 4


async def matn_selftest():
    """Yangi matn usulini egasining oxirgi kinosida bir marta sinaydi. Natija faqat logda, chatga hech narsa yozilmaydi."""
    await asyncio.sleep(100)
    if not (GEMINI_API_KEY and OWNER_IDS):
        return
    oid = next(iter(OWNER_IDS))
    try:
        lib = await music.load(bot, oid, WORK_DIR)
        j = lib.get("job") or {}
        if lib.get("_tmp") or lib.get("matn_test") == MATN_TEST_VER or not j.get("moments") or JOBS:
            return
        lib["matn_test"] = MATN_TEST_VER
        music.save_soon(bot, oid)
        dur = max(m["t"] for m in j["moments"]) * 1.03
        res = await gem.write_script(HTTP, j.get("name") or "", dur, j["moments"], 0, DEFAULT_LEN, j.get("summary") or "",
                                     j.get("characters") or [])
        for x in res["jumlalar"]:
            log.info("matn sinovi | %s–%s | %s", x["boshlanish"], x["tugash"], x["matn"])
    except Exception as e:
        log.warning("matn sinovi o'tmadi: %r", e)


async def on_startup():
    global HTTP, ELEVEN_STATUS
    os.makedirs(WORK_DIR, exist_ok=True)
    HTTP = aiohttp.ClientSession()
    asyncio.create_task(keepalive())
    pullik.start()
    await check_gemini()
    asyncio.create_task(tts_selftest())
    asyncio.create_task(matn_selftest())
    if ELEVEN_KEY:
        ok, info = await eleven.check(HTTP, ELEVEN_KEY)
        ELEVEN_STATUS = ("ishlaydi ✅ " if ok else "xato: ") + info
        log.info("ElevenLabs: %s", ELEVEN_STATUS)
    try:
        await pullik.set_commands([c for c in [
            BotCommand(command="start", description="Yo‘riqnoma"),
            BotCommand(command="ovozla", description="Matnni o‘zbekcha ovozga aylantirish (Gemini)"),
            BotCommand(command="dublaj", description="Videoni o‘zbekcha dublaj qilish"),
            BotCommand(command="tayyor", description="Tayyor video ovozini o‘zgartirish"),
            BotCommand(command="sifat", description="Videoni 4K qilish (/4k)"),
            BotCommand(command="manga", description="Manga sahifalaridan video yasash"),
            BotCommand(command="bekor", description="Joriy ishni to‘xtatish"),
            BotCommand(command="kod", description="Kino kodini o‘zgartirish"),
            BotCommand(command="musiqa", description="Qo‘shiqlar ro‘yxati"),
            BotCommand(command="janr", description="Qo‘shiq janrini to‘g‘rilash"),
            BotCommand(command="uzunlik", description="Video uzunligi (1–2 daqiqa)"),
            BotCommand(command="ovoz", description="ElevenLabs diktorini tanlash"),
        ] if (ASK_CODE or c.command != "kod") and (ELEVEN_KEY or c.command != "ovoz")])
    except Exception as e:
        log.warning("set_my_commands: %r", e)
    try:
        du = shutil.disk_usage(WORK_DIR)
        log.info("Ish papkasi: %s (bo'sh: %s)", WORK_DIR, human_mb(du.free))
    except Exception:
        pass
    me = await bot.get_me()
    log.info("Bot ulandi: @%s (katta fayllar: %s, Gemini: %s, ElevenLabs: %s)", me.username, "ha" if BIG else "yo‘q",
             "ha" if GEMINI_API_KEY else "yo‘q", "ha" if ELEVEN_KEY else "yo‘q")
    try:
        out, _ = await video.run(["ffmpeg", "-hide_banner", "-version"], timeout=30)
        log.info("ffmpeg: %s", (out.decode("utf-8", "ignore").splitlines() or ["?"])[0])
    except Exception as e:
        log.warning("ffmpeg versiyasi aniqlanmadi: %r", e)

    async def selftest():
        """Rang/tiniqlik filtrlari va x264 sozlamalari shu serverdagi ffmpeg bilan ishlashini kichik namunada tekshiradi
        (natija logda: «ffmpeg sozlamalari tekshirildi ✅» yoki xato)."""
        await asyncio.sleep(20)
        d = os.path.join(WORK_DIR, "selftest")
        os.makedirs(d, exist_ok=True)
        try:
            src, v, a = (os.path.join(d, x) for x in ("src.mp4", "v.mp4", "a.wav"))
            await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=640x360:r=24",
                             "-f", "lavfi", "-i", "sine=f=300:r=44100", "-t", "1", "-c:v", "libx264", "-preset",
                             "ultrafast", "-c:a", "aac", src], timeout=120)
            async with HEAVY:
                if video.TINIQ:      # donasiz tiniqlashtirish (tiniq.py): to'liq o'lchamda, tezligi bilan
                    t0 = time.time()
                    try:
                        await video.render_tiniq(src, 0.2, 18, v, a, True, [], 2000, 1080, True)
                        log.info("tiniqlashtirish ishlayapti ✅ (18 kadr %.1fs)", time.time() - t0)
                    except Exception as e:
                        log.error("tiniqlashtirish ishlamadi: %r", e)
                        if MAIN_OWNER:
                            await bot.send_message(MAIN_OWNER, "⚠️ Yangi Sharpen shu serverda ishlamadi, videolar eski usulda "
                                                               f"tayyorlanadi.\nSababi: <code>{esc(str(e)[-300:])}</code>")
                await video.render_simple(src, 0.0, 12, v, a, True, [], 2000, 360, grade=True)   # zaxira usul
                await video.upscale_4k(v, os.path.join(d, "u.mp4"), 720, 720, 0.5)
                # oddiy video ovozi: markazni ajratish (dialoguenhance), Silero VAD (alohida jarayon), amultiply
                m = os.path.join(d, "m.wav")
                await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:r=44100",
                                 "-t", "3", m], timeout=60)
                await video._toza({"voice": m, "segs": [[0.0, 3.0]]})     # faqat dublaj ovozini qoldirish (toza.py)
                await video.plain_voice_mix(v, a, 0.5, os.path.join(d, "p.mp4"),
                                            {"path": m, "start": 0.0, "rms": -20.0}, pitch=video.PLAIN_PITCH)
            log.info("ffmpeg sozlamalari tekshirildi ✅")
        except Exception as e:
            log.error("ffmpeg sozlamalarida xato: %r", e)
        finally:
            shutil.rmtree(d, ignore_errors=True)
    asyncio.create_task(selftest())
    if OWNER_IDS:
        async def preload():
            """Qo'shiqlar ro'yxatini oldindan o'qiydi (kerak bo'lsa — fonda tiklaydi), birinchi kino kelguncha tayyor.
            Ro'yxatda «og'ir ish ketyapti» belgisi qolgan bo'lsa — server ish o'rtasida o'chgan: egasiga xabar beramiz."""
            await asyncio.sleep(5)
            for oid in OWNER_IDS:
                try:
                    lib = await music.load(bot, oid, WORK_DIR)
                    ish = None if lib.get("_tmp") or oid in BUSY else lib.pop("ish", None)
                    if not ish:
                        continue
                    music.save_soon(bot, oid)
                    if time.time() - float(ish.get("t") or 0) > 6 * 3600:
                        continue
                    nima = ish.get("nima") or "ish"
                    if nima == "4K qilish":
                        await bot.send_message(oid, "⚠️ Server qayta ishga tushdi, shuning uchun 4K qilish to‘xtab qoldi. "
                                                    "Videoni qaytadan yuboring va /4k ni bosing.")
                    elif nima == READY_ISH:
                        await bot.send_message(oid, "⚠️ Server qayta ishga tushdi, shuning uchun videoning ovozini "
                                                    "o‘zgartirish to‘xtab qoldi. Videoni qaytadan yuboring.")
                    elif nima == "Dublaj":
                        await bot.send_message(oid, "⚠️ Server qayta ishga tushdi, shuning uchun dublaj to‘xtab qoldi. "
                                                    "/dublaj ni bosib, videoni qaytadan yuboring.")
                    else:
                        await bot.send_message(oid, f"⚠️ Server qayta ishga tushdi, shuning uchun «{esc(nima)}» to‘xtab "
                                                    "qoldi.\n«🔁 Davom ettirish» ni bosing — kino qayta yuklanadi va ish "
                                                    "davom etadi.", reply_markup=kb([("🔁 Davom ettirish", "resume")]))
                    log.info("qayta ishga tushish xabari yuborildi: %s", nima)
                except Exception as e:
                    log.warning("qo'shiqlar ro'yxatini oldindan o'qib bo'lmadi: %r", e)
        asyncio.create_task(preload())


async def on_shutdown():
    """Server to'xtatilayotganda (yangilanish yoki qayta ishga tushish) ishi bor foydalanuvchilarni ogohlantiradi."""
    now = time.time()
    for job in list(JOBS.values()):
        working = job.busy or (job.task and not job.task.done()) or job.script
        if working and now - job.last < 3 * 3600:
            try:
                await bot.send_message(job.chat_id, "⚠️ Server qayta ishga tushyapti, kino bilan ish to‘xtab qoldi. "
                                                    "1–2 daqiqadan keyin «🔁 Davom ettirish» ni bosing.",
                                       reply_markup=kb([("🔁 Davom ettirish", "resume")]))
            except Exception as e:
                log.warning("ogohlantirish yuborilmadi: %r", e)
    for job in list(READY.values()):
        if job.busy or (job.task and not job.task.done()):
            try:
                await bot.send_message(job.chat_id, "⚠️ Server qayta ishga tushyapti, videoning ovozini o‘zgartirish "
                                                    "to‘xtab qoldi. 2 daqiqadan keyin videoni qaytadan yuboring.")
            except Exception as e:
                log.warning("ogohlantirish yuborilmadi: %r", e)
    # ogohlantirish yuborildi — keyingi ishga tushishda «server o'chib qoldi» xabari takrorlanmasin
    for chat_id in set(BUSY) | set(OWNER_IDS):
        try:
            lib = await asyncio.wait_for(music.load(bot, chat_id, WORK_DIR), 5)
            if not lib.get("_tmp") and lib.pop("ish", None) is not None:
                await asyncio.wait_for(music.save_now(bot, chat_id), 8)
        except Exception as e:
            log.warning("ish belgisi o'chirilmadi: %r", e)
    try:
        await pullik.stop()
    except Exception as e:
        log.warning("mijozlar bazasi oxirgi marta saqlanmadi: %r", e)
    if BIG:
        await BIG.close()
    if HTTP:
        await HTTP.close()


async def health(_request):
    return web.Response(text="ok", headers={"X-Nusxa": pullik.ME})


def main():
    if not BOT_TOKEN:
        log.warning("BOT_TOKEN kiritilmagan — faqat sog'liq sahifasi ishlaydi")
        app = web.Application()
        app.router.add_get("/", health)
        app.router.add_get("/health", health)
        web.run_app(app, host="0.0.0.0", port=PORT)
        return
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    if PUBLIC_URL:
        secret = hashlib.sha256(BOT_TOKEN.encode()).hexdigest()[:32]
        path = f"/tg/{secret[:16]}"

        async def set_hook():
            # server uxlab yotganda Telegram xabarlarni yetkaza olmaganmi — logda ko'rinsin
            try:
                info = await bot.get_webhook_info()
                if info.pending_update_count or info.last_error_message:
                    err = ""
                    if info.last_error_date:
                        t = info.last_error_date
                        t = t if isinstance(t, (int, float)) else t.timestamp()
                        err = f"; Telegram'ning oxirgi xatosi {max(0, int((time.time() - t) // 60))} daqiqa oldin: " \
                              f"{info.last_error_message}"
                    log.info("Telegram navbatida %d ta xabar kutib turibdi%s", info.pending_update_count, err)
            except Exception as e:
                log.warning("webhook holati olinmadi: %r", e)
            await bot.set_webhook(PUBLIC_URL + path, secret_token=secret,
                                  allowed_updates=dp.resolve_used_update_types(), drop_pending_updates=False)
            log.info("Webhook: %s%s", PUBLIC_URL, "/tg/…")

        dp.startup.register(set_hook)
        app = web.Application(client_max_size=4 * 1024 * 1024)
        app.router.add_get("/", health)
        app.router.add_get("/health", health)
        SimpleRequestHandler(dispatcher=dp, bot=bot, secret_token=secret).register(app, path=path)
        setup_application(app, dp, bot=bot)
        web.run_app(app, host="0.0.0.0", port=PORT)
    else:
        async def polling():
            app = web.Application()
            app.router.add_get("/", health)
            app.router.add_get("/health", health)
            runner = web.AppRunner(app)
            await runner.setup()
            await web.TCPSite(runner, "0.0.0.0", PORT).start()
            await bot.delete_webhook(drop_pending_updates=False)
            await dp.start_polling(bot)

        asyncio.run(polling())


if __name__ == "__main__":
    main()
