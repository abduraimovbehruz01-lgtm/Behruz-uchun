"""Mijozning o'z Gemini kaliti: kim uchun ish bajarilayotgan bo'lsa, so'rovlar o'shaning kaliti bilan ketadi.

Gate (pullik.py) har mijoz xabarida enter() ni chaqiradi — contextvar shu xabardan boshlangan hamma fon vazifalariga
(tahlil, matn, ovoz, sahna) o'zi o'tadi. Kaliti yo'q mijoz va egasi — serverdagi GEMINI_API_KEY bilan ishlaydi.
Har kalitning «kunlik limiti tugagan modellar» ro'yxati alohida: birovning limiti boshqasiga ta'sir qilmaydi.

Bazada kalit shifrlangan holda turadi (Fernet, shifr kaliti BOT_TOKEN dan). BOT_TOKEN almashsa — kalitlar ochilmaydi,
mijoz qaytadan ulaydi."""
import asyncio
import base64
import contextvars
import hashlib
import logging
import re

import aiohttp

log = logging.getLogger("kalit")

URL = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1"
SHAPE = re.compile(r"[A-Za-z0-9_.\-]{30,200}")           # kalit bo'lishi mumkin bo'lgan matn
SURE = re.compile(r"(AIza[A-Za-z0-9_\-]{30,60}|AQ\.[A-Za-z0-9_.\-]{30,150})")   # aniq Gemini kaliti


class Holat:
    """Bitta kalit va uning modellari holati."""

    def __init__(self, key):
        self.key = key
        self.last_good, self.dead = None, {}             # matn modellari (gemini.py)
        self.tts_good, self.tts_dead = None, {}          # ovoz modellari (ovoz.py)


class Mijoz:
    """Joriy mijoz: holat None bo'lsa — o'z kaliti yo'q."""

    def __init__(self, uid, holat, ochiq=True):
        self.uid, self.holat, self.ochiq = uid, holat, ochiq   # ochiq: /kalit funksiyasi yoqilganmi


_CUR: contextvars.ContextVar = contextvars.ContextVar("mijoz", default=None)
_STATE: dict[int, Holat] = {}
_F = None


def setup(secret):
    global _F
    from cryptography.fernet import Fernet
    _F = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"kino-video/kalit/" + secret.encode()).digest()))


def seal(key):
    return _F.encrypt(key.encode()).decode()


def unseal(s):
    try:
        return _F.decrypt(s.encode()).decode() if s and _F else None
    except Exception:
        return None


def enter(uid, sealed, ochiq=True):
    """Shu xabar (va undan boshlangan vazifalar) uchun mijozni belgilaydi. Qaytaradi: leave() uchun belgi."""
    key = unseal(sealed) if ochiq else None
    st = _STATE.get(uid)
    if not key:
        st = None
        _STATE.pop(uid, None)
    elif st is None or st.key != key:
        st = _STATE[uid] = Holat(key)
    return _CUR.set(Mijoz(uid, st, ochiq))


def leave(token):
    _CUR.reset(token)


def client():
    """Joriy mijoz (egasining ishi yoki fon vazifasi bo'lsa — None)."""
    return _CUR.get()


def own():
    """Joriy mijozning o'z kaliti holati yoki None (serverdagi kalit ishlatiladi)."""
    c = _CUR.get()
    return c.holat if c else None


def server_task(coro):
    """Vazifani mijozning emas, serverning kaliti bilan bajaradi (masalan, egasining qo'shiqlarini tahlil qilish)."""
    ctx = contextvars.copy_context()
    ctx.run(_CUR.set, None)
    return asyncio.create_task(coro, context=ctx)


async def check(session, key):
    """Google'da tekshiradi: "ok" | "xato" | "aloqa"."""
    try:
        async with session.get(URL, headers={"x-goog-api-key": key}, timeout=aiohttp.ClientTimeout(total=25)) as r:
            await r.read()
            if r.status == 200:
                return "ok"
            return "xato" if r.status in (400, 401, 403) else "aloqa"
    except Exception as e:
        log.warning("kalit tekshirilmadi: %s", type(e).__name__)
        return "aloqa"


def explain(per_day=False, bad_key=False, reset="13:00"):
    """Mijozga Gemini xatosining sababi va nima qilishi (egasi uchun — None)."""
    c = _CUR.get()
    if not c:
        return None
    if c.holat:
        if bad_key:
            return "Ulagan Gemini kalitingiz endi ishlamayapti. Yangisini ulang: /kalit"
        if per_day:
            return (f"Sizning Gemini kalitingizning bugungi bepul limiti tugadi. Limit Toshkent vaqti bilan soat {reset} "
                    "da yangilanadi.")
    elif per_day or bad_key:
        text = ("Botning Gemini kalitida nosozlik bor, tez orada tuzatiladi." if bad_key else
                f"Botning bugungi Gemini limiti tugadi. Soat {reset} da yangilanadi.")
        return text + (" Kutmaslik uchun o‘zingizning bepul Gemini kalitingizni ulang: /kalit" if c.ochiq else "")
    return None


def is_bad_key(e):
    s = str(e).lower()
    return "api key not valid" in s or "api_key_invalid" in s or "api key expired" in s
