"""Gemini TTS: matnni o'zbekcha ovozga aylantirish.

Model: Gemini 3.8 Flash TTS (gemini-3.8-flash-tts) — 130 ta til, ro'yxatda o'zbek tili ham bor («Northern Uzbek»).
Matn so'zma-so'z o'qiladi, ohang alohida maydonda beriladi (parts[].speech_metadata.style). Javob — WAV (24 kHz,
mono, 16 bit). Eski modellar sarlavhasiz PCM qaytaradi — ikkalasi ham qabul qilinadi.

Bepul tarifda har model uchun kunlik so'rovlar soni juda kam (daqiqasiga ham 3 tagacha). Shuning uchun:
- har matn bitta so'rov bilan o'qitiladi (juda uzun bo'lsa — CHUNK belgilik bo'laklar);
- birinchi modelning kunlik limiti tugasa — keyingisi (gemini-3.8-flash-lite-tts, u ham o'zbekchani biladi);
- tezlikni o'zgartirish Gemini'ga so'rov yubormaydi: tayyor ovoz ffmpeg bilan tezlashtiriladi.

Raqamlar o'qishdan oldin o'zbekcha so'z bilan yoziladi: «1991-yil» → «ming to‘qqiz yuz to‘qson birinchi yil»."""
import asyncio
import base64
import json
import logging
import os
import re
import time
import wave
from datetime import datetime, timedelta, timezone

import aiohttp

import kalit
import video

log = logging.getLogger("ovoz")

BASE = os.environ.get("GEMINI_BASE", "https://generativelanguage.googleapis.com").rstrip("/")
MODELS = [m.strip() for m in os.environ.get("TTS_MODELS", "gemini-3.8-flash-tts,gemini-3.8-flash-lite-tts").split(",")
          if m.strip()]
CHUNK = int(os.environ.get("TTS_CHUNK", "4500"))           # bitta so'rovga ko'pi bilan shuncha belgi
MAX_CHARS = int(os.environ.get("TTS_MAX_CHARS", "20000"))   # bitta matnning eng uzuni
NUMBERS = os.environ.get("TTS_NUMBERS", "1") != "0"         # raqamlarni o'zbekcha so'z bilan yozish
WAIT_MAX = float(os.environ.get("TTS_WAIT_MAX", "180"))     # hamma modellar band bo'lsa — jami shuncha kutamiz
TIMEOUT = float(os.environ.get("TTS_TIMEOUT", "300"))       # bitta so'rov uchun
SR = 24000

# Tugmalarda ko'rinadigan ovozlar (Gemini'da jami 30 ta tayyor ovoz bor): (nomi, jinsi, tavsifi)
VOICES = [
    ("Charon", "erkak", "diktor, ishonchli"),
    ("Orus", "erkak", "jiddiy, qat’iy"),
    ("Algenib", "erkak", "bo‘g‘iq, triller uchun"),
    ("Fenrir", "erkak", "hayajonli"),
    ("Alnilam", "erkak", "qat’iy, jurnalistcha"),
    ("Puck", "erkak", "quvnoq"),
    ("Achird", "erkak", "samimiy"),
    ("Kore", "ayol", "jiddiy, ishonchli"),
    ("Zephyr", "ayol", "yorqin"),
    ("Leda", "ayol", "yosh"),
    ("Sulafat", "ayol", "iliq"),
    ("Achernar", "ayol", "yumshoq"),
    ("Gacrux", "ayol", "vazmin"),
]
VOICE_NAMES = {v[0] for v in VOICES}
DEFAULT_VOICE = os.environ.get("TTS_VOICE", "Charon")
if DEFAULT_VOICE not in VOICE_NAMES:
    DEFAULT_VOICE = "Charon"

# (kalit, nomi, Gemini'ga beriladigan ohang — speech_metadata.style). Doimiy belgilar (yosh, jins, aksent) bu yerda
# yozilmaydi — ular ovozning o'zida.
STYLES = [
    ("oddiy", "Oddiy", ""),
    ("hikoya", "Hikoyachi", "engaging storyteller, natural pace, clear and expressive"),
    # egasi yuborgan namunadagi diktorga (ElevenLabs «Davronbek - Journalist») yaqin ohang; ovozi — Fenrir
    ("jurnalist", "Jurnalist", "confident Uzbek journalist narrating a gripping movie story: mature, authoritative and "
     "charismatic, precise diction, brisk smooth pace, wide dynamic intonation, strong emphasis on key words, short "
     "tense pauses before twists"),
    ("sirli", "Sirli", "tense and mysterious, low voice, suspenseful"),
    ("joshqin", "Jo‘shqin", "energetic and exciting, like a movie trailer"),
    ("quvnoq", "Quvnoq", "cheerful and friendly, smiling"),
    ("gamgin", "G‘amgin", "sad and emotional, soft and slow"),
    ("ertak", "Ertakchi", "warm and gentle fairy-tale storyteller for children, playful"),
    ("rasmiy", "Rasmiy", "professional news anchor, calm, neutral and clear"),
    ("pichir", "Pichirlab", "whispering, quiet and intimate"),
]
STYLE_KEYS = {s[0] for s in STYLES}
PRESET = {"v": "Fenrir", "s": "jurnalist", "x": 1.0}   # standart diktor (2026-12-24, namunaga o'lchab tanlangan)
SPEEDS = (0.9, 1.0, 1.1, 1.25, 1.5)

DEAD: dict[str, float] = {}   # model → shu vaqtgacha ishlatilmaydi (kunlik limit tugagan / model yo'q)
LEGACY: set[str] = set()      # yangi so'rov shaklini tushunmagan modellar (eski shakl bilan so'raladi)
AVAILABLE: set[str] | None = None   # kalit uchun ochiq modellar (ishga tushganda tekshiriladi)
_last_good: str | None = None


class TTSError(Exception):
    def __init__(self, status, msg, retry_after=None, per_day=False, retryable=None, quota=None):
        super().__init__(msg)
        self.status = status
        self.retry_after = retry_after     # Google aytgan kutish vaqti (soniya)
        self.per_day = per_day             # kunlik limit tugagan
        self.quota = quota                 # kunlik limit qiymati (Google aytgan bo'lsa)
        self.retryable = status in (429, 500, 502, 503, 504) if retryable is None else retryable


# ---------------------------------------------------------------- sozlamalar

def norm_settings(d):
    """{"v": ovoz, "s": ohang kaliti, "x": tezlik} — noto'g'ri qiymatlar standartga almashtiriladi."""
    d = d if isinstance(d, dict) else {}
    v = d.get("v") if d.get("v") in VOICE_NAMES else DEFAULT_VOICE
    s = d.get("s") if d.get("s") in STYLE_KEYS else "oddiy"
    try:
        x = float(d.get("x") or 1.0)
    except (TypeError, ValueError):
        x = 1.0
    x = min(SPEEDS, key=lambda a: abs(a - x))
    return {"v": v, "s": s, "x": x}


def voice_info(name):
    return next((v for v in VOICES if v[0] == name), (name, "", ""))


def voice_desc(name):
    _, sex, desc = voice_info(name)
    return ", ".join(x for x in (sex, desc) if x)


def style_name(key):
    return next((s[1] for s in STYLES if s[0] == key), "Oddiy")


def style_prompt(key):
    return next((s[2] for s in STYLES if s[0] == key), "")


def speed_label(x):
    return f"{x:g}x"


def set_available(names):
    """Ishga tushganda: kalit uchun ochiq modellar ro'yxati (bo'sh bo'lsa — tekshirilmagan deb olinadi)."""
    global AVAILABLE
    AVAILABLE = set(names or []) or None


def models_status():
    if AVAILABLE is None:
        return "tekshirilmagan"
    ok = [m for m in MODELS if m in AVAILABLE]
    return ("ochiq: " + ", ".join(ok)) if ok else "ovoz modellari bu kalit uchun ro‘yxatda yo‘q"


# ---------------------------------------------------------------- kunlik limit qachon yangilanadi

def _pacific_offset(now_utc):
    """AQSH Tinch okeani vaqti: yozda UTC−7, qishda UTC−8 (mart 2-yakshanba — noyabr 1-yakshanba)."""
    y = now_utc.year

    def sunday(month, n):
        d = datetime(y, month, 1)
        return d + timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))

    start = sunday(3, 2).replace(hour=10)    # 02:00 PST
    end = sunday(11, 1).replace(hour=9)      # 02:00 PDT
    naive = now_utc.replace(tzinfo=None)
    return -7 if start <= naive < end else -8


def reset_info():
    """(yangilanishgacha soniya, Toshkent vaqtida «13:00»). Kunlik limit Tinch okeani vaqti bilan yarim tunda
    yangilanadi."""
    now = datetime.now(timezone.utc)
    off = _pacific_offset(now)
    local = now + timedelta(hours=off)
    nxt = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (nxt - local).total_seconds(), f"{(5 - off) % 24:02d}:00"


def friendly(e):
    """Xatoni oddiy tilda tushuntiradi."""
    s = str(e).lower()
    if isinstance(e, TTSError):
        text = kalit.explain(e.per_day, kalit.is_bad_key(e), reset_info()[1])
        if text:
            return text
        if e.per_day:
            _, hhmm = reset_info()
            q = f" (har model uchun kuniga {e.quota} ta so‘rov)" if e.quota else ""
            return (f"Gemini ovozining bugungi bepul limiti tugadi{q}. Limit Toshkent vaqti bilan soat {hhmm} da "
                    "yangilanadi.")
        if e.status in (401, 403):
            if "api key not valid" in s or "api_key_invalid" in s or "invalid api key" in s:
                return "Gemini kaliti noto‘g‘ri (Render → GEMINI_API_KEY)."
            return f"Gemini bu kalit bilan ovoz modeliga ruxsat bermadi ({str(e)[:160]})."
        if e.status == 404:
            return "Gemini ovoz modeli bu kalit uchun ochiq emas."
        if e.retryable:
            return ("Gemini hozir juda band — bir necha daqiqa kutsam ham javob bermadi. Birozdan keyin qayta "
                    "urinib ko‘ring.")
        if e.status == 400:
            return f"Gemini so‘rovni qabul qilmadi: {str(e)[:200]}"
    return str(e)[:300] or type(e).__name__


def _error(status, txt):
    msg, retry, per_day, quota = "", None, False, None
    try:
        err = (json.loads(txt) or {}).get("error") or {}
        msg = str(err.get("message") or "")
        for d in err.get("details") or []:
            rd = d.get("retryDelay")
            if rd:
                try:
                    retry = float(str(rd).rstrip("s"))
                except ValueError:
                    pass
            for v in d.get("violations") or []:
                if "PerDay" in str(v.get("quotaId") or ""):
                    per_day = True
                    quota = v.get("quotaValue") or quota
    except (ValueError, AttributeError, TypeError):
        pass
    if not msg:
        msg = re.sub(r"\s+", " ", txt or "")[:300]
    return TTSError(status, msg[:400], retry_after=retry, per_day=per_day, quota=quota)


# ---------------------------------------------------------------- matnni tayyorlash

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2190-\u21FF\u2B00-\u2BFF\uFE0F\u200D\u20E3]+")
_ONES = ["nol", "bir", "ikki", "uch", "to‘rt", "besh", "olti", "yetti", "sakkiz", "to‘qqiz"]
_TENS = ["", "o‘n", "yigirma", "o‘ttiz", "qirq", "ellik", "oltmish", "yetmish", "sakson", "to‘qson"]
_SCALES = ((10 ** 12, "trillion"), (10 ** 9, "milliard"), (10 ** 6, "million"), (10 ** 3, "ming"))
_MONTHS = ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentyabr", "oktyabr", "noyabr",
           "dekabr"]
_CUR = {"$": "dollar", "€": "yevro", "£": "funt", "₽": "rubl"}
_UZ_WORDS = re.compile(
    r"(?i)\b(va|bu|uchun|bilan|edi|ham|emas|bor|men|sen|biz|siz|ular|qilib|keyin|lekin|chunki|yil|yili|yilda|"
    r"kun|soat|ta|bir|ikki|qanday|nima|kim|endi|hozir|juda|eng|bo['‘’`ʻ]?l\w*|qil\w*|kel\w*|ket\w*|o['‘’`ʻ]z\w*)\b")
_EN_WORDS = re.compile(r"(?i)\b(the|and|is|are|was|of|to|you|with|this|that|for|in|on|it)\b")
_RU_WORDS = re.compile(r"(?i)(?<![а-яё])(и|в|не|на|что|это|как|я|он|она|мы|вы|они|был|была)(?![а-яё])")


def _h(n):
    """1..999 → so'z."""
    out = []
    h, r = divmod(n, 100)
    if h:
        out.append("yuz" if h == 1 else f"{_ONES[h]} yuz")
    t, o = divmod(r, 10)
    if t:
        out.append(_TENS[t])
    if o:
        out.append(_ONES[o])
    return " ".join(out)


def int_words(n):
    """Butun son → o'zbekcha so'z: 1991 → «ming to‘qqiz yuz to‘qson bir»."""
    if n == 0:
        return "nol"
    out = []
    for val, name in _SCALES:
        if n >= val:
            q, n = divmod(n, val)
            out.append(name if (q == 1 and name == "ming") else f"{_h(q)} {name}")
    if n:
        out.append(_h(n))
    return " ".join(out)


def ordinal(words):
    """«bir» → «birinchi», «yigirma» → «yigirmanchi», «ellik» → «elliginchi»."""
    parts = words.split(" ")
    last = parts[-1]
    if last == "ellik":
        last = "elliginchi"
    elif last[-1] in "aeiou":
        last += "nchi"
    else:
        last += "inchi"
    return " ".join(parts[:-1] + [last])


def _digits(s):
    return " ".join(_ONES[int(c)] for c in s)


def _dec_words(ip, fp):
    den = {1: "o‘ndan", 2: "yuzdan", 3: "mingdan"}.get(len(fp))
    head = f"{_num_words(ip)} butun"
    return f"{head} {den} {int_words(int(fp))}" if den else f"{head} {_digits(fp)}"


def _num_words(s):
    if len(s) > 1 and s.startswith("0") or len(s) > 15:
        return _digits(s)        # 007, 0125, karta raqami — raqamma-raqam
    return int_words(int(s))


def _split_num(tok):
    """«1 000,5», «1.500», «1,000.25», «2,5» → (butun qismi, kasr qismi)."""
    t = tok.replace("\u00A0", " ").replace("\u202F", " ")
    m = re.fullmatch(r"(\d{1,3}(?: \d{3})+)(?:[.,](\d+))?", t)
    if m:
        return m.group(1).replace(" ", ""), m.group(2)
    m = re.fullmatch(r"(\d{1,3}(?:\.\d{3})+)(?:,(\d+))?", t)
    if m:
        return m.group(1).replace(".", ""), m.group(2)
    m = re.fullmatch(r"(\d{1,3}(?:,\d{3})+)(?:\.(\d+))?", t)
    if m:
        return m.group(1).replace(",", ""), m.group(2)
    m = re.fullmatch(r"(\d+)(?:[.,](\d+))?", t)
    return (m.group(1), m.group(2)) if m else (re.sub(r"\D", "", t), None)


_TOKEN = re.compile(
    r"(?P<date>(?<![\w.])(?P<d>[0-3]?\d)\.(?P<mo>[01]?\d)\.(?P<y>\d{4})(?![\w]|\.\d))"
    r"|(?P<time>(?<![\w:.,])(?P<hh>[01]?\d|2[0-3]):(?P<mm>[0-5]\d)(?![\w:]))"
    r"|(?P<num>(?<![\w])(?:\d{1,3}(?:[ \u00A0\u202F]\d{3})+(?!\d)|\d{1,3}(?:\.\d{3})+(?![.,]?\d)"
    r"|\d{1,3}(?:,\d{3})+(?![.,]?\d)|\d+)(?:[.,]\d+(?![.,]\d))?)"
    r"(?P<pct>\s?%)?(?P<cur> ?[$€£₽])?(?P<suf>-(?:inchi|nchi|chi|инчи|нчи|чи)\b|-(?=[^\W\d_]))?"
    r"(?P<glue>[^\W\d_]+)?"
)
# Telefon: +998 90 123 45 67 → har guruh alohida o'qiladi (aks holda «90 123» ming deb o'qilardi)
_PHONE = re.compile(r"(?<![\w+])(\+?998[ -]?)?\(?(\d{2})\)?[ -]?(\d{3})[ -]?(\d{2})[ -]?(\d{2})(?![\w])")


def _phone_sub(m):
    s = m.group(0)
    if not (m.group(1) or re.search(r"[ ()-]", s)):
        return s
    pre = ""
    if m.group(1):
        pre = ("plyus " if "+" in m.group(1) else "") + "998, "
    return pre + ", ".join(m.groups()[1:])


def _sub_token(m):
    if m.group("date"):
        d, mo, y = int(m.group("d")), int(m.group("mo")), int(m.group("y"))
        if 1 <= d <= 31 and 1 <= mo <= 12:
            return f"{ordinal(int_words(d))} {_MONTHS[mo - 1]}, {ordinal(int_words(y))} yil"
        return " ".join(int_words(int(x)) for x in (m.group("d"), m.group("mo"), m.group("y")))
    if m.group("time"):
        hh, mm = int(m.group("hh")), int(m.group("mm"))
        if mm == 0:
            return int_words(hh)
        return f"{int_words(hh)} {'nol ' + _ONES[mm] if mm < 10 else int_words(mm)}"
    ip, fp = _split_num(m.group("num"))
    words = _dec_words(ip, fp) if fp else _num_words(ip)
    tail = ""
    if m.group("pct"):
        tail += " foiz"
    if m.group("cur"):
        tail += " " + _CUR[m.group("cur").strip()]
    suf, glue = m.group("suf"), m.group("glue") or ""
    if suf and not fp and not tail:
        words = ordinal(words)
        if suf != "-":           # «5-chi» → «beshinchi» (qo'shimcha so'zga qo'shilgan)
            return words + glue
        return words + " " + glue
    if suf:
        return words + tail + " " + glue
    if glue:
        if glue[0].isupper():
            return words + tail + " " + glue
        if not tail and glue.startswith("ga") and words[-1] in "kq":   # 40ga → qirqqa, 50ga → ellikka
            glue = ("ka" if words[-1] == "k" else "qa") + glue[2:]
        return words + tail + glue
    return words + tail


_L2C = [("o‘", "ў"), ("O‘", "Ў"), ("g‘", "ғ"), ("G‘", "Ғ"), ("sh", "ш"), ("ch", "ч"), ("ya", "я"), ("yu", "ю"),
        ("yo", "ё"), ("ye", "е")]
_L2C_1 = dict(zip("abdefghijklmnopqrstuvxyz", "абдефгҳижклмнопқрстувхйз"))


def _to_cyr(words):
    """Raqam so'zlarini (cheklangan lug'at) kirillga o'giradi: «to‘qqiz» → «тўққиз», «ellik» → «эллик»."""
    out = []
    for w in words.split(" "):
        if not w:
            out.append(w)
            continue
        r = w
        for a, b in _L2C:
            r = r.replace(a, b)
        r = "".join(_L2C_1.get(ch, ch) for ch in r)
        if r.startswith("е") and not w.startswith("ye"):
            r = "э" + r[1:]
        out.append(r)
    return " ".join(out)


def uzbek_text(text):
    """Matn o'zbekchami (raqamlarni o'zbekcha o'qish kerakmi)? Inglizcha va ruscha matnga tegmaymiz."""
    if re.search(r"[ўқғҳЎҚҒҲ]", text):
        return True
    cyr = len(re.findall(r"[а-яёА-ЯЁ]", text))
    lat = len(re.findall(r"[a-zA-Z]", text))
    if cyr > lat:
        return len(_RU_WORDS.findall(text)) < 2
    if re.search(r"[oOgG][‘'’`ʻ]", text) or _UZ_WORDS.search(text):
        return True
    return len(_EN_WORDS.findall(text)) < 2


def numbers_to_words(text):
    """Raqamlarni o'zbekcha so'z bilan yozadi (sanalar, vaqt, foiz, kasr, «5-sinf», «2020-yilda», «5ta»)."""
    if not re.search(r"\d", text) or not uzbek_text(text):
        return text
    cyr = len(re.findall(r"[а-яёА-ЯЁ]", text)) > len(re.findall(r"[a-zA-Z]", text))
    t = _PHONE.sub(_phone_sub, text)
    t = re.sub(r"([$€£₽]) ?(\d+(?:[.,  ]\d{3})*(?:[.,]\d+)?)", r"\2\1", t)      # $100 → 100$
    t = re.sub(r"(?<![\w])\+(?=\d)", "plyus ", t)
    if not cyr:
        return _TOKEN.sub(_sub_token, t)

    def sub(m):
        w = _sub_token(m)
        glue = (m.group("glue") or "") if m.group("num") else ""
        if glue and w.endswith(glue):     # kirillcha qo'shimcha (masalan «5та», «5-синф») o'zgarmaydi
            return _to_cyr(w[:-len(glue)]) + glue
        return _to_cyr(w)
    return _TOKEN.sub(sub, t)


def clean(text):
    """O'qilmaydigan belgilarni olib tashlaydi: emoji, havolalar, markdown belgilari, «#»."""
    t = (text or "").replace("\r", "")
    t = re.sub(r"https?://\S+|www\.\S+", " ", t)
    t = _EMOJI.sub(" ", t)
    t = t.replace("`", "‘").replace("´", "‘")
    t = re.sub(r"[*_~|•▪►◄■□●○]+", " ", t)
    t = re.sub(r"(?<![\w&])#(?=\w)", "", t)
    t = re.sub(r"[ \t\u00A0]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def prepare(text):
    t = clean(text)
    if NUMBERS:
        t = numbers_to_words(t)
    return re.sub(r"[ \t]+", " ", t).strip()


def split_chunks(text, size=None):
    """Uzun matnni so'rovlarga bo'ladi: avval xatboshilar, keyin gaplar, keyin so'zlar bo'yicha."""
    size = size or CHUNK
    if len(text) <= size:
        return [text]
    units = []                       # (bo'lak, oldidagi ajratgich)
    for pi, para in enumerate(p for p in text.split("\n") if p.strip()):
        sents = re.split(r"(?<=[.!?…])\s+", para.strip())
        for si, s in enumerate(sents):
            sep = ("\n" if pi else "") if si == 0 else " "
            while len(s) > size:     # juda uzun gap — vergul yoki bo'shliq bo'yicha
                cut = max(s.rfind(", ", 0, size), s.rfind(" ", 0, size))
                cut = cut + 1 if cut > size // 3 else size
                units.append((s[:cut].strip(), sep))
                s, sep = s[cut:].strip(), " "
            if s:
                units.append((s, sep))
    chunks, cur = [], ""
    for u, sep in units:
        if cur and len(cur) + len(sep) + len(u) > size:
            chunks.append(cur)
            cur = u
        else:
            cur = (cur + sep + u) if cur else u
    if cur:
        chunks.append(cur)
    return chunks


# ---------------------------------------------------------------- Gemini so'rovi

def _order():
    now, own = time.time(), kalit.own()
    dead, good = (own.tts_dead, own.tts_good) if own else (DEAD, _last_good)
    models = [m for m in MODELS if dead.get(m, 0) <= now]
    if AVAILABLE:
        known = [m for m in models if m in AVAILABLE]
        models = known + [m for m in models if m not in AVAILABLE]
    if good in models:
        models.remove(good)
        models.insert(0, good)
    return models


async def _post(session, key, model, text, voice, style, legacy):
    part = {"text": text}
    if style and not legacy:
        part["speech_metadata"] = {"style": style}
    vc = {"prebuiltVoiceConfig": {"voiceName": voice}} if legacy else {"voice": voice}
    body = {"contents": [{"role": "user", "parts": [part]}],
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": vc}}}
    async with session.post(f"{BASE}/v1beta/models/{model}:generateContent", headers={"x-goog-api-key": key},
                            json=body, timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as r:
        txt = await r.text()
        status = r.status
    if status != 200:
        raise _error(status, txt)
    j = json.loads(txt)
    cands = j.get("candidates") or []
    out = []
    for p in ((cands[0].get("content") or {}).get("parts") or []) if cands else []:
        d = p.get("inlineData") or p.get("inline_data") or {}
        if d.get("data"):
            out.append((base64.b64decode(d["data"]), d.get("mimeType") or d.get("mime_type") or ""))
    if out:
        return out
    why = (j.get("promptFeedback") or {}).get("blockReason") or (cands[0].get("finishReason") if cands else None)
    raise TTSError(0, f"Gemini ovoz qaytarmadi ({why or 'javob bo‘sh'})", retryable=True)


def _schema_error(e):
    s = str(e)
    return e.status == 400 and ("Unknown name" in s or "Invalid JSON payload" in s or "speech_metadata" in s
                                or "cannot find field" in s.lower())


async def _request(session, key, model, text, voice, style):
    """Yangi shakl (voiceConfig.voice + speech_metadata); model tushunmasa — eski shakl (prebuiltVoiceConfig)."""
    if model not in LEGACY:
        try:
            return await _post(session, key, model, text, voice, style, legacy=False)
        except TTSError as e:
            if not _schema_error(e):
                raise
            log.warning("tts %s: yangi so'rov shakli qabul qilinmadi (%s) — eski shaklga o'taman", model, str(e)[:160])
            LEGACY.add(model)
    return await _post(session, key, model, text, voice, style, legacy=True)


async def synth(session, key, text, voice, style="", notify=None):
    """Bitta bo'lakni o'qitadi: modellarni navbat bilan sinaydi, band bo'lsa — kutib yana urinadi.
    Qaytaradi ([(audio baytlari, mime)], model)."""
    global _last_good
    own = kalit.own()                  # mijoz o'z kalitini ulagan bo'lsa — o'shaniki
    key, dead = (own.key, own.tts_dead) if own else (key, DEAD)
    waited, rnd = 0.0, 0
    while True:
        busy, day, quota, retry_after, first_err = False, 0, None, None, None
        order = _order()
        if not order:
            left, _ = reset_info()
            raise TTSError(429, "hamma ovoz modellarining kunlik limiti tugagan", per_day=True,
                           retry_after=left)
        for model in order:
            t0 = time.time()
            try:
                out = await _request(session, key, model, text, voice, style)
                if own:
                    own.tts_good = model
                else:
                    _last_good = model
                log.info("tts ok: %s, %s, %d belgi, %.0fs", model, voice, len(text), time.time() - t0)
                return out, model
            except TTSError as e:
                log.warning("tts %s xato: %s %s", model, e.status, str(e)[:200])
                if e.status in (401, 403) or kalit.is_bad_key(e):
                    raise
                if e.status == 404:
                    dead[model] = time.time() + 6 * 3600
                    first_err = first_err or e
                elif e.status == 429 and e.per_day:
                    dead[model] = time.time() + reset_info()[0] + 120
                    day += 1
                    quota = quota or e.quota
                elif e.retryable:
                    busy = True
                    if e.retry_after:
                        retry_after = max(retry_after or 0.0, e.retry_after)
                else:
                    first_err = first_err or e
            except (asyncio.TimeoutError, aiohttp.ClientError, ValueError) as e:
                log.warning("tts %s: %r", model, e)
                busy = True
        if not busy:
            if day and not first_err:
                raise TTSError(429, "kunlik limit tugadi", per_day=True, quota=quota)
            raise first_err or TTSError(0, "ovoz modellari javob bermadi", retryable=False)
        if waited >= WAIT_MAX:
            raise TTSError(503, "Gemini band", retryable=True)
        rnd += 1
        delay = min(max(retry_after or 0.0, 12.0 * rnd), 65.0, WAIT_MAX - waited)
        log.info("tts: modellar band — %.0fs kutamiz (%d-marta)", delay, rnd)
        if notify:
            try:
                notify(f"⏳ Gemini band. {max(1, round(delay))} soniyadan keyin o‘zim yana urinaman ({rnd}-marta)…")
            except Exception:
                pass
        await asyncio.sleep(delay)
        waited += delay


def _write_audio(data, mime, base):
    """Gemini javobini faylga yozadi: WAV o'zi, sarlavhasiz PCM — WAV sarlavhasi bilan."""
    m = (mime or "").lower()
    if data[:4] == b"RIFF":
        path = base + ".wav"
        with open(path, "wb") as f:
            f.write(data)
        return path
    if "mpeg" in m or "mp3" in m or data[:3] == b"ID3":
        path = base + ".mp3"
    elif "ogg" in m or data[:4] == b"OggS":
        path = base + ".ogg"
    else:                        # audio/L16;codec=pcm;rate=24000
        rate = re.search(r"rate=(\d+)", m)
        path = base + ".wav"
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(rate.group(1)) if rate else SR)
            w.writeframes(data[: len(data) // 2 * 2])
        return path
    with open(path, "wb") as f:
        f.write(data)
    return path


async def _join(files, out, gap=0.35):
    """Bir nechta bo'lakni bitta WAV ga (24 kHz, mono) birlashtiradi, orasida qisqa pauza."""
    n = len(files)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for f in files:
        cmd += ["-i", f]
    fc = "".join(f"[{i}:a]aresample={SR},aformat=sample_fmts=s16:channel_layouts=mono"
                 + (f",apad=pad_dur={gap}" if i < n - 1 else "") + f"[a{i}];" for i in range(n))
    fc += "".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[out]"
    cmd += ["-filter_complex", fc, "-map", "[out]", "-c:a", "pcm_s16le", out]
    await video.run(cmd, timeout=600)
    return out


async def make_audio(session, key, text, st, out_dir, notify=None, tag=None):
    """Matnni o'qitib, «xom» WAV ni yozadi. Qaytaradi {"raw", "model", "chunks", "text"}."""
    if not key:
        raise TTSError(401, "Gemini kaliti kiritilmagan", retryable=False)
    st = norm_settings(st)
    t = prepare(text)
    if not re.search(r"\w", t):
        raise TTSError(0, "matnda o‘qiladigan so‘z yo‘q", retryable=False)
    if len(t) > MAX_CHARS:
        raise TTSError(0, f"matn juda uzun ({len(t)} belgi, ko‘pi bilan {MAX_CHARS})", retryable=False)
    chunks = split_chunks(t)
    tag = tag or str(int(time.time() * 1000))
    files, models = [], []
    for i, ch in enumerate(chunks):
        if notify and len(chunks) > 1:
            try:
                notify(f"🗣 Gemini o‘qiyapti: {i + 1}/{len(chunks)}-qism…")
            except Exception:
                pass
        out, model = await synth(session, key, ch, st["v"], style_prompt(st["s"]), notify)
        models.append(model)
        for j, (data, mime) in enumerate(out):
            files.append(_write_audio(data, mime, os.path.join(out_dir, f"tts_{tag}_{i}_{j}")))
    raw = os.path.join(out_dir, f"tts_{tag}_raw.wav")
    if len(files) == 1 and files[0].endswith(".wav"):
        os.replace(files[0], raw)
    else:
        await _join(files, raw)
        for f in files:
            try:
                os.remove(f)
            except OSError:
                pass
    return {"raw": raw, "model": models[0], "models": models, "chunks": len(chunks), "text": t}


async def finalize(raw, out, speed=1.0, loud=True):
    """Xom ovozdan tayyor mp3: tezlik (ohang o'zgarmaydi), balandlik −16 LUFS ga keltiriladi.
    Qaytaradi: davomiyligi (soniya)."""
    flt = []
    if abs(speed - 1.0) > 0.01:
        flt.append(f"atempo={speed:.3f}")
    if loud:
        flt.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    flt.append("aresample=44100")
    await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", raw, "-af", ",".join(flt), "-ac", "1",
                     "-c:a", "libmp3lame", "-b:a", "160k", out], timeout=600)
    return await video.audio_duration(out)
