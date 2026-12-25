"""Musiqa kutubxonasi.
Qo'shiqlarning o'zi Telegram'da turadi (file_id), ro'yxat esa bot chatidagi qadalgan (pin) «musiqalar.json»
faylida saqlanadi — shuning uchun server qayta ishga tushsa ham hech narsa yo'qolmaydi.

Qadalgan xabar «adashib» qolsa (foydalanuvchi boshqa xabarni qadasa, ro'yxatni pindan olsa yoki Telegram bir
lahza javob bermasa), bot avval bo'sh ro'yxat bilan ishlab, eski qo'shiqlarni «yo'qotib» qo'yardi. Endi:
- o'qishda xato bo'lsa — bo'sh ro'yxat saqlanmaydi (eskisining ustiga yozilmaydi), keyinroq yana o'qiladi;
- qadalgan ro'yxat topilmasa yoki u hali «tiklangan» belgisiz bo'lsa — bot chat tarixidan (MTProto) barcha
  «musiqalar.json» nusxalarini topib, qo'shiqlarni birlashtiradi va yagona ro'yxatni qayta qadaydi."""
import asyncio
import json
import logging
import os
import random
import time
import wave

import numpy as np
from aiogram.types import BufferedInputFile, InputMediaDocument

import gemini
import video

log = logging.getLogger("music")

LIB_FILE = "musiqalar.json"
LIB_CAPTION = ("🎵 Musiqalar ro‘yxati — bot har videoga shu yerdan mos qo‘shiq tanlaydi.\n"
               "Bu xabarni o‘chirmang va pindan olmang. /musiqa — ro‘yxatni ko‘rish.")
TARGET_RMS = float(os.environ.get("MUSIC_RMS_DB", "-21"))  # ovoz ostidagi musiqa balandligi (dBFS)
REC = 2              # «tiklangan» belgisi: shu belgili ro'yxatga undan eski nusxalar qo'shib bo'lingan
SCAN_MAX = int(os.environ.get("MUSIC_SCAN_MAX", "20000"))   # tiklashda nechta oxirgi xabar ko'rib chiqiladi
SCAN_MARGIN = 400    # eng oxirgi ma'lum xabardan yuqoriga ham shuncha raqam qaraladi
DELETED_KEEP = 1000  # o'chirilgan qo'shiqlar ro'yxati (tiklashda qaytib qolmasligi uchun)
SETTINGS = ("off", "uzunlik", "voice", "job", "recent", "last", "kod_uslub", "manga_burchak", "pullik_msg", "tts", "tts_p", "uz_v")   # kod_uslub — videodagi kod uslubi navbati

_cache: dict[int, dict] = {}      # chat_id -> {"lib", "msg_id", "anchor", "need_scan", "old", "scan_fail"}
_locks: dict[int, asyncio.Lock] = {}
_save_tasks: dict[int, asyncio.Task] = {}
_recovering: dict[int, asyncio.Task] = {}
_last_seen: dict[int, int] = {}   # chat_id -> eng oxirgi ko'rilgan xabar raqami (tiklashda qidiruv boshi)
_big = None                       # tgdl.BigFiles (MTProto) — chat tarixidan eski ro'yxatlarni topish uchun

MOOD_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "kayfiyat": {"type": "STRING"},
        "janr": {"type": "STRING"},
        "temp": {"type": "STRING"},
        "mos": {"type": "ARRAY", "items": {"type": "STRING", "enum": gemini.GENRES}},
        "eng_qiziq": {"type": "STRING"},
    },
    "required": ["kayfiyat", "janr", "temp", "mos", "eng_qiziq"],
}
PICK_SCHEMA = {
    "type": "OBJECT",
    "properties": {"tanlov": {"type": "INTEGER"}, "sabab": {"type": "STRING"}},
    "required": ["tanlov"],
}

MOOD_PROMPT = (
    "This music track will be used as quiet background music under the narration of Uzbek Instagram movie-recap "
    "videos. Describe it briefly in Uzbek (Latin script):\n"
    "- \"kayfiyat\": 2–4 words for the mood (e.g. qorqinchli, sirli, g‘amgin, dramatik, epik, tarang, quvnoq, "
    "romantik, sokin);\n"
    "- \"janr\": music genre in 1–3 words;\n"
    "- \"temp\": sekin, o‘rta or tez;\n"
    "- \"mos\": 1–4 movie genres whose videos this track fits best, from the list: ujas (horror), triller "
    "(thriller), drama, jangari (action), fantastika (sci-fi/fantasy), komediya (comedy), romantik (romance), detektiv "
    "(crime/mystery), sarguzasht (adventure), multfilm (animation/family), tarixiy (historical/war). Be strict: "
    "a scary dark track is ujas/triller, not komediya;\n"
    "- \"eng_qiziq\": the timestamp (M:SS from the start of this file) where the most memorable, catchy or powerful "
    "part begins — the chorus, the drop or the climax."
)


def _lock(chat_id):
    if chat_id not in _locks:
        _locks[chat_id] = asyncio.Lock()
    return _locks[chat_id]


def set_big(big):
    """bot.py MTProto mijozini beradi (API_ID/API_HASH bo'lsa) — usiz eski ro'yxatlarni qidirib bo'lmaydi."""
    global _big
    _big = big


def seen(chat_id, msg_id):
    """Har kelgan xabar raqami: tiklashda chat tarixini shu joydan pastga qarab ko'rib chiqamiz."""
    if chat_id and msg_id and msg_id > _last_seen.get(chat_id, 0):
        _last_seen[chat_id] = msg_id


def empty_lib():
    return {"v": 1, "songs": [], "off": False, "last": None}


async def _retry(make, tries=3):
    """Telegram so'rovini bir necha marta urinib ko'radi (tarmoq bir lahza uzilsa)."""
    for i in range(tries):
        try:
            return await make()
        except Exception:
            if i == tries - 1:
                raise
            await asyncio.sleep((1, 3, 6)[min(i, 2)])


def _anchor(lib):
    """Ro'yxat ichidagi eng katta xabar raqami (kino, qo'shiq) — tiklashda qidiruv boshini topishga yordam."""
    ids = [int((lib.get("job") or {}).get("msg_id") or 0)]
    ids += [int(s.get("msg_id") or 0) for s in lib.get("songs") or []]
    return max(ids)


async def _read_pinned(bot, chat_id, workdir):
    """Qadalgan xabar ro'yxat bo'lsa — uni o'qiydi. Qaytaradi (ro'yxat | None, uning xabar raqami, qadalgan raqam).
    Tarmoq xatosi bo'lsa — istisno chiqaradi (shunda bo'sh ro'yxat saqlanmaydi)."""
    chat = await _retry(lambda: bot.get_chat(chat_id))
    pm = getattr(chat, "pinned_message", None)
    pinned_id = pm.message_id if pm else None
    if not (pm and pm.document and pm.document.file_name == LIB_FILE):
        return None, None, pinned_id
    os.makedirs(workdir, exist_ok=True)
    path = os.path.join(workdir, f"lib_{chat_id}.json")
    await _retry(lambda: bot.download(pm.document.file_id, destination=path, timeout=60))
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    lib = empty_lib()
    if isinstance(data, dict):
        lib.update(data)
    return lib, pm.message_id, pinned_id


async def load(bot, chat_id, workdir):
    """Ro'yxatni (bir marta) chatdagi qadalgan fayldan o'qiydi. O'qib bo'lmasa — vaqtinchalik bo'sh ro'yxat
    («_tmp»): u saqlanmaydi va keyingi chaqiruvda yana o'qishga uriniladi. Kerak bo'lsa — fonda tiklash boshlanadi."""
    async with _lock(chat_id):
        c = _cache.get(chat_id)
        if c is None:
            try:
                lib, mid, pinned_id = await _read_pinned(bot, chat_id, workdir)
            except Exception as e:
                log.warning("ro'yxatni o'qib bo'lmadi, keyinroq yana urinaman: %r", e)
                return {**empty_lib(), "_tmp": True}
            c = {"lib": lib or empty_lib(), "msg_id": mid, "anchor": max(pinned_id or 0, _anchor(lib or {})),
                 "need_scan": (lib or {}).get("rec") != REC, "old": [], "scan_fail": 0.0}
            _cache[chat_id] = c
            log.info("ro'yxat o'qildi: %d ta qo'shiq (qadalgan ro'yxat: %s, tiklash kerak: %s)",
                     len(c["lib"].get("songs") or []), "bor" if mid else "yo'q", "ha" if c["need_scan"] else "yo'q")
        if c["need_scan"]:
            _start_recover(bot, chat_id)
        return c["lib"]


def recovering(chat_id):
    t = _recovering.get(chat_id)
    return bool(t and not t.done())


async def wait_ready(chat_id, timeout=900):
    """Ro'yxat fonda tiklanayotgan bo'lsa — tugashini kutadi (qo'shiq tanlashdan oldin)."""
    t = _recovering.get(chat_id)
    if t and not t.done():
        try:
            await asyncio.wait_for(asyncio.shield(t), timeout)
        except Exception as e:
            log.warning("ro'yxat tiklanishini kutib bo'lmadi: %r", e)


def _start_recover(bot, chat_id):
    c = _cache.get(chat_id)
    if not c or recovering(chat_id):
        return
    if _big is None:            # MTProto yo'q — qidirib bo'lmaydi, qadalganining o'zi bilan ishlaymiz
        c["need_scan"] = False
        return
    top = max(_last_seen.get(chat_id, 0), c.get("anchor") or 0, c.get("msg_id") or 0)
    if not top or time.time() - c["scan_fail"] < 600:
        return                  # qidiruv boshi hali noma'lum yoki yaqinda xato bo'ldi — keyingi safar
    _recovering[chat_id] = asyncio.create_task(_recover(bot, chat_id, top + SCAN_MARGIN))


async def scan_libs(client, chat_id, top, limit=SCAN_MAX):
    """Bot chatidagi xabarlarni (yangisidan eskisiga, 100 tadan) ko'rib, bot yuborgan barcha «musiqalar.json»
    nusxalarini topadi: [(xabar raqami, ro'yxat), ...], eng yangisi birinchi. «Tiklangan» (REC) belgili nusxaga
    yetganda to'xtaydi — undan eskilari unga qo'shib bo'lingan."""
    found, hi, lo = [], top, max(1, top - limit)
    t0, step = time.time(), 0
    while hi >= lo:
        ids = list(range(hi, max(lo, hi - 99) - 1, -1))
        for attempt in range(4):
            try:
                msgs = await client.get_messages(None, ids=ids)
                break
            except Exception as e:      # FloodWaitError: Telegram «biroz kuting» desa — kutib, davom etamiz
                wait = getattr(e, "seconds", None)
                if wait is None or wait > 600 or attempt == 3:
                    raise
                log.info("ro'yxat qidiruvi: Telegram %ss kutishni so'radi", wait)
                await asyncio.sleep(wait + 1)
        if step:
            await asyncio.sleep(0.2)
        for m in msgs or []:
            if not m or not getattr(m, "out", False) or getattr(m, "chat_id", None) != chat_id:
                continue
            f = getattr(m, "file", None)
            if not (getattr(m, "document", None) and f and f.name == LIB_FILE):
                continue
            try:
                raw = await client.download_media(m, file=bytes)
                lib = json.loads(raw.decode("utf-8"))
            except Exception as e:
                log.warning("ro'yxat nusxasini o'qib bo'lmadi (xabar %s): %r", m.id, e)
                continue
            if not isinstance(lib, dict):
                continue
            found.append((m.id, lib))
            log.info("ro'yxat nusxasi topildi: xabar %s, %d ta qo'shiq", m.id, len(lib.get("songs") or []))
            if lib.get("rec") == REC:
                return found
        hi = ids[-1] - 1
        step += 1
        if step % 10 == 0:
            log.info("ro'yxat qidirilmoqda: %d-xabargacha keldim (%.0fs)", hi, time.time() - t0)
    log.info("ro'yxat qidiruvi tugadi: %d–%d, %d ta nusxa, %.0fs", lo, top, len(found), time.time() - t0)
    return found


def merge_libs(libs, music_on=False):
    """Bir nechta ro'yxat nusxasini bittaga birlashtiradi (libs — muhimi/yangisi birinchi):
    qo'shiqlar takrorsiz qo'shiladi (bir xil qo'shiqning eng yangi yozuvi olinadi, eski tartib saqlanadi),
    o'chirilganlar qaytmaydi, sozlamalar eng yangi nusxadan olinadi."""
    libs = [x for x in libs if isinstance(x, dict)]
    deleted = []
    for lib in libs:
        for sid in lib.get("deleted") or []:
            if sid not in deleted:
                deleted.append(sid)
    gone = set(deleted)
    latest = {}
    for lib in libs:                       # yangisidan: har qo'shiqning eng yangi yozuvi
        for s in lib.get("songs") or []:
            if isinstance(s, dict) and s.get("id") and s["id"] not in gone:
                latest.setdefault(s["id"], s)
    order = []
    for lib in reversed(libs):             # eskisidan: qo'shilish tartibi
        for s in lib.get("songs") or []:
            sid = s.get("id") if isinstance(s, dict) else None
            if sid in latest and sid not in order:
                order.append(sid)
    out = empty_lib()
    for k in SETTINGS:
        for lib in libs:
            if lib.get(k) not in (None, [], {}):
                out[k] = lib[k]
                break
    out["songs"] = [latest[sid] for sid in order]
    out["recent"] = [x for x in out.get("recent") or [] if x in latest]
    if out.get("last") not in latest:
        out["last"] = None
    out["deleted"] = deleted[-DELETED_KEEP:]
    if music_on:
        out["off"] = False
    return out


async def _recover(bot, chat_id, top):
    """Fonda: chat tarixidan eski ro'yxatlarni topib, joriy ro'yxat bilan birlashtiradi va qayta qadaydi."""
    try:
        client = await _big.client()
        found = await scan_libs(client, chat_id, top)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("eski ro'yxatlarni qidirib bo'lmadi: %r", e)
        c = _cache.get(chat_id)
        if c:
            c["scan_fail"] = time.time()
        return
    notice = None
    async with _lock(chat_id):
        c = _cache.get(chat_id)
        if not c:
            return
        lib = c["lib"]
        before, was_off = len(lib.get("songs") or []), bool(lib.get("off"))
        mid = c["msg_id"]
        ordered = sorted(found, key=lambda x: -x[0])
        libs = [x for i, x in ordered if i != mid]
        if mid:   # qadalgan nusxaning o'rniga xotiradagi (yangiroq) holati
            pos = sum(1 for i, _ in ordered if i > mid)
            libs.insert(pos, lib)
        else:     # qadalgan ro'yxat yo'q edi — shu ishga tushishda yaratilgan ro'yxat eng yangisi
            libs.insert(0, lib)
        had_rec = any(x.get("rec") == REC for _, x in found)
        merged = merge_libs(libs, music_on=not had_rec)
        merged["rec"] = REC
        lib.clear()
        lib.update(merged)
        c["need_scan"] = False
        c["old"] = [i for i, _ in found if i != mid]
        after = len(lib.get("songs") or [])
        log.info("ro'yxat tiklandi: %d → %d ta qo'shiq (%d ta nusxadan), musiqa %s",
                 before, after, len(found), "o'chiq" if lib.get("off") else "yoqilgan")
        if after > before:
            notice = (f"🎵 Qo‘shiqlar ro‘yxati tiklandi: jami <b>{after}</b> ta qo‘shiq ({after - before} tasi "
                      f"qaytarildi). Endi har videoga mos qo‘shiq qo‘shiladi.\n/musiqa — ro‘yxat")
        elif was_off and not lib.get("off"):
            notice = "🎵 Musiqa yoqildi — endi har videoga mos qo‘shiq qo‘shiladi. /musiqa — ro‘yxat"
    if after or mid:   # «tiklangan» belgisi ham saqlansin — keyingi ishga tushishda qayta qidirilmaydi
        save_soon(bot, chat_id, delay=0.5)
    if notice:
        try:
            await bot.send_message(chat_id, notice, disable_notification=True)
        except Exception as e:
            log.warning("tiklash xabari yuborilmadi: %r", e)


async def _save_now(bot, chat_id):
    c = _cache.get(chat_id)
    if not c:
        return
    payload = {k: v for k, v in c["lib"].items() if not str(k).startswith("_")}
    data = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
    doc = BufferedInputFile(data, filename=LIB_FILE)
    saved = False
    if c["msg_id"]:
        try:
            await bot.edit_message_media(media=InputMediaDocument(media=doc, caption=LIB_CAPTION),
                                         chat_id=chat_id, message_id=c["msg_id"])
            saved = True
        except Exception as e:
            if "not modified" in str(e).lower():
                saved = True
            else:
                log.warning("ro'yxatni yangilab bo'lmadi, yangisini yuboraman: %r", e)
    if not saved:
        m = await bot.send_document(chat_id, BufferedInputFile(data, filename=LIB_FILE), caption=LIB_CAPTION,
                                    disable_notification=True)
        if c["msg_id"]:
            c.setdefault("old", []).append(c["msg_id"])
        c["msg_id"] = m.message_id
        try:
            await bot.pin_chat_message(chat_id=chat_id, message_id=m.message_id, disable_notification=True)
        except Exception as e:
            log.warning("pin bo'lmadi: %r", e)
    # eski nusxalar pindan olinadi — shunda faqat bitta (to'liq) ro'yxat qadalgan bo'ladi
    for old in c.get("old") or []:
        if old != c["msg_id"]:
            try:
                await bot.unpin_chat_message(chat_id=chat_id, message_id=old)
            except Exception as e:
                log.info("eski ro'yxat pindan olinmadi (%s): %r", old, e)
    c["old"] = []


async def save_now(bot, chat_id):
    """Ro'yxatni darhol saqlaydi (server to'xtatilayotganda — kechiktirilgan saqlashni kutib bo'lmaydi)."""
    _save_due.pop(chat_id, None)
    async with _lock(chat_id):
        await _save_now(bot, chat_id)


_save_due: dict[int, float] = {}


def save_soon(bot, chat_id, delay=2.0):
    """Ketma-ket o'zgarishlarni bitta saqlashga yig'adi (masalan, 10 ta qo'shiq birdan yuborilsa).
    Saqlash yarmida to'xtatilmaydi; xato bo'lsa — biroz kutib yana uriniladi (o'zgarish yo'qolmasin)."""
    _save_due[chat_id] = time.time() + delay
    t = _save_tasks.get(chat_id)
    if t and not t.done():
        return
    _save_tasks[chat_id] = asyncio.create_task(_saver(bot, chat_id))


async def _saver(bot, chat_id):
    fails = 0
    while chat_id in _save_due:
        wait = _save_due[chat_id] - time.time()
        if wait > 0:
            await asyncio.sleep(min(wait, 30))
            continue
        _save_due.pop(chat_id, None)
        try:
            async with _lock(chat_id):
                await _save_now(bot, chat_id)
            fails = 0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            fails += 1
            log.warning("saqlash xato (%d-marta): %r", fails, e)
            if fails < 6 and chat_id not in _save_due:
                _save_due[chat_id] = time.time() + 15 * fails


def find(lib, song_id):
    return next((s for s in lib.get("songs", []) if s.get("id") == song_id), None)


def forget_song(lib, song_id):
    """Qo'shiqni ro'yxatdan o'chiradi va «o'chirilgan» deb belgilaydi (tiklashda qaytib qolmasin)."""
    song = find(lib, song_id)
    if song:
        lib["songs"].remove(song)
    lib["recent"] = [x for x in lib.get("recent") or [] if x != song_id]
    gone = lib.setdefault("deleted", [])
    if song_id not in gone:
        gone.append(song_id)
        del gone[:-DELETED_KEEP]
    return song


def undelete(lib, song_id):
    """O'chirilgan qo'shiq qayta yuborilsa — «o'chirilgan» belgisini olib tashlaydi."""
    if song_id in (lib.get("deleted") or []):
        lib["deleted"].remove(song_id)


def describe(s):
    bits = [s.get("kayfiyat") or "", s.get("janr") or "", s.get("temp") or ""]
    mos = ", ".join(s.get("mos") or [])
    t = "; ".join(b for b in bits if b)
    return t + (f"; mos: {mos}" if mos else "")


# ---------------- Qo'shiqni tahlil qilish ----------------

def _wav_stats(wav_path):
    """Qo'shiq davomiyligi, o'rtacha balandligi va «asosiy qismi» boshlanadigan joy (jim kirishni o'tkazib)."""
    with wave.open(wav_path) as w:
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    dur = len(x) / sr
    hop = sr // 2
    n = len(x) // hop
    if n < 8:
        return dur, -20.0, 0.0, 0.0
    r = np.sqrt((x[: n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-12)
    rms_db = float(10 * np.log10(np.mean(r ** 2) + 1e-12))
    med = float(np.median(r))
    smooth = np.convolve(r, np.ones(4) / 4, mode="same")
    above = np.flatnonzero(smooth >= 0.6 * med)
    start = float(above[0] * 0.5) if len(above) else 0.0
    start = min(start, 30.0, dur * 0.3)
    # «eng qiziq joy»: 10 soniyalik eng baland (jo'shqin) bo'lak — odatda naqarot yoki drop —
    # va uning boshlanish nuqtasi (ovoz keskin ko'tariladigan joy)
    win = min(20, n)
    e = r ** 2
    csum = np.concatenate([[0.0], np.cumsum(e)])
    means = (csum[win:] - csum[:-win]) / win
    if len(means):
        k = int(np.argmax(means))
        seg = smooth[max(0, k - 6): k + win]
        rise = np.flatnonzero(seg >= 0.8 * float(seg.max()))
        best = (max(0, k - 6) + (int(rise[0]) if len(rise) else 6)) * 0.5
    else:
        best = start
    return dur, rms_db, round(start, 1), round(float(best), 1)


async def analyse(gem, http, path, workdir, key):
    """Qo'shiqning balandligini o'lchaydi va Gemini'dan kayfiyatini so'raydi (Gemini band bo'lsa ham qo'shiq saqlanadi)."""
    wav = os.path.join(workdir, f"m_{key}.wav")
    await video.voice_to_wav(path, wav)
    dur, rms_db, start, best = _wav_stats(wav)
    info = {"dur": round(dur, 1), "rms": round(rms_db, 1), "start": start, "best": best}
    clip = os.path.join(workdir, f"m_{key}.mp3")
    try:
        if gem is None:
            raise RuntimeError("Gemini ulanmagan")
        await video.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-t", "360", "-i", wav,
                         "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "32k", clip], timeout=300)
        up = await gem.upload(http, clip, "audio/mpeg")
        try:
            parts = [{"file_data": {"mime_type": up.get("mimeType") or "audio/mpeg", "file_uri": up["uri"]}},
                     {"text": MOOD_PROMPT}]
            data = await gem.generate_json(http, parts, MOOD_SCHEMA, temperature=0.2, timeout=180, max_wait=120, light=True)
        finally:
            await gem.delete(http, up.get("name"))
        info.update({
            "kayfiyat": str(data.get("kayfiyat") or "")[:60],
            "janr": str(data.get("janr") or "")[:40],
            "temp": str(data.get("temp") or "")[:12],
            "mos": clean_genres(data.get("mos"), limit=4),
        })
        t = gemini.parse_ts(data.get("eng_qiziq"))
        if t is not None and 3 <= t <= max(3.0, dur - 15):
            info["best"] = round(float(t), 1)
    except Exception as e:
        log.warning("musiqa kayfiyati aniqlanmadi: %r", e)
    finally:
        for p in (wav, clip):
            try:
                os.remove(p)
            except OSError:
                pass
    return info


# ---------------- Janrga mos va takrorlanmaydigan tanlash ----------------
# Har video uchun: 1) kino janriga mos qo'shiqlar guruhi (kamida 4 ta, mos kam bo'lsa — eng yaqin janrlilar ham);
# 2) oxirgi videolarda ishlatilganlar chiqarib tashlanadi; 3) qolganlardan eng uzoq vaqt ishlatilmagan 3 tasi;
# 4) shulardan Gemini kayfiyatga eng mosini tanlaydi (javob bermasa — eng uzoq ishlatilmagani).
# Shu tufayli bitta qo'shiq ketma-ket videolarda takrorlanmaydi, hamma qo'shiqlar navbat bilan ishlatiladi.

_SYN = {  # qo'shiq «mos» yozuvlaridagi turli nomlarni lug'atdagi janrga keltirish
    "ujas": ("ujas", "qo‘rqinch", "qorqinch", "horror", "dahshat", "vahim"),
    "triller": ("triller", "thriller", "tarang", "suspense", "psixolog"),
    "drama": ("drama", "melodram", "hayotiy", "g‘amgin"),
    "jangari": ("jangari", "action", "boevik", "jang", "urush"),
    "fantastika": ("fantast", "sci-fi", "ilmiy", "fantasy", "sehr"),
    "komediya": ("komed", "kulgili", "comedy", "hazil"),
    "romantik": ("romant", "sevgi", "muhabbat", "love"),
    "detektiv": ("detektiv", "jinoyat", "crime", "mystery", "tergov"),
    "sarguzasht": ("sarguzasht", "adventure", "sayohat"),
    "multfilm": ("multfilm", "multik", "animat", "cartoon", "oilaviy", "bolalar"),
    "tarixiy": ("tarixiy", "historic", "urush"),
}
RELATED = {  # mos qo'shiq kam bo'lsa — yaqin janrlisi ham bo'ladi
    "ujas": ("triller", "detektiv"),
    "triller": ("ujas", "detektiv", "jangari"),
    "detektiv": ("triller", "drama"),
    "jangari": ("sarguzasht", "fantastika", "triller"),
    "sarguzasht": ("jangari", "fantastika", "multfilm"),
    "fantastika": ("sarguzasht", "jangari", "triller"),
    "drama": ("romantik", "tarixiy", "detektiv"),
    "romantik": ("drama", "komediya"),
    "komediya": ("multfilm", "romantik", "sarguzasht"),
    "multfilm": ("komediya", "sarguzasht", "fantastika"),
    "tarixiy": ("drama", "jangari"),
}
UNKNOWN = 0.25      # janri aniqlanmagan qo'shiq: aniq mos kelmaydiganidan biroz yuqori
POOL = 3            # Gemini shuncha qo'shiq orasidan tanlaydi
RECENT_KEEP = 12


def _norm(t):
    t = str(t or "").lower()
    for ch in "ʻ’'`ʼ":
        t = t.replace(ch, "‘")
    return t


def clean_genres(items, limit=3):
    """Har xil yozilgan janr nomlarini lug'atdagi nomlarga keltiradi (takrorsiz, tartib saqlanadi)."""
    out = []
    if isinstance(items, str):
        items = items.replace(",", " ").split()
    for t in items or []:
        n = _norm(t)
        for g in gemini.GENRES:
            if g == n or any(k in n for k in _SYN[g]):
                if g not in out:
                    out.append(g)
    return out[:limit]


def song_genres(song):
    return clean_genres(song.get("mos"), limit=6)


def _mood_words(t):
    return {w[:6] for w in "".join(c if c.isalpha() or c == "‘" else " " for c in _norm(t)).split() if len(w) >= 4}


def genre_score(song, genres, mood=""):
    """Qo'shiq kino janriga qanchalik mos (katta — yaxshi). Qo'shiq janri noma'lum bo'lsa — None."""
    sg = song_genres(song)
    if not sg or not genres:
        return None
    score = 0.0
    for i, g in enumerate(genres[:3]):
        w = (3.0, 2.0, 1.0)[i]
        if g in sg:
            score += w
        elif any(r in sg for r in RELATED.get(g, ())):
            score += w * 0.4
    if mood:
        score += 0.5 * min(2, len(_mood_words(mood) & _mood_words(song.get("kayfiyat"))))
    return score


def recent_window(n):
    """Nechta oxirgi videoda ishlatilgan qo'shiq qayta olinmaydi (qo'shiqlar soniga qarab)."""
    return 0 if n <= 1 else min(6, max(1, n // 2))


def _recent(lib):
    """Oxirgi ishlatilgan qo'shiqlar (yangisi birinchi). Eski ro'yxatlarda bu tarix yo'q — birinchi marta
    eng ko'p ishlatilganlaridan tuziladi, shunda avval haddan tashqari ko'p qo'yilgan qo'shiqlar dam oladi."""
    if "recent" not in lib:
        songs = lib.get("songs") or []
        busy = [x["id"] for x in sorted(songs, key=lambda x: -int(x.get("used", 0))) if int(x.get("used", 0)) > 0]
        last = [lib["last"]] if lib.get("last") else []
        lib["recent"] = list(dict.fromkeys(last + busy))[:RECENT_KEEP]
    return lib["recent"]


def candidates(lib, genres=None, mood="", exclude=(), size=POOL):
    """Videoga qo'yish mumkin bo'lgan qo'shiqlar, eng yaxshisi birinchi:
    1) janrga eng mos guruh (eng yuqori balldan 1 tagacha past) — yaqinda ishlatilmaganlari, eng uzoq vaqt
       ishlatilmagani birinchi;
    2) ular hammasi yaqinda ishlatilgan bo'lsa — yaqin janrdagi qo'shiqlar (komediyaga qo'rqinchli kabi umuman
       mos kelmaydiganlari va janri hali aniqlanmaganlari olinmaydi);
    3) ular ham bo'lmasa — mos qo'shiqlardan eng uzoq vaqt oldin ishlatilgani (takror, lekin imkon qadar kech)."""
    songs = [s for s in lib.get("songs", []) if s.get("id") not in exclude]
    if not songs:
        return []

    def sc(s):
        v = genre_score(s, genres, mood)
        return UNKNOWN if v is None else v

    if genres:
        best = max(sc(s) for s in songs)
        tier0 = [s for s in songs if sc(s) >= best - 1.0]
        tier1 = [s for s in songs if s not in tier0 and sc(s) > UNKNOWN]   # faqat yaqin janrlilar
    else:
        tier0, tier1 = songs, []
    recent = _recent(lib)
    blocked = set(recent[:recent_window(len(lib.get("songs") or []))])
    lru = lambda s: (int(s.get("t", 0)), int(s.get("used", 0)), random.random())  # noqa: E731
    fresh = sorted((s for s in tier0 if s.get("id") not in blocked), key=lru)
    if not fresh:
        fresh = sorted((s for s in tier1 if s.get("id") not in blocked), key=lambda s: (-round(sc(s)), *lru(s)))
    if not fresh:
        pos = {sid: i for i, sid in enumerate(recent)}
        fresh = [max(tier0 + tier1, key=lambda s: (pos.get(s.get("id"), len(recent)), -int(s.get("t", 0))))]
    return fresh[:size]


def record_use(lib, song):
    """Qo'shiq videoga qo'yildi: hisoblagich, vaqt va oxirgi ishlatilganlar ro'yxati."""
    song["used"] = int(song.get("used", 0)) + 1
    song["t"] = int(time.time())
    lib["last"] = song.get("id")
    lib["recent"] = ([song.get("id")] + [x for x in _recent(lib) if x != song.get("id")])[:RECENT_KEEP]


async def pick(gem, http, lib, title, script_text, exclude=None, genres=None, mood=""):
    """Videoga qo'shiq tanlaydi: janrga mos, yaqinda ishlatilmaganlar orasidan Gemini kayfiyatga eng mosini oladi."""
    pool = candidates(lib, genres, mood, exclude=(exclude,) if exclude else ())
    if len(pool) <= 1:
        return pool[0] if pool else None
    try:
        if gem is None:
            raise RuntimeError("Gemini ulanmagan")
        opts = "\n".join(f"{i + 1}) {s['name']} — {describe(s) or 'tavsif yo‘q'}" for i, s in enumerate(pool))
        prompt = (f"Movie: «{title}».\n"
                  + (f"Genre of the movie: {', '.join(genres)}.\n" if genres else "")
                  + (f"Mood the music should have: {mood}.\n" if mood else "")
                  + f"Narration of the Uzbek video:\n{(script_text or '')[:4000]}\n\n"
                  f"Background music options:\n{opts}\n\n"
                  "Choose the option that best fits the GENRE and mood of this video: scary, dark or tense music for "
                  "horror and thrillers, energetic or epic for action and adventure, sad or warm for drama, romantic "
                  "for romance, light and playful for comedy and animation. "
                  "Answer with \"tanlov\" (the option number) and a short Uzbek \"sabab\".")
        data = await gem.generate_json(http, [{"text": prompt}], PICK_SCHEMA, temperature=0.3, timeout=90, light=True,
                                       max_wait=30)
        k = int(data.get("tanlov") or 0) - 1
        if 0 <= k < len(pool):
            return pool[k]
    except Exception as e:
        log.warning("musiqa Gemini bilan tanlanmadi, eng mosi olinadi: %r", e)
    return pool[0]


def next_match(lib, genres, mood, tried):
    """«Boshqa qo'shiq»: shu video uchun hali sinalmagan, janrga mos, eng uzoq vaqt ishlatilmagan qo'shiq."""
    pool = candidates(lib, genres, mood, exclude=set(tried or ()), size=1)
    return pool[0] if pool else None


async def detect_genre(gem, http, title, text):
    """Hikoya janri va qo'shiq kayfiyati (Gemini). Qaytaradi (janrlar, kayfiyat); aniqlab bo'lmasa ([], "")."""
    if gem is None or not (text or "").strip():
        return [], ""
    try:
        genres, mood = await gem.detect_genre(http, title, text)
        return clean_genres(genres), mood
    except Exception as e:
        log.warning("janr aniqlanmadi: %r", e)
        return [], ""


def short_desc(song):
    """Qo'shiqning qisqa tavsifi: kayfiyati (bo'lmasa — mos janrlari)."""
    return (song.get("kayfiyat") or ", ".join(song_genres(song))).strip()


_retag = set()


def untagged(lib):
    """Janri aniqlanmagan qo'shiqlar (eski yoki Gemini band paytda qo'shilganlar); kuniga bir martadan ko'p urinilmaydi."""
    now = time.time()
    return [s for s in lib.get("songs", []) if not s.get("mos") and now - float(s.get("tag_try", 0)) > 86400]


async def retag(bot, big, gem, http, lib, chat_id, cache_dir, sem):
    """Janri aniqlanmagan qo'shiqlarni fonda tahlil qiladi (birma-bir)."""
    if chat_id in _retag or gem is None:
        return
    todo = untagged(lib)
    if not todo:
        return
    _retag.add(chat_id)
    done = 0
    try:
        for s in todo:
            async with sem:
                s["tag_try"] = int(time.time())
                try:
                    path = await fetch(bot, big, s, cache_dir)
                    info = await analyse(gem, http, path, cache_dir, s["id"])
                except Exception as e:
                    log.warning("qo'shiq qayta tahlil qilinmadi (%s): %r", s.get("name"), e)
                    continue
                if info.get("mos"):
                    for k in ("kayfiyat", "janr", "temp", "mos", "best"):
                        if info.get(k) not in (None, "", []):
                            s[k] = info[k]
                    done += 1
                save_soon(bot, chat_id)
        log.info("qo'shiqlar qayta tahlil qilindi: %d/%d", done, len(todo))
    finally:
        _retag.discard(chat_id)


async def ensure_best(path, song, workdir):
    """Oldin qo'shilgan qo'shiqlarda «eng qiziq joy» yo'q bo'lsa — ovoz balandligidan topadi."""
    if song.get("best") is not None:
        return False
    wav = os.path.join(workdir, f"b_{song['id']}.wav")
    try:
        await video.voice_to_wav(path, wav)
        _, _, _, best = _wav_stats(wav)
        song["best"] = best
        return True
    finally:
        try:
            os.remove(wav)
        except OSError:
            pass


def music_start(song):
    """Musiqa qayerdan boshlansin: eng qiziq joydan 1 soniya oldin (bo'lmasa — jim kirishdan keyin)."""
    best = song.get("best")
    if best is not None:
        return max(0.0, float(best) - 1.0)
    return float(song.get("start", 0))


async def fetch(bot, big, song, cache_dir):
    """Qo'shiq faylini serverga oladi (bir marta, keyin keshdan)."""
    os.makedirs(cache_dir, exist_ok=True)
    path = os.path.join(cache_dir, f"{song['id']}{song.get('ext') or '.mp3'}")
    if os.path.exists(path) and os.path.getsize(path) > 1000:
        return path
    if (song.get("size") or 0) <= 20 * 1024 * 1024:
        await bot.download(song["file_id"], destination=path, timeout=300)
    elif big is not None and song.get("msg_id"):
        await big.download(song["msg_id"], path)
    else:
        raise RuntimeError("qo‘shiq fayli juda katta")
    return path
