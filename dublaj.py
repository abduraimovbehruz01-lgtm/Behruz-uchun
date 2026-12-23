"""/dublaj — yuborilgan videoni o'zbekcha dublaj qilish (Gemini: tarjima + ovoz).

Oqim: /dublaj → video → Gemini videoni ko'rib-eshitib personajlarni, gaplarni (vaqti bilan), o'zbekcha tarjimani va
musiqa joylarini topadi → tarjima va ovozlar ko'rsatiladi → «✅ Dublaj qilish» → tayyor video.

Tovush qoidasi (egasi so'ragan, 2026-12-24): asl videodan FAQAT musiqa joylari qoladi. Gapirilgan joyda asl ovoz
to'liq o'chadi, o'rniga personajga mos o'zbekcha ovoz qo'yiladi. Gap ostida musiqa ham bo'lsa — stereo videoda musiqa
yon kanallardan (L−R, unda gap deyarli yo'q) davom ettiriladi; yon kanalda gap eshitilsa — butunlay jim qilinadi.

Gemini ovozining bepul kunlik limiti kichik, shuning uchun har gapga emas, har PERSONAJGA bitta so'rov yuboriladi:
hamma gaplari orasiga <long pause> qo'yib o'qitiladi, keyin pauzalar bo'yicha kesiladi. O'qilgan ovoz saqlanadi —
bitta personajning ovozi almashtirilsa, faqat o'shaniki qayta so'raladi.
Tasvir qayta kodlanmaydi (H.264/HEVC bo'lsa), shuning uchun kichik serverda ham tez."""
import asyncio
import hashlib
import html
import json
import logging
import os
import re
import shutil
import time
import wave
from types import SimpleNamespace

import numpy as np
from aiogram import F
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

import gemini
import ovoz
import video

log = logging.getLogger("dublaj")

D = None                                                    # setup() to'ldiradi
SESS: dict[int, "Sess"] = {}
WAIT: dict[int, float] = {}                                 # uid → /dublaj bosilgan vaqt (video kutilyapti)
WAIT_SEC = 30 * 60
SESS_TTL = 6 * 3600
MAX_SEC = int(os.environ.get("DUB_MAX_SEC", "300"))         # videoning eng uzuni
MAX_VOICES = int(os.environ.get("DUB_MAX_VOICES", "6"))     # ko'pi bilan shuncha xil ovoz (har biri — 1 so'rov)
UPLOAD_MB = int(os.environ.get("DUB_UPLOAD_MB", "150"))     # shundan katta video Gemini'ga faqat ovoz bo'lib ketadi
MAX_SPEED = float(os.environ.get("DUB_MAX_SPEED", "1.4"))   # gap joyiga sig'masa, ko'pi bilan shuncha tezlashadi
DUCK = 0.35                                                 # dublaj gapi musiqa ustiga tushsa — musiqa shunga pasayadi
SR = 44100
PAUSE = "\n<long pause>\n"
CAPTION_RE = re.compile(r"^\s*/?(dublaj|dublyaj|дубляж)\b", re.I)
EDIT_RE = re.compile(r"^\s*(\d{1,3})\s*[.):\-–]\s*(\S.*)$")
VIDEO_EXT = re.compile(r"\.(mkv|mp4|avi|mov|m4v|webm|ts|wmv|flv|mpg|mpeg|3gp)$", re.I)
MIMES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
         ".avi": "video/x-msvideo", ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".wmv": "video/x-ms-wmv",
         ".flv": "video/x-flv", ".3gp": "video/3gpp"}
_TASKS: set = set()


class DubError(Exception):
    """Foydalanuvchiga shundayligicha ko'rsatiladigan xato."""


class Sess:
    def __init__(self, uid, chat_id, d, src):
        self.uid, self.chat_id, self.dir, self.src = uid, chat_id, d, src
        self.path = None
        self.info = {}
        self.chars = []      # {"id", "ism", "jins", "tavsif", "ohang", "v"}
        self.lines = []      # {"c", "a", "b", "asl", "uz"}
        self.music = []      # {"a", "b", "sung"}
        self.speech = []     # VAD topgan gap joylari
        self.cache = {}      # (ovoz, ohang, matn) → wav
        self.task = None
        self.edit = False    # «3. yangi matn» xabarlari shu yerga tegishlimi
        self.t = time.time()

    @property
    def busy(self):
        return bool(self.task and not self.task.done())


# ---------------------------------------------------------------- Gemini: tarjima

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "personajlar": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {
                "id": {"type": "INTEGER"}, "ism": {"type": "STRING"},
                "jins": {"type": "STRING", "enum": ["erkak", "ayol"]},
                "tavsif": {"type": "STRING"},
                "ovoz": {"type": "STRING", "enum": [v[0] for v in ovoz.VOICES]},
                "ohang": {"type": "STRING"}},
            "required": ["id", "ism", "jins", "tavsif", "ovoz", "ohang"]}},
        "gaplar": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {
                "personaj": {"type": "INTEGER"}, "boshlanish": {"type": "NUMBER"}, "tugash": {"type": "NUMBER"},
                "asl": {"type": "STRING"}, "uzbekcha": {"type": "STRING"}},
            "required": ["personaj", "boshlanish", "tugash", "asl", "uzbekcha"]}},
        "musiqa": {"type": "ARRAY", "items": {
            "type": "OBJECT",
            "properties": {"boshlanish": {"type": "NUMBER"}, "tugash": {"type": "NUMBER"},
                           "qoshiq": {"type": "BOOLEAN"}},
            "required": ["boshlanish", "tugash", "qoshiq"]}},
    },
    "required": ["personajlar", "gaplar", "musiqa"],
}


def prompt(total, has_picture):
    voices = "\n".join(f"- {n}: {sex}, {desc}" for n, sex, desc in ovoz.VOICES)
    return (
        f"This is a {'video' if has_picture else 'soundtrack of a video'}, {total:.1f} seconds long. We dub it into "
        "Uzbek: every spoken line is replaced by an Uzbek voice actor. "
        + ("Watch and listen carefully; use the picture to tell who is speaking.\n" if has_picture
           else "Listen carefully and tell the speakers apart by voice.\n") +
        "1) \"personajlar\": everyone who speaks (a narrator is also a character). \"id\" from 1; \"ism\": the name if it "
        "is said, otherwise a short Uzbek description («Qiz», «Politsiyachi», «Hikoyachi»); \"jins\"; \"tavsif\": 2–5 "
        "Uzbek words about age and character; \"ovoz\": the voice from the list below that fits this character's sex, "
        "age and temper best. The sex must match (erkak = male, ayol = female; for a small child take a young or "
        "bright voice). Give different characters different voices; \"ohang\": 3–8 English words on how this character "
        "talks in this video (emotion, pace, volume), without age, sex or accent.\n"
        f"Voices:\n{voices}\n"
        "2) \"gaplar\": ALL spoken lines in chronological order, nothing skipped. One item = one phrase of one speaker "
        "without a long pause inside (usually 1–8 s; split longer speech at pauses). \"boshlanish\" and \"tugash\": "
        "exact seconds from the start of the file, 0.1 s precision (75.4, not 1:15.4). \"asl\": what is said, in the "
        "original language. \"uzbekcha\": natural spoken Uzbek (Latin script, o‘ and g‘ with the ‘ sign), the way a "
        "living person would say it, not word by word; keep the meaning, emotion and politeness level (sen/siz). It "
        "must be speakable in the same time: at most about 14 characters per second of the line, shorten it if needed. "
        "Only the words to be spoken: no notes, no emojis. If the original is already Uzbek, keep it as it is.\n"
        "Do not list laughter, screams, breathing or sung lyrics as lines.\n"
        "3) \"musiqa\": every stretch where music is audible, also when it plays quietly under speech; seconds as "
        "above. \"qoshiq\" = true if someone sings in it. Plain noise and sound effects are not music. If there is no "
        "music, return an empty list."
    )


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def assign_voices(chars, lines):
    """Har personajga jinsiga mos ovoz: iloji bo'lsa hammasi har xil. Personaj ko'p bo'lsa, kam gapiradiganlari
    ko'p gapiradiganlarning ovozini bo'lishadi (so'rovlar soni MAX_VOICES dan oshmasin)."""
    sex_of = {n: s for n, s, _ in ovoz.VOICES}
    talk = {c["id"]: sum(len(x["uz"]) for x in lines if x["c"] == c["id"]) for c in chars}
    used = []
    for c in sorted(chars, key=lambda c: -talk[c["id"]]):
        same = [n for n, s, _ in ovoz.VOICES if s == c["jins"]]
        want = c.get("v") if sex_of.get(c.get("v")) == c["jins"] else None
        if want and want not in used and len(used) < MAX_VOICES:
            v = want
        else:
            free = [n for n in same if n not in used]
            shared = [n for n in used if n in same]
            if free and (len(used) < MAX_VOICES or not shared):
                v = free[0]
            else:
                v = want if want in shared else (shared or same)[-1]
        c["v"] = v
        if v not in used:
            used.append(v)


def parse(data, total):
    """Gemini javobini tozalaydi: (personajlar, gaplar, musiqa)."""
    chars = {}
    for c in data.get("personajlar") or []:
        try:
            i = int(c.get("id"))
        except (TypeError, ValueError):
            continue
        chars[i] = {"id": i, "ism": (str(c.get("ism") or "").strip() or f"{i}-personaj")[:40],
                    "jins": "ayol" if c.get("jins") == "ayol" else "erkak",
                    "tavsif": str(c.get("tavsif") or "").strip()[:60],
                    "ohang": re.sub(r"[<>\n]", " ", str(c.get("ohang") or "")).strip()[:120], "v": c.get("ovoz")}
    lines = []
    for g in data.get("gaplar") or []:
        a, b, uz = _num(g.get("boshlanish")), _num(g.get("tugash")), clean_line(g.get("uzbekcha"))
        if a is None or not re.search(r"\w", uz) or not 0 <= a < total - 0.1:
            continue
        b = min(total, b if b is not None and b > a + 0.2 else a + 1.0)
        try:
            cid = int(g.get("personaj"))
        except (TypeError, ValueError):
            cid = 0
        if cid not in chars:
            chars[cid] = {"id": cid, "ism": "Noma’lum", "jins": "erkak", "tavsif": "", "ohang": "", "v": None}
        lines.append({"c": cid, "a": a, "b": b, "asl": str(g.get("asl") or "").strip(), "uz": uz})
    lines.sort(key=lambda x: x["a"])
    speaking = {x["c"] for x in lines}
    chars = [c for i, c in chars.items() if i in speaking]
    assign_voices(chars, lines)
    music = []
    for m in data.get("musiqa") or []:
        a, b = _num(m.get("boshlanish")), _num(m.get("tugash"))
        if a is not None and b is not None and min(b, total) - max(a, 0) > 0.3:
            music.append({"a": max(0.0, a), "b": min(total, b), "sung": bool(m.get("qoshiq"))})
    return chars, lines, music


def clean_line(t):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]*>|\[[^\]]*\]", " ", str(t or ""))).strip()


async def ask_gemini(s, st):
    total = s.info["duration"]
    ext = os.path.splitext(s.path)[1].lower()
    tries = []
    if ext in MIMES and os.path.getsize(s.path) <= UPLOAD_MB * 1024 * 1024:
        tries.append((s.path, MIMES[ext], True))
    tries.append((None, "audio/mpeg", False))
    for n, (path, mime, pic) in enumerate(tries):
        last = n == len(tries) - 1
        info = None
        try:
            if path is None:
                path = os.path.join(s.dir, "asl.mp3")
                await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", s.path, "-map", "0:a:0", "-af",
                                 "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame",
                                 "-b:a", "64k", path], timeout=1200)
            await st.set("📤 Video Gemini’ga yuborilmoqda…", force=True)
            info = await D.gem.upload(D.http(), path, mime)
            await st.set("🧠 Gemini gaplarni eshitib, personajlarni ajratib, o‘zbekchaga o‘giryapti… (1–4 daqiqa)",
                         force=True)
            parts = [{"file_data": {"mime_type": info.get("mimeType") or mime, "file_uri": info["uri"]}},
                     {"text": prompt(total, pic)}]
            tok = gemini.NOTIFY.set(st.soon)
            try:
                return await D.gem.generate_json(D.http(), parts, SCHEMA, temperature=0.3, prefer_strong=True,
                                                 max_wait=None if last else 60)
            finally:
                gemini.NOTIFY.reset(tok)
        except gemini.GeminiError as e:
            if last or e.per_day or e.status in (401, 403):
                raise
            log.warning("dublaj: video bilan bo'lmadi, faqat ovozini yuboraman: %s", str(e)[:200])
        finally:
            if info:
                await D.gem.delete(D.http(), info.get("name"))


# ---------------------------------------------------------------- vaqt oraliqlari

def merge(r, gap=0.0):
    out = []
    for a, b in sorted((a, b) for a, b in r if b > a):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def subtract(r, cut):
    out = []
    cut = merge(cut)
    for a, b in merge(r):
        for x, y in cut:
            if y <= a or x >= b:
                continue
            if x > a:
                out.append([a, x])
            a = max(a, y)
            if a >= b:
                break
        if a < b:
            out.append([a, b])
    return out


def snap_starts(lines, speech):
    """Gemini vaqtlari ~0.5 s adashishi mumkin — gap boshini VAD topgan eng yaqin nutq boshiga suradi."""
    last = -1.0
    for x in lines:
        near = [a for a, _ in speech if abs(a - x["a"]) <= 0.7 and a > last + 0.2]
        if near:
            a = min(near, key=lambda v: abs(v - x["a"]))
            x["b"] = max(x["b"], a + 0.3)
            x["a"] = a
        last = x["a"]


def sound_plan(lines, music, speech, total):
    """Qaytaradi (saqlanadigan joylar, musiqa ostidagi gap joylari). Saqlanadigani — musiqa bor va gap yo'q joylar."""
    said = [(x["a"] - 0.12, x["b"] + 0.15) for x in lines]
    sung = [(m["a"], m["b"]) for m in music if m["sung"]]
    voice = []
    for a, b in speech:
        is_line = any(a < y and b > x for x, y in said)
        in_song = any(a >= x - 0.3 and b <= y + 0.3 for x, y in sung)
        if is_line or not in_song:                 # qo'shiqchi ovozi — musiqaning o'zi, qoladi
            voice.append((a - 0.12, b + 0.2))
    mute = merge(said + voice)
    mus = merge([(m["a"], m["b"]) for m in music], gap=1.0)
    keep = [r for r in subtract(mus, mute) if r[1] - r[0] >= 0.5]
    under = subtract(mus, keep)
    return keep, under


# ---------------------------------------------------------------- ovoz

def read_wav(path):
    with wave.open(path) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).copy()


def write_wav(path, x):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(x.tobytes())


def split_by_pauses(start, end, pauses, n):
    """n ta gap orasida n−1 ta eng uzun pauza. Ular qolganlaridan aniq uzunroq bo'lmasa — None (ishonchsiz)."""
    if n == 1:
        return [(start, end)]
    p = sorted(pauses, key=lambda r: r[0] - r[1])
    if len(p) < n - 1:
        return None
    ln = [b - a for a, b in p]
    if ln[n - 2] < 0.4 or (len(p) > n - 1 and ln[n - 2] < ln[n - 1] * 1.2):
        return None
    top = sorted(p[:n - 1])
    return list(zip([start] + [b for _, b in top], [a for a, _ in top] + [end]))


def trim(x):
    """Bo'lak boshidagi va oxiridagi jimlikni kesadi, chetlarini 8 ms silliqlaydi."""
    hop = SR // 100
    n = len(x) // hop
    if n < 3:
        return x
    e = np.sqrt((x[:n * hop].reshape(n, hop).astype(np.float32) ** 2).mean(axis=1))
    on = np.flatnonzero(e > max(60.0, float(e.max()) * 0.02))
    if not len(on):
        return x[:0]
    y = x[max(0, on[0] - 3) * hop:min(n, on[-1] + 6) * hop].astype(np.float32)
    f = min(len(y) // 2, int(SR * 0.008))
    ramp = np.linspace(0, 1, f, dtype=np.float32)
    y[:f] *= ramp
    y[len(y) - f:] *= ramp[::-1]
    return y.astype(np.int16)


async def split_lines(s, wav, texts):
    """Bitta personajning yaxlit ovozini gaplarga kesadi. Pauzalar aniq bo'lmasa — Gemini'dan vaqtlarini so'raydi."""
    vs, ve, pauses, _ = await asyncio.to_thread(video.speech_layout, wav)
    n = len(texts)
    segs = split_by_pauses(vs, ve, pauses, n)
    if not segs:
        weights = [video.text_weight(t) for t in texts]
        try:
            mp3 = wav[:-4] + "_a.mp3"
            await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", wav, "-c:a", "libmp3lame", "-b:a", "48k",
                             mp3], timeout=300)
            segs = video.bounds_from_anchors(vs, ve, await gemini.align_voice(D.gem, D.http(), mp3, texts), weights,
                                             pauses)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("dublaj: gaplarni Gemini bilan ajratib bo'lmadi: %r", e)
        if not segs:
            segs = video.sentence_bounds(vs, ve, pauses, weights)
        log.info("dublaj: pauzalar aniq emas edi, %d gap zaxira usulda kesildi", n)
    x = read_wav(wav)
    return [trim(x[max(0, int(a * SR)):int(b * SR)]) for a, b in segs]


def groups(s):
    """Ovoz bo'yicha guruhlar: bitta ovoz = bitta so'rov. [(ovoz, ohang, [gap raqamlari])]"""
    by_id = {c["id"]: c for c in s.chars}
    out = {}
    for i, x in enumerate(s.lines):
        c = by_id[x["c"]]
        g = out.setdefault(c["v"], [c["v"], c["ohang"], []])
        g[2].append(i)
    return list(out.values())


def group_text(s, idx):
    # har gap tinish belgisi bilan tugasin — aks holda ikki gap qo'shilib o'qilishi mumkin
    return PAUSE.join(t if t[-1] in ".!?…" else t + "." for t in (ovoz.prepare(s.lines[i]["uz"]) for i in idx))


def cache_path(s, voice, style, text):
    return os.path.join(s.dir, "v_" + hashlib.sha1(f"{voice}|{style}|{text}".encode()).hexdigest()[:16] + ".wav")


def pending(s):
    return sum(not os.path.exists(cache_path(s, v, st, group_text(s, idx))) for v, st, idx in groups(s))


async def voice_clips(s, st):
    """Hamma gaplarning o'zbekcha ovozi: {gap raqami: int16 massiv}."""
    clips, gs = {}, groups(s)
    for k, (voice, style, idx) in enumerate(gs):
        text = group_text(s, idx)
        wav = cache_path(s, voice, style, text)
        if not os.path.exists(wav):
            await st.set(f"🗣 Personajlar gapiryapti: {k + 1}/{len(gs)} ({voice}, {len(idx)} ta gap)…", force=True)
            raw = []
            parts, _ = await ovoz.synth(D.http(), D.key, text, voice, style, notify=st.soon)
            for j, (data, mime) in enumerate(parts):
                raw.append(ovoz._write_audio(data, mime, wav[:-4] + f"_r{j}"))
            one = raw[0]
            if len(raw) > 1:
                one = await ovoz._join(raw, wav[:-4] + "_j.wav", gap=0.0)
            tmp = wav[:-4] + "_t.wav"
            await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", one, "-af",
                             f"loudnorm=I=-16:TP=-1.5:LRA=11,aresample={SR}", "-ac", "1", "-c:a", "pcm_s16le", tmp],
                            timeout=600)
            os.replace(tmp, wav)
            for f in {one, *raw}:
                if os.path.exists(f):
                    os.remove(f)
        for i, clip in zip(idx, await split_lines(s, wav, [s.lines[i]["uz"] for i in idx])):
            clips[i] = clip
    return clips


def plan_times(lines, durs, total):
    """Har gap qachon boshlanadi va qancha tezlashadi: o'z joyida boshlanadi, keyingi gapga sig'masa tezlashadi,
    baribir sig'masa keyingisi biroz suriladi (gaplar ustma-ust tushmaydi)."""
    out, free = [], 0.0
    for i, x in enumerate(lines):
        at = max(x["a"], free)
        nxt = lines[i + 1]["a"] if i + 1 < len(lines) else total
        room = max(0.3, nxt - at - 0.06)
        speed = min(MAX_SPEED, max(1.0, durs[i] / room))
        out.append((at, speed))
        free = at + durs[i] / speed + 0.06
    return out


async def faster(s, clip, speed, i):
    src, dst = os.path.join(s.dir, f"t{i}.wav"), os.path.join(s.dir, f"t{i}_f.wav")
    write_wav(src, clip)
    await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-af", f"atempo={speed:.3f}", "-ar", str(SR),
                     "-ac", "1", "-c:a", "pcm_s16le", dst], timeout=120)
    y = read_wav(dst)
    os.remove(src)
    os.remove(dst)
    return y


# ---------------------------------------------------------------- tovushni yig'ish

def envelope(ranges, total, ramp=0.12, hop=0.01):
    """0..1 egri chiziq (har 10 ms). O'tishlar oraliqning ICHIDA — chetdagi asl gap sizib chiqmaydi."""
    n = int(total / hop) + 2
    e = np.zeros(n, np.float32)
    t = np.arange(n) * hop
    for a, b in ranges:
        a0 = a if a > 0.05 else -1.0           # video boshida va oxirida musiqa birdan to'liq
        b0 = b if b < total - 0.05 else total + 1.0
        i, j = max(0, int(a / hop)), min(n, int(b / hop) + 2)
        e[i:j] = np.maximum(e[i:j], np.clip(np.minimum(t[i:j] - a0, b0 - t[i:j]) / ramp, 0, 1))
    return e


def _side_rms(pcm, ranges):
    s = n = 0
    for a, b in ranges:
        for i in range(int(a * SR), min(int(b * SR), len(pcm)), SR * 5):
            q = pcm[i:min(i + SR * 5, int(b * SR))].astype(np.float32)
            d = (q[:, 0] - q[:, 1]) * 0.5
            s += float((d ** 2).sum())
            n += len(d)
    return (s / n) ** 0.5 if n else 0.0


def mix(orig_raw, clips, times, keep, under, total, out_raw):
    """Asl ovoz (s16 stereo) + dublaj → out_raw. Xotira tejaladi: 5 soniyalik bo'laklar bilan ishlaydi.
    Qaytaradi: gap ostida musiqa davom ettirildimi."""
    pcm = np.memmap(orig_raw, dtype=np.int16, mode="r").reshape(-1, 2)
    n = int(total * SR)
    dub = np.zeros(n, np.int16)
    spoken = []
    for (at, _), c in zip(times, clips):
        i = int(at * SR)
        c = c[:max(0, n - i)]
        if len(c):
            dub[i:i + len(c)] = c
            spoken.append((at, at + len(c) / SR))
    # Yon kanal: musiqa stereo bo'lsa eshitiladi. Gap paytida u ancha balandlashsa — unda gap ham bor, ishlatmaymiz
    quiet, loud = _side_rms(pcm, keep), _side_rms(pcm, under)
    use_side = loud > 60 and quiet > 60 and loud <= quiet * 1.6
    hop = 0.01
    e_keep = envelope(keep, total)
    e_under = envelope(under, total) if use_side else np.zeros_like(e_keep)
    e_dub = envelope([(a - 0.15, b + 0.3) for a, b in merge(spoken, 0.5)], total, ramp=0.15)
    duck = 1.0 - (1.0 - DUCK) * e_dub
    grid = np.arange(len(e_keep)) * hop
    with open(out_raw, "wb") as f:
        for i in range(0, n, SR * 5):
            m = min(SR * 5, n - i)
            t = (i + np.arange(m)) / SR
            src = np.zeros((m, 2), np.float32)
            q = pcm[i:i + m]
            src[:len(q)] = q
            g = np.interp(t, grid, duck).astype(np.float32)
            y = src * np.interp(t, grid, e_keep).astype(np.float32)[:, None]
            if use_side:
                y += ((src[:, 0] - src[:, 1]) * np.interp(t, grid, e_under).astype(np.float32))[:, None]
            y = y * g[:, None] + dub[i:i + m].astype(np.float32)[:, None]
            f.write(np.clip(y, -32767, 32767).astype(np.int16).tobytes())
    return use_side


async def build(s, st):
    total = s.info["duration"]
    clips = await voice_clips(s, st)
    order = [clips[i] for i in range(len(s.lines))]
    times = plan_times(s.lines, [len(c) / SR for c in order], total)
    if D.heavy.locked():
        await st.set("⏳ Boshqa video yig‘ilyapti — navbat kutilyapti…", force=True)
    async with D.heavy:
        await st.set("🎚 Ovozlar joyiga qo‘yilmoqda…", force=True)
        for i, (_, speed) in enumerate(times):
            if speed > 1.02 and len(order[i]):
                order[i] = await faster(s, order[i], speed, i)
        orig, mixed = os.path.join(s.dir, "orig.raw"), os.path.join(s.dir, "mix.raw")
        out = os.path.join(s.dir, "dublaj.mp4")
        try:
            await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", s.path, "-map", "0:a:0", "-af",
                             "aresample=async=1:first_pts=0", "-ac", "2", "-ar", str(SR), "-f", "s16le", "-t",
                             f"{total:.3f}", orig], timeout=1200)
            keep, under = sound_plan(s.lines, s.music, s.speech, total)
            side = await asyncio.to_thread(mix, orig, order, times, keep, under, total, mixed)
            log.info("dublaj: %d gap, %d ovoz, musiqa %.0fs saqlandi, gap ostida musiqa: %s", len(s.lines),
                     len(groups(s)), sum(b - a for a, b in keep), side)
            await st.set("🎬 Video yig‘ilmoqda…", force=True)
            codec = s.info["codec"]
            if codec in ("h264", "hevc"):
                vc = ["-c:v", "copy"] + (["-tag:v", "hvc1"] if codec == "hevc" else [])
            else:
                vc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-threads", "1", "-pix_fmt", "yuv420p",
                      "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
            await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", s.path, "-f", "s16le", "-ar", str(SR), "-ac",
                             "2", "-i", mixed, "-map", "0:v:0", "-map", "1:a:0", *vc, "-af", "alimiter=limit=0.95:level=0",
                             "-c:a", "aac", "-b:a", "192k", "-t", f"{total:.3f}", "-movflags", "+faststart", out],
                            timeout=7200)
        finally:
            for f in (orig, mixed):
                if os.path.exists(f):
                    os.remove(f)
    return out, bool(keep), side


# ---------------------------------------------------------------- Telegram

def esc(x):
    return html.escape(str(x), quote=False)


def kb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in r]
                                                 for r in rows if r])


def ts(x):
    return f"{int(x) // 60}:{int(x) % 60:02d}"


def panel_text(s):
    rows = []
    for c in s.chars:
        n = sum(x["c"] == c["id"] for x in s.lines)
        rows.append(f"{'👩' if c['jins'] == 'ayol' else '👨'} <b>{esc(c['ism'])}</b>"
                    + (f" ({esc(c['tavsif'])})" if c["tavsif"] else "")
                    + f" — {c['v']}, {esc(ovoz.voice_desc(c['v']))} · {n} ta gap")
    n = pending(s)
    return ("🎭 <b>Personajlar va ovozlari</b>\n" + "\n".join(rows)
            + ("\n\n🎵 Musiqa joylari saqlanadi, qolgan asl ovoz o‘chadi." if s.music
               else "\n\n🔇 Videoda musiqa topilmadi — asl ovoz butunlay o‘chadi.")
            + "\n\n✏️ Gapni tuzatish: raqami bilan yuboring, masalan: <code>3. Yangi gap</code>"
            + (f"\nℹ️ Gemini’ga {n} ta ovoz so‘rovi ketadi (bepul kunlik limit kichik)." if n else ""))


def panel_kb(s):
    b = [(f"🎭 {c['ism'][:18]}: {c['v']}", f"db_c:{c['id']}") for c in s.chars[:20]]
    return kb([("✅ Dublaj qilish", "db_go")], *[b[i:i + 2] for i in range(0, len(b), 2)], [("❌ Bekor", "db_x")])


def voices_kb(s, c):
    items = [(("✅ " if n == c["v"] else "") + f"{n} — {desc.split(',')[0]}", f"db_v:{c['id']}:{n}")
             for n, sex, desc in sorted(ovoz.VOICES, key=lambda v: v[1] != c["jins"])]
    return kb(*[items[i:i + 2] for i in range(0, len(items), 2)], [("⬅️ Orqaga", "db_b")])


async def send_panel(s):
    s.edit = True
    await D.bot.send_message(s.chat_id, panel_text(s), reply_markup=panel_kb(s))


async def send_lines(s):
    names = {c["id"]: c["ism"] for c in s.chars}
    buf = "📝 <b>Tarjima</b>\n"
    for i, x in enumerate(s.lines):
        row = f"\n<b>{i + 1}.</b> {ts(x['a'])} <i>{esc(names[x['c']])}</i>: {esc(x['uz'][:900])}"
        if len(buf) + len(row) > 3800:
            await D.bot.send_message(s.chat_id, buf)
            buf = ""
        buf += row
    await D.bot.send_message(s.chat_id, buf)


def _bg(coro):
    t = asyncio.create_task(coro)
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return t


def drop(uid):
    s = SESS.pop(uid, None)
    if s:
        if s.busy:
            s.task.cancel()
        shutil.rmtree(s.dir, ignore_errors=True)
    return s


def sweep():
    for uid, s in list(SESS.items()):
        if not s.busy and time.time() - s.t > SESS_TTL:
            drop(uid)


async def guarded(s, what, work):
    """Ishni bajaradi: server uxlamasin, xato tushunarli aytilsin, natija bo'lmasa ham sessiya saqlansin."""
    key = f"dub:{s.uid}:{time.time()}"
    D.active.add(key)
    st = D.Status(s.chat_id, (await D.bot.send_message(s.chat_id, "🎙 Dublaj: boshlayapman…")).message_id)
    retry = kb([("🔁 Qayta urinish", "db_go" if s.lines else "db_an")])
    err = None
    try:
        await D.mark_busy(SimpleNamespace(chat_id=s.chat_id), "Dublaj")
        await work(st)
        await st.delete()
    except asyncio.CancelledError:
        await st.delete()
        raise
    except DubError as e:
        await st.set(f"❌ {esc(e)}", force=True)
    except ovoz.TTSError as e:
        log.warning("dublaj ovoz xato: %s %s", e.status, str(e)[:200])
        err = esc(ovoz.friendly(e)) + "\nTarjima va tayyor bo‘lgan ovozlar 6 soatgacha saqlanadi."
    except Exception as e:
        log.exception("dublaj: %s xato", what)
        err = D.gemini_err(e)
    finally:
        D.active.discard(key)
        s.t = time.time()
        await D.clear_busy(s.chat_id)
    if err:
        await st.delete()
        await D.bot.send_message(s.chat_id, f"❌ Dublaj: {err}", reply_markup=retry)


async def analyse(s, st):
    if not s.path:
        await st.set("⬇️ Video yuklab olinmoqda…", force=True)
        s.path = await D.download(s.src, s.dir, st)
    info = await video.video_info(s.path)
    out, _ = await video.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name", "-of", "json",
                              s.path], timeout=180)
    streams = json.loads(out or b"{}").get("streams") or []
    info["codec"] = next((x.get("codec_name") for x in streams if x.get("codec_type") == "video"), None)
    if not info["width"] or not info["codec"]:
        raise DubError("Bu faylda video topilmadi.")
    if not any(x.get("codec_type") == "audio" for x in streams):
        raise DubError("Bu videoda ovoz yo‘q — dublaj qiladigan gap topilmadi.")
    if info["duration"] > MAX_SEC + 1:
        raise DubError(f"Video uzun ({ts(info['duration'])}). Dublaj uchun ko‘pi bilan {ts(MAX_SEC)} — kerakli joyini "
                       "qirqib yuboring.")
    s.info = info
    data = await ask_gemini(s, st)
    s.chars, s.lines, s.music = parse(data or {}, info["duration"])
    if not s.lines:
        raise DubError("Videoda gap topilmadi — dublaj qilinadigan narsa yo‘q.")
    await st.set("🎧 Gapirilgan joylar aniqlanmoqda…", force=True)
    wav = os.path.join(s.dir, "vad.wav")
    async with D.heavy:
        await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", s.path, "-map", "0:a:0", "-af",
                         "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav],
                        timeout=1200)
        r = await video.speech_probs(wav)
    os.remove(wav)
    s.speech = video.speech_segments(r[1], r[0]) if r else []
    snap_starts(s.lines, s.speech)
    s.lines.sort(key=lambda x: x["a"])
    log.info("dublaj tahlil: %.0fs, %d personaj, %d gap, %d musiqa joyi, %d nutq bo'lagi", info["duration"],
             len(s.chars), len(s.lines), len(s.music), len(s.speech))
    await send_lines(s)
    await send_panel(s)


async def make(s, st):
    out, kept, side = await build(s, st)
    await st.set("📤 Yuborilmoqda…", force=True)
    note = "✅ O‘zbekcha dublaj tayyor!"
    if kept and not side:
        note += "\n🎵 Musiqa gap yo‘q joylarda qoldi; gap paytida asl tovush bilan birga o‘chdi."
    holder = SimpleNamespace(dir=s.dir, chat_id=s.chat_id, msg_id=s.src.msg_id)
    await D.send_result(holder, out, s.info["duration"], s.info["width"], s.info["height"], note,
                        [[("🎭 Ovoz yoki gapni o‘zgartirish", "db_p")]], st)


async def begin(m, media):
    uid = m.from_user.id
    name = getattr(media, "file_name", None) or "video.mp4"
    size = media.file_size or 0
    WAIT.pop(uid, None)
    if (getattr(media, "duration", None) or 0) > MAX_SEC + 1:
        return await m.answer(f"Video uzun ({ts(media.duration)}). Dublaj uchun ko‘pi bilan {ts(MAX_SEC)} — kerakli "
                              "joyini qirqib yuboring.")
    if size > D.max_bytes:
        return await m.answer("Fayl juda katta.")
    drop(uid)
    sweep()
    d = os.path.join(D.work_dir, f"dub_{uid}_{int(time.time())}")
    os.makedirs(d, exist_ok=True)
    s = SESS[uid] = Sess(uid, m.chat.id, d, SimpleNamespace(msg_id=m.message_id, file_id=media.file_id, size=size,
                                                            name=name))
    s.task = _bg(guarded(s, "tahlil", lambda st: analyse(s, st)))


def media_of(m):
    if not m:
        return None
    if m.video:
        return m.video
    d = m.document
    if d and ((d.mime_type or "").startswith("video/") or VIDEO_EXT.search(d.file_name or "")):
        return d
    return None


async def cmd_dublaj(m: Message):
    uid = m.from_user.id
    if not D.allowed(uid):
        return await m.answer(f"Bu bot shaxsiy 🙂\nSizning ID: <code>{uid}</code>")
    if not D.key:
        return await m.answer("Gemini kaliti kiritilmagan (Render → GEMINI_API_KEY).")
    media = media_of(m.reply_to_message)
    if media:
        return await begin(m.reply_to_message.model_copy(update={"from_user": m.from_user}), media)
    WAIT[uid] = time.time()
    await m.answer("🎙 <b>O‘zbekcha dublaj</b>\nEndi videoni yuboring "
                   f"({MAX_SEC // 60} daqiqagacha, qaysi tilda bo‘lsa ham).\n\n"
                   "1. Gaplarni o‘zbekchaga o‘girib, avval sizga ko‘rsataman\n"
                   "2. Har personajga jinsi, yoshi va xarakteriga mos ovoz tanlayman\n"
                   "3. Asl gaplar o‘chadi, musiqa joylari qoladi\n\n"
                   "💡 Videoga «dublaj» deb izoh yozib yuborsangiz ham bo‘ladi.\nBekor qilish: /bekor")


async def on_video(m: Message):
    media = media_of(m)
    if not media or not D.key:
        raise SkipHandler()
    await begin(m, media)


async def on_other(m: Message):
    """Boshqa bo'lim buyrug'i bosildi — video kutish va gap tahriri to'xtaydi, buyruq o'z yo'liga ketadi."""
    WAIT.pop(m.from_user.id, None)
    if m.from_user.id in SESS:
        SESS[m.from_user.id].edit = False
    raise SkipHandler()


async def cmd_cancel(m: Message):
    WAIT.pop(m.from_user.id, None)
    drop(m.from_user.id)
    await m.answer("❌ Dublaj bekor qilindi.")


def edits_of(text):
    """«3. Yangi gap» qatorlari → {2: "Yangi gap"}. Birorta qator bunday bo'lmasa — None."""
    out = {}
    for row in (text or "").splitlines():
        if row.strip():
            r = EDIT_RE.match(row)
            if not r:
                return None
            out[int(r.group(1)) - 1] = clean_line(r.group(2))
    return out or None


async def on_edit(m: Message):
    s = SESS[m.from_user.id]
    if s.busy:
        return await m.answer("⏳ Hozir ishlayapman. Tugagach yuboring.")
    done = []
    for i, t in edits_of(m.text).items():
        if 0 <= i < len(s.lines) and re.search(r"\w", t):
            s.lines[i]["uz"] = t
            done.append(i + 1)
    if not done:
        return await m.answer(f"Bunday raqamli gap yo‘q (1–{len(s.lines)}).")
    s.t = time.time()
    await m.answer(f"✅ Tuzatildi: {', '.join(map(str, done))}-gap.", reply_markup=kb([("✅ Dublaj qilish", "db_go")]))


async def on_cb(c: CallbackQuery):
    uid, data = c.from_user.id, c.data
    if not D.allowed(uid):
        return await c.answer()
    s = SESS.get(uid)
    if not s:
        return await c.answer("Bu dublaj eskirgan. /dublaj ni bosib, videoni qaytadan yuboring.", show_alert=True)
    s.t = time.time()

    async def markup(k):
        try:
            await c.message.edit_reply_markup(reply_markup=k)
        except Exception:
            pass

    if data == "db_x":
        drop(uid)
        await c.answer("Bekor qilindi")
        return await markup(None)
    if s.busy:
        return await c.answer("⏳ Hozir ishlayapman, biroz kuting…")
    if data == "db_an":
        await c.answer()
        await markup(None)
        s.task = _bg(guarded(s, "tahlil", lambda st: analyse(s, st)))
        return
    if not s.lines:
        return await c.answer()
    if data == "db_go":
        s.task = _bg(guarded(s, "yig'ish", lambda st: make(s, st)))
        await c.answer("🎙 Boshladim")
        return await markup(None)
    if data == "db_p":
        await c.answer()
        await send_lines(s)
        return await send_panel(s)
    s.edit = True
    if data == "db_b":
        await c.answer()
        return await markup(panel_kb(s))
    p = data.split(":")
    ch = next((x for x in s.chars if len(p) > 1 and str(x["id"]) == p[1]), None)
    if ch and p[0] == "db_c":
        await c.answer()
        return await markup(voices_kb(s, ch))
    if ch and p[0] == "db_v" and len(p) == 3 and p[2] in ovoz.VOICE_NAMES:
        ch["v"] = p[2]
        await c.answer(f"✅ {ch['ism'][:40]}: {p[2]}")
        try:
            return await c.message.edit_text(panel_text(s), reply_markup=panel_kb(s))
        except Exception:
            return await markup(panel_kb(s))
    await c.answer()


def setup(**deps):
    """bot.py dan chaqiriladi — handlerlarni dp ga BIRINCHI bo'lib qo'shadi."""
    global D
    D = SimpleNamespace(**deps)
    dp = D.dp

    async def waiting(m: Message):
        uid = m.from_user.id
        return D.allowed(uid) and time.time() - WAIT.get(uid, 0) < WAIT_SEC

    async def captioned(m: Message):
        return D.allowed(m.from_user.id) and bool(CAPTION_RE.match(m.caption or ""))

    async def engaged(m: Message):
        s = SESS.get(m.from_user.id)
        return bool(await waiting(m) or (s and (s.edit or s.busy)))

    async def editing(m: Message):
        s = SESS.get(m.from_user.id)
        return bool(s and s.edit and s.lines and edits_of(m.text))

    dp.message.register(cmd_dublaj, Command("dublaj", "dublyaj"))
    dp.message.register(cmd_cancel, Command("bekor"), engaged)
    dp.message.register(on_other, Command("manga", "4k", "sifat", "ovozla", "tts"))
    dp.message.register(on_video, F.video | F.document, captioned)
    dp.message.register(on_video, F.video | F.document, waiting)
    dp.message.register(on_other, F.video | F.document | F.photo)
    dp.message.register(on_edit, F.text, ~F.text.startswith("/"), editing)
    dp.callback_query.register(on_cb, F.data.startswith("db_"))
