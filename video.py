"""Video yig'ish: ffmpeg yordamchilari, ovozni gaplarga bo'lish, sahnalarni tanlash va yakuniy videoni yasash."""
import asyncio
import glob
import json
import logging
import math
import os
import re
import shutil
import sys
import wave

import numpy as np

import kodyozuv
import yozuv

log = logging.getLogger("video")

FPS = 24
SIZE = int(os.environ.get("VIDEO_SIZE", "1080"))  # kvadrat tomoni: 1080x1080 (Instagram uchun eng yaxshi sifat)
RATIO = float(os.environ.get("FRAME_RATIO", "1.25"))   # kadr balandligi / eni: 1.25 — 4:5 (1080x1350), 1 — kvadrat


def _font(names):
    for p in names:
        if os.path.exists(p):
            return p
    return names[0]


FONT_BOLD = os.environ.get("FONT_BOLD") or _font([
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
])

# Namunadagidek: biroz qoraytirilgan, sovuq (ko'kish) soyalar, rangi pastroq, kontrast va vinyetka
# Namunadagidek kino ko'rinishi, lekin yorqinroq va tiniqroq: yengil kontrast, sovuqroq ranglar, yumshoq vinyetka, aniqlik.
# Avvalgi «eq=contrast=1.06:brightness=-0.01:saturation=0.92 + lutyuv=u+3:v-2» bitta jadvalga (lutyuv) birlashtirilgan:
# natija o'sha-o'sha (PSNR 84 dB), lekin kadr bir marta kam aylanadi
GRADE = os.environ.get("VIDEO_GRADE") or (
    "lutyuv=y='clip(floor(val*4341/4096)-11,0,255)':u='clip(floor(val*3768/4096)+13,0,255)'"
    ":v='clip(floor(val*3768/4096)+8,0,255)',"
    "vignette=angle=PI/6"
)


THREADS = os.environ.get("FFMPEG_THREADS", "2")  # o'qish va filtr oqimlari
# x264 oqimlari: bepul serverda (0.15 CPU) ko'p oqim tezlashtirmaydi, faqat xotira yeydi (2 → 1: ~40 MB kam)
ENC_THREADS = os.environ.get("ENC_THREADS", "1")
FINAL_PRESET = os.environ.get("FINAL_PRESET", "veryfast")
# Harakat qidiruvi soddalashtirilgan (diamond, subme=1): sinovda 15–25% tezroq, sifati (SSIM) o'zgarmadi.
# rc-lookahead 10 → 5: sifat o'sha-o'sha, xotira 20–33 MB kam (512 MB li serverda muhim). O'chirish: X264_PARAMS=0
X264_FAST = os.environ.get("X264_PARAMS", "me=dia:subme=1:rc-lookahead=5").strip()
X264_FAST = "" if X264_FAST.lower() in ("0", "off", "none", "yo'q") else X264_FAST
CRF = os.environ.get("VIDEO_CRF", "17")
MAX_MB = float(os.environ.get("MAX_VIDEO_MB", "45"))  # oddiy Telegram bot 50 MB gacha video yubora oladi
# Katta fayllar (MTProto, 2 GB gacha) ulangan bo'lsa, kino videolari shu hajmgacha — bitreyt ~3 marta yuqori,
# qorong'i va tez sahnalarda kvadratchalar (piksellanish) yo'qoladi
BIG_MB = float(os.environ.get("BIG_VIDEO_MB", "120"))
MAX_KBPS = int(os.environ.get("MAX_VIDEO_KBPS", "14000"))
# 2026-12-25 (egasi: «sifatliroq va tiniqroq»): video har doim to'liq 1080x1350; past sifatli kino avval siqish
# kvadratchalaridan yengil tozalanadi va kattalashtirishdan OLDIN ham tiniqlashtiriladi. Ranglar o'zgarmaydi.
AUTO_HD = os.environ.get("AUTO_HD", "1") != "0"
CLEAN = os.environ.get("VIDEO_CLEAN", "hqdn3d=1.2:0.9:3:3")
CLEAN = "" if CLEAN.strip().lower() in ("", "0", "off") else CLEAN
# Yengil tiniqlashtirish (kino kadrlari aniqroq ko'rinadi). O'chirish: VIDEO_SHARPEN=0
# 3x3 yadro (faqat yorqinlik kanali) — avvalgi «unsharp=5:5:0.6» bilan deyarli bir xil natija (SSIM 0.999),
# lekin 3–4 barobar arzon: oddiy videoda kodlash ~25–30% tezlashdi
# 2027-01-02 (egasi: bot tez ishlasin, Sharpen kerak emas): standart holatda O'CHIQ, tiniq.py ham ishlamaydi.
# Qaytarish: VIDEO_SHARPEN="convolution=0m='-1 -1 -1 -1 21 -1 -1 -1 -1':0rdiv=0.0769231"
SHARPEN = os.environ.get("VIDEO_SHARPEN", "0")
SHARPEN = "" if SHARPEN.strip().lower() in ("", "0", "off", "yo'q") else SHARPEN
# 2026-12-27 (egasi: «grainni oshirmasdan Sharpen»): sahnalar tiniq.py da tiniqlashtiriladi — dona kamayadi, faqat kontur
# va mayda detal o'tkirlashadi. Yuqoridagi SHARPEN/CLEAN — zaxira: OpenCV yo'q yoki server juda sekin bo'lsa ishlaydi.
# O'chirish: VIDEO_TINIQ=0 (VIDEO_SHARPEN=0 ham o'chiradi)
TINIQ = os.environ.get("VIDEO_TINIQ", "1").strip().lower() not in ("", "0", "off", "yo'q") and bool(SHARPEN)
TINIQ_MEM_MB = 700               # xotirasi cheklangan serverda shundan kam bo'sh joy qolsa — eski usul
TINIQ_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tiniq.py")
_tiniq_fails = 0                 # ketma-ket xatolar: 3 ta bo'lsa — bot qayta yonguncha eski usul
_sources = {}                    # kino fayli → tasvir ma'lumoti (_source)


def x264_opts():
    """x264 uchun qo'shimcha tezlik sozlamalari (bo'sh bo'lsa — hech narsa)."""
    return ["-x264-params", X264_FAST] if X264_FAST else []


def video_maxrate(total_sec, mb=None):
    """Butun video «mb» MB (bo'lmasa MAX_MB) dan oshmasligi uchun video bitreyti chegarasi (kbit/s)."""
    kbps = (mb or MAX_MB) * 8 * 1024 / max(20.0, float(total_sec)) - 200
    return int(max(1800, min(MAX_KBPS, kbps)))


class FFError(RuntimeError):
    pass


async def run(cmd, timeout=None):
    """Buyruqni ishga tushiradi; xato bo'lsa oxirgi qatorlari bilan FFError."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as e:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        if isinstance(e, asyncio.CancelledError):
            raise
        raise FFError(f"{os.path.basename(cmd[0])}: vaqt tugadi")
    if proc.returncode != 0:
        tail = err.decode("utf-8", "ignore").strip().splitlines()[-5:]
        raise FFError(f"{os.path.basename(cmd[0])} xato ({proc.returncode}): " + " | ".join(tail))
    return out, err


async def run_progress(cmd, total_sec, on_progress, timeout=None, raw=False):
    """ffmpeg ni -progress bilan ishga tushiradi va tayyor bo'lgan soniyalarni on_progress(soniya) ga berib turadi.
    raw=True — buyruq (tiniq.py) out_time_us= qatorlarini o'zi chiqaradi."""
    if not raw:
        cmd = [cmd[0], "-progress", "pipe:1", "-nostats", *cmd[1:]]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    tail = bytearray()

    async def read_err():
        while True:
            b = await proc.stderr.read(8192)
            if not b:
                return
            tail.extend(b)
            del tail[:-8000]

    async def read_out():
        while True:
            line = await proc.stdout.readline()
            if not line:
                return
            if line.startswith((b"out_time_us=", b"out_time_ms=")):
                try:
                    sec = int(line.split(b"=", 1)[1]) / 1e6
                except ValueError:
                    continue
                try:
                    on_progress(max(0.0, min(sec, float(total_sec))))
                except Exception:
                    pass

    try:
        await asyncio.wait_for(asyncio.gather(read_out(), read_err(), proc.wait()), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as e:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        if isinstance(e, asyncio.CancelledError):
            raise
        raise FFError(f"{os.path.basename(cmd[0])}: vaqt tugadi")
    if proc.returncode != 0:
        lines = tail.decode("utf-8", "ignore").strip().splitlines()[-5:]
        raise FFError(f"{os.path.basename(cmd[0])} xato ({proc.returncode}): " + " | ".join(lines))


async def probe(path):
    out, _ = await run([
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,width,height,sample_aspect_ratio:stream_disposition=attached_pic",
        "-of", "json", path,
    ], timeout=180)
    j = json.loads(out or b"{}")
    dur = float((j.get("format") or {}).get("duration") or 0)
    streams = j.get("streams") or []
    vids = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    has_a = any(s.get("codec_type") == "audio" for s in streams)
    side = 0
    if vids:
        w, h = int(vids[0].get("width") or 0), int(vids[0].get("height") or 0)
        try:
            num, den = (vids[0].get("sample_aspect_ratio") or "1:1").split(":")
            sar = float(num) / float(den) if float(den) else 1.0
        except ValueError:
            sar = 1.0
        side = int(min(w * (sar or 1.0), h))
    return {"duration": dur, "video": bool(vids), "audio": has_a, "side": side}


def out_size(side):
    """Chiqish o'lchami har doim to'liq (1080 → 1080x1350). AUTO_HD=0 — eski holat: 720p kinodan 720 px."""
    return SIZE if AUTO_HD or side >= SIZE * 0.92 or side == 0 else (720 if SIZE > 720 else SIZE)


def needs_boost(side):
    """Manba past sifatlimi (720p va past) — kattalashtirishdan oldin tozalanadi va tiniqlashtiriladi."""
    return bool(AUTO_HD and 0 < side < SIZE * 0.92)


async def audio_stream_info(movie):
    try:
        out, _ = await run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                            "stream=codec_name,channels,bit_rate", "-of", "json", movie], timeout=120)
        st = (json.loads(out or b"{}").get("streams") or [{}])[0]
        return (str(st.get("codec_name") or "").lower(), int(st.get("channels") or 0),
                int(st.get("bit_rate") or 0))
    except (FFError, ValueError):
        return "", 0, 0


async def extract_audio_chunks(movie, outdir, duration, max_chunk=4500):
    """Kinoning ovozini Gemini uchun bo'laklarga ajratadi (har biri ≤ 75 daqiqa).
    AAC/MP3 bo'lsa qayta kodlamasdan nusxalanadi (deyarli CPU sarflamaydi).
    Qaytaradi: [(fayl, mime, boshlanish_soniya, uzunlik_soniya), ...]"""
    n = max(1, math.ceil(duration / max_chunk))
    chunk = math.ceil(duration / n) + 1
    for old in glob.glob(os.path.join(outdir, "audio_*")):
        os.remove(old)
    codec, channels, bitrate = await audio_stream_info(movie)
    # kichik (stereo, ≤192 kbit/s) AAC/MP3 — nusxalanadi; katta yoki ko'p kanalli — yengil mp3 ga o'giriladi (diskni tejash)
    if codec in ("aac", "mp3") and 0 < channels <= 2 and 0 < bitrate <= 192000:
        ext, mime = (".aac", "audio/aac") if codec == "aac" else (".mp3", "audio/mpeg")
        enc = ["-c:a", "copy"]
        pre = []
    else:
        ext, mime = ".mp3", "audio/mpeg"
        # compression_level 7 — tezroq kodlash (sinovda ~25% kam CPU); Gemini baribir ovozni 16 kbit/s ga tushiradi
        enc = ["-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "24k", "-compression_level", "7"]
        pre = ["-downmix", "mono"] if codec in ("ac3", "eac3") else []
    pattern = os.path.join(outdir, "audio_%02d" + ext)

    def cmd(pre_opts):
        return ["ffmpeg", "-nostdin", "-v", "error", "-y", "-vn", "-sn", "-dn", *pre_opts, "-i", movie,
                "-map", "0:a:0", *enc, "-f", "segment", "-segment_time", str(chunk), "-reset_timestamps", "1",
                pattern]
    try:
        await run(cmd(pre), timeout=4 * 3600)
    except FFError:
        if not pre:
            raise
        await run(cmd([]), timeout=4 * 3600)
    files = sorted(glob.glob(os.path.join(outdir, "audio_*" + ext)))
    res = []
    for k, f in enumerate(files):
        start = k * chunk
        length = min(chunk, max(1.0, duration - start))
        if os.path.getsize(f) < 2000:  # bo'sh qoldiq
            continue
        res.append((f, mime, float(start), float(length)))
    return res


_PTS = re.compile(r"pts_time:\s*(-?[\d.]+)")


async def scan_keyframes(movie, t0, span):
    """[t0, t0+span] oralig'idagi kalit kadrlar (odatda sahna almashgan joylar) va ularning yorqinligi.
    Faqat kalit kadrlar o'qiladi, shuning uchun juda arzon. Qaytaradi: [(vaqt, yorqinlik 0–255; −1 — reklama/titr), ...]"""
    t0 = max(0.0, t0)
    try:
        out, err = await run([
            "ffmpeg", "-nostdin", "-v", "info", "-threads", "1", "-skip_frame", "nokey",
            "-ss", f"{t0:.3f}", "-t", f"{span:.3f}", "-copyts", "-i", movie,
            "-map", "0:V:0", "-vf", "scale=160:90,format=rgb24,showinfo", "-fps_mode", "passthrough",
            "-f", "rawvideo", "-",
        ], timeout=120)
    except FFError:
        return []
    times = [float(x) for x in _PTS.findall(err.decode("utf-8", "ignore"))]
    fsz = 160 * 90 * 3
    res, keep = [], []
    for k, t in enumerate(times):
        chunk = out[k * fsz:(k + 1) * fsz]
        if len(chunk) == fsz and t0 - 0.05 <= t <= t0 + span + 0.05:
            f = np.frombuffer(chunk, dtype=np.uint8).reshape(90, 160, 3)
            res.append((t, float(f.mean())))
            keep.append(f)
    bad = yozuv.bad_frames(keep)   # −1: reklama yoki titr — olinmaydi
    return [(t, -1.0 if i in bad else lum) for i, (t, lum) in enumerate(res)]


def _overlaps(t, d, used, gap=0.3):
    return any(t < ue + gap and t + d > us - gap for us, ue in used)


async def choose_start(movie, t, d, duration, used, min_luma=14.0):
    """Sahnani kalit kadrga (sahna almashgan joyga) yopishtiradi, butunlay qora kadrlardan va
    oldin ishlatilgan sahnalardan qochadi. Kalit kadrdan boshlangan sahna tez qirqiladi."""
    limit = max(0.0, duration - d - 0.3)
    best_dark = None
    for a, span in ((t - 2.5, 8.0), (t + 5.5, 8.0), (t - 10.0, 7.5)):
        cands = await scan_keyframes(movie, a, span)
        ok = []
        for kt, lum in cands:
            if lum < 0 or kt > limit or _overlaps(kt, d, used):
                continue
            if lum >= min_luma:
                ok.append((abs(kt - t), kt))
            elif best_dark is None or lum > best_dark[0]:
                best_dark = (lum, kt)
        if ok:
            return min(ok)[1] + 0.01
    if best_dark is not None:
        return best_dark[1] + 0.01
    return min(max(0.0, t), limit)


async def scene_cuts(movie, t0, span, thr=0.3):
    """[t0, t0+span] oralig'ida kadr (sahna) almashgan joylar — kichik o'lchamda, shuning uchun arzon."""
    t0 = max(0.0, t0)
    try:
        _, err = await run([
            "ffmpeg", "-nostdin", "-v", "info", "-threads", "1", "-ss", f"{t0:.3f}", "-t", f"{span:.3f}",
            "-copyts", "-i", movie, "-map", "0:V:0", "-an", "-sn",
            "-vf", f"scale=160:90,select='gt(scene,{thr})',showinfo", "-f", "null", "-",
        ], timeout=600)
    except FFError:
        return []
    return [t for t in (float(x) for x in _PTS.findall(err.decode("utf-8", "ignore")))
            if t0 - 0.05 <= t <= t0 + span + 0.05]


async def extract_wav(movie, t0, dur, out, rate=16000):
    """Kinoning [t0, t0+dur] qismidagi ovozni mono WAV ga chiqaradi (faqat ovoz o'qiladi — arzon)."""
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{max(0.0, t0):.3f}", "-t", f"{dur:.3f}",
               "-i", movie, "-map", "0:a:0", "-vn", "-sn", "-ac", "1", "-ar", str(rate), "-c:a", "pcm_s16le", out],
              timeout=900)
    return out


def rms_envelope(wav_path, hop_s=0.02):
    """Ovoz balandligi (dBFS) har hop_s soniyada."""
    with wave.open(wav_path) as w:
        sr, ch = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        x = x[: len(x) // ch * ch].reshape(-1, ch).mean(axis=1)
    hop = max(1, int(sr * hop_s))
    n = len(x) // hop
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    fr = x[: n * hop].reshape(n, hop)
    return 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1) + 1e-12) + 1e-9)


def wav_rms_db(wav_path):
    """Butun fayl bo'yicha o'rtacha balandlik (dBFS, energiya bo'yicha)."""
    env = rms_envelope(wav_path, 0.05)
    if len(env) == 0:
        return -60.0
    return float(10 * np.log10(np.mean(10 ** (env / 10)) + 1e-12))


def best_cut(target, cuts, env, env_t0, hop_s=0.02, lo=-2.5, hi=1.5):
    """Kesish joyini tanlaydi: target atrofida kadr almashgan va jim (gap o'rtasi bo'lmagan) nuqtani afzal ko'radi."""
    if len(env) == 0:
        return target
    floor = float(np.percentile(env, 10))

    def loud(t, w=0.2):
        a, b = int((t - w - env_t0) / hop_s), int((t + w - env_t0) / hop_s) + 1
        seg = env[max(0, a):max(0, min(len(env), b))]
        return float(seg.max()) if len(seg) else floor

    cands = [(t, True) for t in cuts if target + lo <= t <= target + hi]
    step = 0.1
    k = lo
    while k <= hi + 1e-6:
        cands.append((target + k, False))
        k += step
    best, best_score = target, None
    for t, is_cut in cands:
        score = max(0.0, loud(t) - floor) / 6.0 + abs(t - target) * 0.35 - (1.2 if is_cut else 0.0)
        if best_score is None or score < best_score:
            best, best_score = t, score
    return best


# ---------------- Ovozni gaplarga bo'lish ----------------

async def audio_duration(path):
    try:
        out, _ = await run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                            "default=nw=1:nk=1", path], timeout=60)
        return float(out.decode().strip() or 0)
    except (FFError, ValueError):
        return 0.0


async def concat_voice(parts, out, gap=0.4):
    """Bir nechta ovozli xabarni bitta faylga birlashtiradi (orasida qisqa pauza)."""
    n = len(parts)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for p in parts:
        cmd += ["-i", p]
    fc = "".join(f"[{i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=mono,apad=pad_dur={gap}[a{i}];"
                 for i in range(n))
    fc += "".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[out]"
    cmd += ["-filter_complex", fc, "-map", "[out]", "-c:a", "libopus", "-b:a", "64k", out]
    await run(cmd, timeout=600)
    return out


async def voice_to_wav(src, dst):
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", src, "-vn", "-ac", "1", "-ar", "16000",
               "-c:a", "pcm_s16le", dst], timeout=600)


def text_weight(text):
    letters = re.sub(r"[\W_]+", "", text or "", flags=re.UNICODE)
    return len(letters) + 4


def speech_layout(wav_path, hop_s=0.02):
    """Ovozli xabarda nutq qayerda boshlanib tugashini va gaplar orasidagi pauzalarni topadi."""
    with wave.open(wav_path) as w:
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    hop = max(1, int(sr * hop_s))
    n = len(x) // hop
    if n < 25:
        raise ValueError("Ovozli xabar juda qisqa")
    fr = x[: n * hop].reshape(n, hop)
    db = 20 * np.log10(np.sqrt((fr ** 2).mean(axis=1) + 1e-12) + 1e-9)
    lo, hi = float(np.percentile(db, 10)), float(np.percentile(db, 95))
    if hi - lo < 6:
        raise ValueError("Ovozli xabarda nutq eshitilmadi")
    thr = lo + (hi - lo) * 0.30
    voiced = db > thr
    # 60 ms dan qisqa uzilishlarni to'ldirish
    gap = 3
    i = 0
    while i < n:
        if not voiced[i]:
            j = i
            while j < n and not voiced[j]:
                j += 1
            if 0 < i and j < n and (j - i) <= gap:
                voiced[i:j] = True
            i = j
        else:
            i += 1
    idx = np.flatnonzero(voiced)
    if len(idx) == 0:
        raise ValueError("Ovozli xabarda nutq eshitilmadi")
    # nutq balandligi (dBFS): yakuniy ovozni bir xil balandlikka keltirish uchun
    level = float(10 * np.log10(np.mean(10 ** (db[voiced] / 10)) + 1e-12))
    start = max(0.0, idx[0] * hop_s - 0.08)
    end = min(n * hop_s, (idx[-1] + 1) * hop_s + 0.12)
    pauses = []
    a, b = int(start / hop_s), int(end / hop_s)
    run_start = None
    for k in range(a, b):
        if not voiced[k]:
            if run_start is None:
                run_start = k
        elif run_start is not None:
            if (k - run_start) * hop_s >= 0.16:
                pauses.append((run_start * hop_s, k * hop_s))
            run_start = None
    return start, end, pauses, level


def sentence_bounds(start, end, pauses, weights):
    """Har bir gap ovozning qaysi qismiga to'g'ri kelishini topadi: harflar soniga qarab taxmin qilib,
    eng yaqin pauzaga yopishtiradi. Qaytaradi: [(boshlanish, tugash), ...] (ovoz vaqti bo'yicha)."""
    k = len(weights)
    if k == 1:
        return [(start, end)]
    total = float(sum(weights))
    dur = end - start
    expected, cum = [], 0.0
    for w in weights[:-1]:
        cum += w
        expected.append(start + dur * cum / total)
    tol = max(1.0, 0.45 * dur / k)
    bounds, prev, used = [], start, set()
    for i, b in enumerate(expected):
        remaining = len(expected) - i
        best, best_score = None, -1e9
        for j, (ps, pe) in enumerate(pauses):
            if j in used:
                continue
            mid = (ps + pe) / 2
            if mid <= prev + 0.4 or mid >= end - 0.4 * remaining:
                continue
            dist = abs(mid - b)
            if dist > tol:
                continue
            score = (pe - ps) * 2.0 - dist
            if score > best_score:
                best, best_score = j, score
        if best is not None:
            used.add(best)
            bnd = (pauses[best][0] + pauses[best][1]) / 2
        else:
            bnd = min(max(b, prev + 0.4), end - 0.4 * remaining)
        bounds.append(bnd)
        prev = bnd
    edges = [start] + bounds + [end]
    return [(edges[i], edges[i + 1]) for i in range(k)]


def bounds_from_anchors(start, end, anchors, weights, pauses=()):
    """Gemini bergan gap boshlanish vaqtlaridan chegaralar yasaydi: noto'g'ri/yetishmayotganlarini harflar soniga
    qarab to'ldiradi va yaqin pauzaga (0.6 s ichida) yopishtiradi. Qaytaradi: [(boshlanish, tugash), ...] yoki None."""
    k = len(weights)
    pts = {}
    last = start - 1
    for i in range(k):
        t = anchors.get(i)
        if t is not None and start - 0.5 <= t <= end - 0.3 and t > last + 0.3:
            pts[i] = max(start, t)
            last = pts[i]
    if len(pts) < max(2, int(0.6 * k)):
        return None
    pts[0] = start
    # yetishmayotganlarini qo'shnilari orasida harflar soniga qarab taqsimlash
    known = sorted(pts)
    full = [None] * k
    for i in known:
        full[i] = pts[i]
    for a, b in zip(known, known[1:] + [k]):
        tb = end if b == k else full[b]
        if b - a > 1:
            tot = float(sum(weights[a:b]))
            acc = 0.0
            for j in range(a + 1, b):
                acc += weights[j - 1]
                full[j] = full[a] + (tb - full[a]) * acc / tot
    # pauzaga yopishtirish: gap pauza tugagan joydan boshlanadi
    for i in range(1, k):
        near = [pe for ps, pe in pauses if abs(pe - full[i]) <= 0.6 or ps <= full[i] <= pe]
        if near:
            cand = min(near, key=lambda pe: abs(pe - full[i]))
            if full[i - 1] + 0.3 < cand < (full[i + 1] if i + 1 < k else end) - 0.3:
                full[i] = cand
    edges = full + [end]
    return [(edges[i], edges[i + 1]) for i in range(k)]


# ---------------- Sahnalarni rejalash ----------------

def plan_shots(seg_durs, windows, duration, base_len=2.0):
    """Har bir gap uchun kinodan sahnalar (har biri ~2 soniya, birinchi gapda tezroq) tanlaydi.
    seg_durs: yakuniy videoda har bir gap davomiyligi; windows: [(boshlanish, tugash)] kino vaqtida."""
    lo_lim = min(20.0, duration * 0.01)
    hi_lim = max(lo_lim + 1.0, duration - 1.0)
    edges, cum = [0], 0.0
    for d in seg_durs:
        cum += d
        edges.append(int(round(cum * FPS)))
    shots, used = [], []
    last = len(seg_durs) - 1
    for i in range(len(seg_durs)):
        nfr = edges[i + 1] - edges[i]
        if nfr <= 0:
            continue
        shot_len = 1.15 if i == 0 else (base_len + 0.4 if i == last else base_len)
        n = max(1, int(round(nfr / (shot_len * FPS))))
        base, extra = divmod(nfr, n)
        lens = [base + (1 if j < extra else 0) for j in range(n)]
        ws, we = windows[i]
        need = sum(lens) / FPS * 1.6 + 2.0
        if we - ws < need:
            c = (ws + we) / 2
            ws, we = c - need / 2, c + need / 2
        if ws < lo_lim:
            we += lo_lim - ws
            ws = lo_lim
        if we > hi_lim:
            ws -= we - hi_lim
            we = hi_lim
        ws = max(0.0, ws)
        for j, fl in enumerate(lens):
            d = fl / FPS
            if n == 1:
                t = (ws + we) / 2 - d / 2
            else:
                t = ws + (we - ws - d) * j / (n - 1)
            t = min(max(0.0, t), max(0.0, duration - d - 0.5))
            for _ in range(4):
                if any(t < ue and t + d > us for us, ue in used):
                    t = min(max(0.0, duration - d - 0.5), t + d + 0.4)
                else:
                    break
            used.append((t, t + d))
            shots.append({"t": round(t, 3), "frames": fl, "sentence": i})
    return shots


def frame_h(size):
    """Kadr balandligi: 1080 → 1350 (4:5, Instagram lentasida eng ko'p joy egallaydi). FRAME_RATIO=1 — kvadrat."""
    return int(round((size or SIZE) * RATIO / 2)) * 2


def _crop(size):
    h = frame_h(size)
    r = size / h
    return (f"crop=w='2*trunc(min(iw*sar,ih*{r:.6f})/sar/2)':h='2*trunc(min(ih,iw*sar/{r:.6f})/2)',"
            f"scale={size}:{h}:flags=lanczos,setsar=1")


def _write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _dt(textfile, size, x, y, extra=""):
    return (f"drawtext=fontfile='{FONT_BOLD}':textfile='{textfile}':expansion=none:fontsize={size}:x={x}:y={y}"
            + (":" + extra if extra else ""))


def text_overlays(workdir, watermark="", cta=None, fade=False, size=None, cta_from=None, code="", code_style=None,
                  code_parts=None):
    """Kadrga yoziladigan yozuvlar: eng pastda «Kino kodi: 123» (butun video davomida), uning tepasida watermark.
    code_style (0–5) va code_parts («Kino kodi», «123») berilsa — kod tanlangan uslubda chiroyli yoziladi
    (kodyozuv.py: o'z shrifti, rangi, bezagi); chizib bo'lmasa — avvalgidek oddiy oq yozuv.
    cta — (eski) oxirgi gapdagi «@bot / KOD» yozuvi; cta_from — uzun bo'lakda u shu soniyadan chiqadi."""
    size = size or SIZE
    k = size / 720
    res = []
    sh = max(1, int(round(k)))
    lift = 0
    if code and code_style is not None and code_parts:
        try:
            png, band_h, block_top = kodyozuv.make(workdir, code_parts[0], code_parts[1], code_style, size)
            res.append(kodyozuv.ffmpeg_overlay(png, size, band_h))   # birinchi: qolgan yozuvlar uning ustida
            lift = max(0, block_top - int(18 * k))
            code = ""
        except Exception as e:
            log.warning("kod yozuvini chizib bo'lmadi (%r) — oddiy yozuv qo'yiladi", e)
    if code:
        cf = _write(os.path.join(workdir, "code.txt"), code)
        fs, pad = int(30 * k), int(10 * k)
        res.append(_dt(cf, fs, "(w-text_w)/2", f"h-text_h-{int(30 * k)}",
                       f"fontcolor=white:box=1:boxcolor=black@0.55:boxborderw={pad}"))
        lift = fs + 2 * pad + int(12 * k)
    if watermark:
        wm = _write(os.path.join(workdir, "wm.txt"), watermark)
        res.append(_dt(wm, int(26 * k), "(w-text_w)/2", f"h-text_h-{int(34 * k) + lift}",
                       f"fontcolor=white@0.82:shadowcolor=black@0.7:shadowx={sh}:shadowy={sh}"))
    if cta and cta.get("line2"):
        alpha = ":alpha='min(1,t/0.35)'" if fade else ""
        if cta_from is not None:
            alpha = f":alpha='min(1,max(0,(t-{cta_from:.3f})/0.35))':enable='gte(t,{cta_from:.3f})'"
        y2 = int(frame_h(size) * 0.66)
        if cta.get("line1"):
            l1 = _write(os.path.join(workdir, "cta1.txt"), cta["line1"])
            res.append(_dt(l1, int(30 * k), "(w-text_w)/2", str(y2 - int(48 * k)),
                           f"fontcolor=white:shadowcolor=black@0.85:shadowx={2 * sh}:shadowy={2 * sh}" + alpha))
        l2 = _write(os.path.join(workdir, "cta2.txt"), cta["line2"])
        res.append(_dt(l2, int(60 * k), "(w-text_w)/2", str(y2),
                       f"fontcolor=white:box=1:boxcolor=black@0.55:boxborderw={int(18 * k)}" + alpha))
    return res


async def _source(movie):
    """Kino tasviri: (eni, bo'yi, piksel nisbati, rang belgilari, vaqti aniqmi). Bitta fayl uchun bir marta o'qiladi."""
    key = (movie, os.path.getsize(movie) if os.path.exists(movie) else 0)
    if key not in _sources:
        out, _ = await run(["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries",
                            "stream=width,height,sample_aspect_ratio,color_range,color_space,color_transfer,"
                            "color_primaries:stream_side_data=rotation:format=format_name", "-of", "json", movie], timeout=180)
        j = json.loads(out or b"{}")
        s = (j.get("streams") or [{}])[0]
        try:
            num, den = (s.get("sample_aspect_ratio") or "1:1").split(":")
            sar = float(num) / float(den) if float(num) and float(den) else 1.0
        except ValueError:
            sar = 1.0
        tags = [f"{k}={s[n]}" for k, n in (("color_primaries", "color_primaries"), ("color_trc", "color_transfer"),
                                           ("colorspace", "color_space"))
                if re.fullmatch(r"[a-z0-9-]+", str(s.get(n) or "")) and s[n] not in ("unknown", "reserved", "gbr")]
        while len(_sources) > 20:
            _sources.pop(next(iter(_sources)))
        exact = (j.get("format") or {}).get("format_name") not in ("mpegts", "mpeg")   # bularda aniq vaqtga o'tib bo'lmaydi
        iw, ih = int(s.get("width") or 0), int(s.get("height") or 0)
        if any(round(float(x.get("rotation") or 0)) % 180 for x in s.get("side_data_list") or []):
            iw, ih, sar = ih, iw, 1.0 / sar      # telefonda tik olingan video: ffmpeg o'zi buradi
        _sources[key] = (iw, ih, sar, tags, exact)
    return _sources[key]


def work_size(iw, ih, sar, W, H):
    """Tozalash qaysi o'lchamda qilinadi: qirqilgan kadrning o'z o'lchami, lekin chiqishdan katta emas."""
    r = W / H
    if not iw or not ih:
        return W, H
    h = min(ih, iw * sar / r)
    if h >= H:
        return W, H
    if abs(sar - 1.0) < 1e-3:                    # odatdagi kino: _crop bilan aynan bir xil, qayta o'lchanmaydi
        return max(2, 2 * int(min(iw, ih * r) / 2)), max(2, 2 * int(h / 2))
    return max(2, 2 * int(h * r / 2)), max(2, 2 * int(h / 2))


async def render_tiniq(movie, t, frames, out_video, out_audio, has_audio=True, overlays=(), maxrate=6000, size=None,
                       grade=True, progress=None, thumbs=None, thumb_fps=2):
    """Bitta sahna tiniq.py orqali: ffmpeg o'qiydi va qirqadi → dona tozalanadi, kontur o'tkirlashadi → ffmpeg rang beradi,
    yozuvlarni qo'yadi va kodlaydi. Ovoz va kichik kadrlar o'sha o'qishning o'zida chiqadi."""
    size = size or SIZE
    W, H, d = size, frame_h(size), frames / FPS
    iw, ih, sar, tags, exact = await _source(movie)
    w, h = work_size(iw, ih, sar, W, H)
    lead = min(3, int(t * FPS)) if exact else 0  # sahnadan oldingi qo'shni kadrlar (faqat tozalash uchun)
    t0 = round(t - lead / FPS + 0.02, 3) if lead else t     # +0,02: birinchi kadr t dan oldingi sahnadan olinmasin
    off = t - t0
    crop = _crop(size).split(",scale=")[0]
    dec = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_threads", THREADS, "-threads", THREADS,
           "-ss", f"{t0:.3f}", "-i", movie]
    if not has_audio:
        dec += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    dec += ["-map", "0:V:0", "-vf", f"fps={FPS},{crop},scale={w}:{h}:flags=lanczos:out_range=tv,format=yuv420p",
            "-frames:v", str(frames + lead + 3), "-an", "-pix_fmt", "yuv420p", "-f", "rawvideo", "pipe:1",
            "-map", "0:a:0" if has_audio else "1:a:0", "-vn",
            "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,atrim={off:.4f}:{off + d:.4f},"
                   f"asetpts=PTS-STARTPTS,apad=whole_dur={d:.4f}",
            "-c:a", "pcm_s16le", "-t", f"{d:.4f}", out_audio]
    if thumbs:
        dec += ["-map", "0:V:0", "-vf", f"trim=start={off:.4f},setpts=PTS-{off:.4f}/TB,fps={thumb_fps},{crop},"
                f"scale={yozuv.TW}:{yozuv.TH}", "-t", f"{d:.4f}", "-an", "-pix_fmt", "rgb24", "-f", "rawvideo", thumbs]
    vf = ",".join(["setsar=1", *(["setparams=range=tv:" + ":".join(tags)] if tags else []), *([GRADE] if grade else []),
                   "format=yuv420p", *overlays])
    enc = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_threads", THREADS, "-f", "rawvideo", "-pix_fmt", "yuv420p",
           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "pipe:0", "-vf", vf, "-frames:v", str(frames), "-an",
           "-c:v", "libx264", "-preset", FINAL_PRESET, *x264_opts(), "-crf", CRF, "-maxrate", f"{maxrate}k",
           "-bufsize", f"{2 * maxrate}k", "-g", str(FPS * 2), "-pix_fmt", "yuv420p", "-profile:v", "high",
           "-threads", ENC_THREADS, "-video_track_timescale", "24000", out_video]
    spec = {"dec": dec, "enc": enc, "w": w, "h": h, "W": W, "H": H, "frames": frames, "lead": lead, "fps": FPS,
            "threads": min(8, int(THREADS)) if THREADS.isdigit() else 2, "progress": progress is not None}
    cmd = [sys.executable, TINIQ_PY, json.dumps(spec)]
    timeout = max(900.0, d * 60)
    if progress is None:
        await run(cmd, timeout=timeout)
    else:
        await run_progress(cmd, d, progress, timeout=timeout, raw=True)


async def render_shot(movie, t, frames, out_video, out_audio, has_audio=True, overlays=(), maxrate=6000, size=None,
                      grade=True, progress=None, boost=False, thumbs=None, thumb_fps=2):
    """Bitta sahna: tiniq.py orqali; u ishlamasa — oddiy usulda (render_simple). Video baribir yasaladi."""
    global _tiniq_fails
    bad = 0
    room = mem_room() if TINIQ else None         # chegara yo'q bo'lsa (o'z serverimiz) — None
    if TINIQ and _tiniq_fails < 3 and (room is None or room > TINIQ_MEM_MB * 1048576):
        try:
            await render_tiniq(movie, t, frames, out_video, out_audio, has_audio, overlays, maxrate, size, grade, progress,
                               thumbs, thumb_fps)
            _tiniq_fails = 0
            return
        except FFError as e:
            # OpenCV yo'q yoki server juda sekin — qayta urinish foydasiz
            bad = 3 if re.search(r"No module named|cannot open shared object|server sekin", str(e)) else 1
            log.warning("tiniqlashtirish ishlamadi, oddiy usul: %s", str(e)[-400:])
    await render_simple(movie, t, frames, out_video, out_audio, has_audio, overlays, maxrate, size, grade, progress, boost,
                        thumbs, thumb_fps)
    _tiniq_fails += bad      # oddiy usul ishladi — demak ayb kinoda emas, tiniq.py da


async def render_simple(movie, t, frames, out_video, out_audio, has_audio=True, overlays=(), maxrate=6000, size=None,
                        grade=True, progress=None, boost=False, thumbs=None, thumb_fps=2):
    """Zaxira usul, faqat ffmpeg: kvadrat qirqish + rang (grade=False bo'lsa — rangsiz, effektsiz) + yengil
    tiniqlashtirish + yozuvlar, yakuniy sifatda. Ovozi alohida WAV ga."""
    d = frames / FPS
    # fps eng boshida: 25/30 kadrli kinolarda tashlab yuboriladigan kadrlar rang/tiniqlik filtrlaridan o'tmaydi
    crop, scale = _crop(size or SIZE).split(",scale=")
    pre = [x for x in (CLEAN, SHARPEN) if x] if boost else []
    vf = ",".join([f"fps={FPS}", crop, *pre, "scale=" + scale, *([GRADE] if grade else []), *([SHARPEN] if SHARPEN else []),
                   "format=yuv420p", *overlays])
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_threads", THREADS,
           "-threads", THREADS, "-ss", f"{t:.3f}", "-i", movie]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    cmd += [
        "-map", "0:V:0", "-vf", vf, "-frames:v", str(frames), "-an",
        "-c:v", "libx264", "-preset", FINAL_PRESET, *x264_opts(), "-crf", CRF, "-maxrate", f"{maxrate}k",
        "-bufsize", f"{2 * maxrate}k", "-g", str(FPS * 2), "-pix_fmt", "yuv420p", "-profile:v", "high",
        "-threads", ENC_THREADS, "-video_track_timescale", "24000", out_video,
        "-map", "0:a:0" if has_audio else "1:a:0", "-vn",
        "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,atrim=0:{d:.4f},apad=whole_dur={d:.4f}",
        "-c:a", "pcm_s16le", "-t", f"{d:.4f}", out_audio,
    ]
    if thumbs:   # shu o'qishning o'zida kichik kadrlar ham chiqadi — begona yozuv (reklama, titr) tekshiruvi uchun
        cmd += ["-map", "0:V:0", "-vf", f"fps={thumb_fps},{crop},scale={yozuv.TW}:{yozuv.TH}", "-t", f"{d:.4f}", "-an",
                "-pix_fmt", "rgb24", "-f", "rawvideo", thumbs]
    timeout = max(900.0, d * 20)  # bepul serverda uzun bo'lak sekin kodlanadi
    if progress is None:
        await run(cmd, timeout=timeout)
    else:
        await run_progress(cmd, d, progress, timeout=timeout)


async def concat(files, out, copy=True):
    lst = out + ".txt"
    with open(lst, "w", encoding="utf-8") as f:
        for p in files:
            f.write(f"file '{os.path.abspath(p)}'\n")
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst,
               "-c", "copy", out], timeout=900)
    os.remove(lst)


async def measure_lufs(path):
    try:
        _, err = await run(["ffmpeg", "-nostdin", "-v", "info", "-i", path, "-map", "0:a:0",
                            "-af", "ebur128=framelog=quiet", "-f", "null", "-"], timeout=600)
    except FFError:
        return None
    m = re.findall(r"I:\s*(-?[\d.]+)\s*LUFS", err.decode("utf-8", "ignore"))
    return float(m[-1]) if m else None


async def music_gain(music, total, target, fallback):
    """Qo'shiqning AYNAN videoda chaladigan bo'lagini quloq eshitadigan balandlikda (LUFS) target ga keltiradigan dB.
    O'rtacha kuch (RMS) bassi kuchli qo'shiqda aldaydi: raqam baland, quloqqa esa past. Telefon karnayi ~150 Hz dan
    pastni chiqarmaydi, shuning uchun bassiz ham o'lchanadi va kamini shu qadar (ko'pi bilan 4 dB) qoplaymiz."""
    async def lufs(pre):
        _, err = await run(["ffmpeg", "-nostdin", "-v", "info", "-stream_loop", "-1", "-ss",
                            f"{float(music.get('start', 0)):.2f}", "-t", f"{float(total):.2f}", "-i", music["path"],
                            "-map", "0:a:0", "-af", pre + "ebur128=framelog=quiet", "-f", "null", "-"], timeout=600)
        m = re.findall(r"I:\s*(-?[\d.]+)\s*LUFS", err.decode("utf-8", "ignore"))
        return float(m[-1]) if m else -70.0
    try:
        full, phone = await lufs(""), await lufs("highpass=f=150,highpass=f=150,")
        if full > -60:
            g = max(-30.0, min(20.0, target - full + max(0.0, min(4.0, full - phone))))
            log.info("qo'shiq balandligi: %.1f LUFS (telefonda %.1f) → %+.1f dB; eski usulda %+.1f dB", full, phone, g,
                     fallback)
            return g
    except FFError as e:
        log.warning("qo'shiq balandligi o'lchanmadi: %r", e)
    return fallback


TARGET_LUFS = float(os.environ.get("TARGET_LUFS", "-12"))   # tayyor videoning umumiy balandligi
LIMITER = "alimiter=limit=0.84:attack=5:release=60:level=false"


async def _mix_encode(video_path, inputs, fc, total, out, target, lo, hi):
    """Ovoz grafigini (fc, oxiri [a]) BIR marta WAV ga hisoblaydi, balandligini o'lchaydi va AAC ni BIR marta kodlaydi;
    video nusxalanadi. Avval graf ikki marta yurib, AAC ikki marta kodlanib, bir marta qayta o'qilardi — endi ~30% tezroq.
    inputs: [(qo'shimcha_opsiyalar, fayl), ...] — grafdagi [0:a], [1:a]... shu tartibda."""
    mix = os.path.splitext(out)[0] + "_mix.wav"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for pre, path in inputs:
        cmd += [*pre, "-i", path]
    cmd += ["-filter_complex", fc, "-map", "[a]", "-t", f"{total:.3f}", "-c:a", "pcm_f32le", mix]
    await run(cmd, timeout=1800)
    try:
        lufs = await measure_lufs(mix)
        extra = max(lo, min(hi, target - lufs)) if lufs is not None and abs(lufs - target) > 1.0 else 0.0
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", video_path, "-i", mix, "-map", "0:v:0", "-map", "1:a:0"]
        if extra:
            cmd += ["-af", f"volume={extra:.2f}dB,{LIMITER}"]
        cmd += ["-t", f"{total:.3f}", "-c:v", "copy", "-c:a", "aac", "-aac_coder", "fast", "-b:a", "160k",
                "-ar", "44100", "-movflags", "+faststart", out]
        await run(cmd, timeout=1800)
    finally:
        try:
            os.remove(mix)
        except OSError:
            pass


async def final_mux(video_path, bg_wav, voice_path, v_start, v_end, total, out, voice_db=-20.0, target=TARGET_LUFS,
                    music=None, size=None):
    """Tayyor sahnalar (nusxalanadi, qayta kodlanmaydi) + sizning ovozingiz + kino ovozi + (bo'lsa) musiqa.
    Kino ovozi siz gapirganda pasayadi, musiqa doim bir xil. Umumiy balandlik Instagram me'yoriga (≈ -14 LUFS) keltiriladi.
    music: {"path": fayl, "start": soniya, "gain_db": dB}"""
    gain = max(-12.0, min(24.0, -15.0 - float(voice_db)))
    total = float(total)
    bg_vol = STORY_BG if music else 0.30   # qo'shiq bor joyda kinoning o'z ovozi (fon musiqasi) eshitilmaydi
    # kirishlar: [0] kino ovozi (bg), [1] diktor, [2] musiqa
    fc = (
        f"[1:a]atrim=start={v_start:.3f}:end={v_end:.3f},asetpts=PTS-STARTPTS,"
        "aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,highpass=f=80,"
        f"volume={gain:.1f}dB,acompressor=threshold=0.08:ratio=3:attack=8:release=200:makeup=3.3,"
        f"apad=whole_dur={total:.3f},asplit={3 if music else 2}[vo][sc]{'[sc2]' if music else ''};"
        f"[0:a]aformat=sample_fmts=fltp:channel_layouts=stereo,volume={bg_vol}[bg0];"
        "[bg0][sc]sidechaincompress=threshold=0.02:ratio=10:attack=15:release=400[bga];"
    )
    if music:
        mg = await music_gain(music, total, STORY_MUSIC_LUFS, max(-30.0, min(20.0, float(music.get("gain_db", 0.0)))))
        fc += (
            f"[2:a]atrim=start={float(music.get('start', 0)):.2f},asetpts=PTS-STARTPTS,aresample=44100,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,volume={mg:.1f}dB,{MUSIC_ROOM},"
            f"afade=t=in:st=0:d=1.5,afade=t=out:st={max(0.0, total - 2.5):.2f}:d=2.5,atrim=end={total:.3f}[mu0];"
            "[mu0][sc2]sidechaincompress=threshold=0.04:ratio=1:attack=30:release=700[mua];"
            "[vo][bga][mua]amix=inputs=3:duration=first:normalize=0,"
        )
    else:
        fc += "[vo][bga]amix=inputs=2:duration=first:normalize=0,"
    fc += f"{LIMITER}[a]"
    inputs = [([], bg_wav), ([], voice_path)]
    if music:
        inputs.append((["-stream_loop", "-1"], music["path"]))
    await _mix_encode(video_path, inputs, fc, total, out, target, -10.0, 12.0)
    return {"width": size or SIZE, "height": frame_h(size), "duration": total}


PLAIN_MUSIC_DB = float(os.environ.get("PLAIN_MUSIC_DB", "-9"))  # (eski usul) qo'shiq kino ovozidan shuncha past

# ---------------- Oddiy video: qo'shiq + faqat personajlar ovozi ----------------
# Qo'shiq doim bir xil balandlikda turadi va gap paytida ham pasaymaydi (PLAIN_DUCK_DB=0).
# Kinoning orqa fon ovozi (musiqasi, shovqin, portlashlar) eshitilmaydi: kinodan faqat personajlar ovozi olinadi —
# 5.1 kinoda markaziy kanal (dialog o'sha yerda), stereoda esa markaz ajratiladi (gap odatda o'rtada, orqa fon
# musiqasi chap-o'ngga yoyilgan) — va u ham faqat gap paytida eshitiladi. Gap joylarini Silero VAD topadi (vad.py).
# Qo'shiqsiz videoda (yoki PLAIN_BG=1 bo'lsa) kino ovozi avvalgidek to'liq qoladi.
PLAIN_BG = os.environ.get("PLAIN_BG", "0").strip().lower() in ("1", "on", "ha", "yes", "true")
PLAIN_MUSIC_LUFS = float(os.environ.get("PLAIN_MUSIC_LUFS", "-15.5"))  # oddiy videoda qo'shiq (quloq eshitadigan balandlik)
STORY_MUSIC_LUFS = float(os.environ.get("STORY_MUSIC_LUFS", "-19.5"))  # hikoyada qo'shiq: doim bir xil, diktor ustida
PLAIN_MUSIC_RMS = float(os.environ.get("PLAIN_MUSIC_RMS", "-19"))  # qo'shiq balandligi (dBFS, butun qo'shiq o'rtachasi)
PLAIN_DUCK_DB = float(os.environ.get("PLAIN_DUCK_DB", "0"))        # gapda qo'shiq pasayishi; 0 — doim bir xil (egasi so'ragan)
PLAIN_VOICE_RMS = float(os.environ.get("PLAIN_VOICE_RMS", "-15"))  # personajlar ovozi (gap paytida, dBFS)
# personajlar gapi: past aytilgan so'zlar ko'tariladi (kompressor), undoshlar aniqroq (3 kHz) — qo'shiq ostida ham tushunarli
VOICE_CLEAR = os.environ.get("VOICE_CLEAR", "equalizer=f=3000:t=q:w=1:g=3,"
                             "acompressor=threshold=0.07:ratio=4:attack=5:release=180:makeup=6")
# qo'shiqda gap chastotalari doimiy ozroq kesiladi: balandligi tushib-chiqmaydi, gap esa yopilmaydi
MUSIC_ROOM = os.environ.get("MUSIC_ROOM", "equalizer=f=2200:t=q:w=0.7:g=-5")
# Oddiy videoda personajlar ovozi o'zgartiriladi (2026-12-28, egasi yuborgan namuna): ohangi shuncha barobar baland, gapirish
# tezligi o'zgarmaydi. Namuna bilan o'sha dublajning asli solishtirib o'lchangan: 1,18 (+2,9 yarim ton). O'chirish: PLAIN_PITCH=1
PLAIN_PITCH = min(1.6, max(0.6, float(os.environ.get("PLAIN_PITCH", "1.18") or 1)))
DIALOG_FILTER = os.environ.get("DIALOG_FILTER", "dialoguenhance=original=0:enhance=1:voice=8")
DIALOG_FILTER = "" if DIALOG_FILTER.strip().lower() in ("", "0", "off", "yo'q") else DIALOG_FILTER
STORY_BG = float(os.environ.get("STORY_BG", "0"))
# DeepFilterNet3 (MIT/Apache): gap paytida ham orqadagi kino musiqasi va shovqinni olib tashlaydi, faqat odam ovozi
# qoladi. Dastur Docker'da yuklab olinadi; topilmasa yoki xato bersa — avvalgi usul ishlaydi. O'chirish: DEEP_FILTER=0
DEEP_FILTER = os.environ.get("DEEP_FILTER", "/usr/local/bin/deep-filter")
DIALOG_DELAY = 1536   # dialoguenhance kechikishi, namunada (44.1/48 kHz da FFT 2048 − 512): kesib tashlanadi
VAD_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vad.py")
# 2026-12-28 (egasi: «orqa fondagi inglizcha dublaj eshitilmasin»): kinoda boshqa tildagi yo'lak bo'lsa — ayiriladi, so'ng
# faqat baland (dublaj) gap qoldiriladi (toza.py). O'chirish: PLAIN_TOZA=0
PLAIN_TOZA = os.environ.get("PLAIN_TOZA", "1").strip().lower() not in ("", "0", "off", "yo'q")
TOZA_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "toza.py")
ENV_SR = 8000         # balandlik egri chiziqlari (gate/duck) shu chastotada yoziladi


async def stream_layout(movie):
    """Kinoning birinchi ovoz oqimi: (kanallar soni, joylashuv), masalan (6, "5.1(side)")."""
    try:
        out, _ = await run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                            "stream=channels,channel_layout", "-of", "json", movie], timeout=120)
        st = (json.loads(out or b"{}").get("streams") or [{}])[0]
        return int(st.get("channels") or 0), str(st.get("channel_layout") or "")
    except (FFError, ValueError):
        return 0, ""


def has_center(channels, layout):
    return channels >= 5 or layout.split("(")[0] in ("3.0", "3.1", "4.0", "4.1", "3.1.2")


async def center_channel(movie, t0, dur, out):
    """5.1/7.1 kinoning markaziy kanali (personajlar ovozi deyarli faqat shu yerda) → mono WAV.
    Kinoda markaz kanali bo'lmasa — False."""
    ch, lay = await stream_layout(movie)
    if not has_center(ch, lay):
        return False
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{max(0.0, t0):.3f}", "-i", movie, "-map", "0:a:0",
               "-vn", "-sn", "-dn", "-af",
               f"pan=mono|c0=FC,aresample=44100,atrim=0:{dur:.4f},apad=whole_dur={dur:.4f}",
               "-c:a", "pcm_s16le", "-t", f"{dur:.4f}", out], timeout=900)
    return True


async def center_extract(movie_wav, dur, out):
    """Stereo kino ovozidan markazni ajratadi: personajlar ovozi qoladi, chap-o'ngga yoyilgan orqa fon kamayadi.
    Filtr kechikishi (DIALOG_DELAY) kesiladi — ovoz lab harakati bilan aniq mos tushadi."""
    if DIALOG_FILTER:
        af = (f"aformat=channel_layouts=stereo,{DIALOG_FILTER},pan=mono|c0=FC,"
              f"atrim=start_sample={DIALOG_DELAY},asetpts=PTS-STARTPTS")
    else:
        af = "aformat=channel_layouts=stereo,pan=mono|c0=0.5*c0+0.5*c1"
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", movie_wav, "-af",
               f"{af},atrim=0:{dur:.4f},apad=whole_dur={dur:.4f}", "-c:a", "pcm_s16le", "-t", f"{dur:.4f}", out],
              timeout=900)


DF_LEAD, DF_FADE = 4.0, 0.05     # har bo'lak oldidan filtr «qizishi» uchun qo'shiladigan soniyalar; ulash joyidagi o'tish


async def deep_filter(src, od):
    """deep-filter bitta yadroda ishlaydi, shuning uchun ovoz yadrolar soniga bo'linib, birga tozalanadi va silliq ulanadi.
    Har bo'lak 4 s oldinroqdan boshlanadi (ortig'i tashlanadi). Qaytaradi: tozalangan fayl."""
    os.makedirs(od, exist_ok=True)
    out = os.path.join(od, os.path.basename(src))
    with wave.open(src) as w:
        sr, x = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    k = min(8, int(THREADS) if THREADS.isdigit() else 2, os.cpu_count() or 1, int(len(x) / sr / 12))
    if k < 2:
        await run([DEEP_FILTER, "-D", "-o", od, src], timeout=1500)
        return out
    lead, fade = int(DF_LEAD * sr), int(DF_FADE * sr)
    cuts = [len(x) * i // k for i in range(k + 1)]

    def put(path, y):
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(y.tobytes())

    async def part(i):
        a, b = max(0, cuts[i] - lead), min(len(x), cuts[i + 1] + fade)
        p, d = os.path.join(od, f"b{i}.wav"), os.path.join(od, f"t{i}")
        await asyncio.to_thread(put, p, x[a:b])
        await run([DEEP_FILTER, "-D", "-o", d, p], timeout=1500)
        with wave.open(os.path.join(d, f"b{i}.wav")) as w:
            y = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        y = np.pad(y[:b - a], (0, max(0, b - a - len(y))))
        return y[cuts[i] - a:]
    tasks = [asyncio.create_task(part(i)) for i in range(k)]
    try:
        parts = await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    res, up = np.zeros(len(x), np.float32), np.linspace(0.0, 1.0, fade, dtype=np.float32)
    for i, y in enumerate(parts):
        if i:
            y[:fade] *= up
        if i < k - 1:
            y[-fade:] *= up[::-1]
        res[cuts[i]:cuts[i] + len(y)] += y
    await asyncio.to_thread(put, out, np.clip(np.round(res), -32768, 32767).astype(np.int16))
    return out


async def isolate_voice(voice, dur):
    """voice (mono WAV) dan musiqa va shovqinni olib tashlaydi, joyiga yozadi. Bo'lmasa — False, fayl o'zgarmaydi."""
    if not os.path.exists(DEEP_FILTER):
        return False
    base = os.path.splitext(voice)[0]
    src, od = base + "_df.wav", base + "_df"
    try:
        await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", voice, "-ar", "48000", "-ac", "1", "-c:a",
                   "pcm_s16le", src], timeout=300)
        done = await deep_filter(src, od)
        tmp = base + "_toza.wav"
        await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", done, "-af",
                   f"aresample=44100,apad=whole_dur={dur:.4f}", "-c:a", "pcm_s16le", "-t", f"{dur:.4f}", tmp],
                  timeout=300)
        os.replace(tmp, voice)
        return True
    except (FFError, OSError) as e:
        log.warning("ovozni musiqadan tozalab bo'lmadi, eski usulda qoladi: %r", e)
        return False
    finally:
        shutil.rmtree(od, ignore_errors=True)
        if os.path.exists(src):
            os.remove(src)


def _read_mono16(path):
    with wave.open(path) as w:
        return w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


async def speech_probs(wav16):
    """Silero VAD (alohida jarayonda): har 32 ms da gap ehtimoli. Ishlamasa — None."""
    try:
        out, _ = await run([sys.executable, VAD_SCRIPT, wav16], timeout=900)
        d = json.loads(out)
        return float(d["hop"]), np.asarray(d["p"], dtype=np.float32)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("Silero VAD ishlamadi, balandlik bo'yicha aniqlanadi: %r", e)
        return None


def energy_probs(wav16, hop_s=0.032):
    """Zaxira usul: markazi ajratilgan ovozda gap atrofidagidan ancha baland — balandlik bo'yicha 0/1."""
    sr, x = _read_mono16(wav16)
    hop = max(1, int(sr * hop_s))
    n = len(x) // hop
    if n < 4:
        return hop_s, np.zeros(0, np.float32)
    db = 10 * np.log10((x[: n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-10)
    thr = max(float(np.percentile(db, 15)) + 10.0, float(np.percentile(db, 95)) - 22.0, -55.0)
    return hop / sr, (db >= thr).astype(np.float32)


def speech_segments(p, hop, thr=0.5, neg=0.35, min_speech=0.25, min_gap=0.35):
    """Ehtimollardan gap oraliqlari [[boshi, oxiri], ...] (soniya): thr dan oshsa boshlanadi, neg dan pastda
    min_gap davom etsa tugaydi (Silero'ning o'z usuli kabi)."""
    segs, start, last = [], None, 0.0
    for i, v in enumerate(p):
        t = i * hop
        if v >= thr:
            if start is None:
                start = t
            last = t + hop
        elif start is not None and v < neg and t - last >= min_gap:
            segs.append([start, last])
            start = None
    if start is not None:
        segs.append([start, last])
    return [[round(a, 3), round(b, 3)] for a, b in segs if b - a >= min_speech]


def speech_rms(wav16, segs):
    sr, x = _read_mono16(wav16)
    parts = [x[int(a * sr): int(b * sr)] for a, b in segs]
    parts = [q for q in parts if len(q)]
    if not parts:
        return -60.0
    y = np.concatenate(parts)
    return float(10 * np.log10(np.mean(y.astype(np.float64) ** 2) + 1e-12))


async def _toza(spec):
    out, _ = await run([sys.executable, TOZA_SCRIPT, json.dumps(spec)], timeout=900)
    return json.loads((out.decode("utf-8", "ignore").strip().splitlines() or ["{}"])[-1])


async def strip_original(movie, t0, dur, out):
    """Kino faylida bir nechta til bo'lsa: o'zbekcha yo'lakdan (belgisi bo'lmasa — birinchisi) boshqa tildagisiga mos asl
    tovush ayiriladi — ostidagi inglizcha gap ham, orqa fon ham ketadi. Mos yo'lak bo'lmasa — None."""
    js, _ = await run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                       "stream=channels,channel_layout:stream_tags=language,title", "-of", "json", movie], timeout=120)
    st = (json.loads(js or b"{}").get("streams") or [])[:5]
    if len(st) < 2:
        return None
    names = [" ".join(str(v) for v in (q.get("tags") or {}).values()).lower() for q in st]
    order = sorted(range(len(st)), key=lambda i: (not re.search(r"\buz|o.?zbek|узб", names[i]), i))
    center = all(has_center(int(q.get("channels") or 0), str(q.get("channel_layout") or "")) for q in st)
    mono = "pan=mono|c0=FC" if center else "aformat=channel_layouts=mono"
    base = os.path.splitext(out)[0]
    parts, clean = [f"{base}_y{i}.wav" for i in range(len(st))], base + "_ayrilgan.wav"
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{max(0.0, t0):.3f}", "-i", movie]
    for i, p in zip(order, parts):
        cmd += ["-map", f"0:a:{i}", "-vn", "-sn", "-dn", "-af",
                f"{mono},aresample=22050,atrim=0:{dur:.4f},apad=whole_dur={dur:.4f}", "-ar", "22050", "-ac", "1",
                "-c:a", "pcm_s16le", "-t", f"{dur:.4f}", p]
    try:
        await run(cmd, timeout=900)
        res = await _toza({"voice": parts[0], "refs": parts[1:], "out": clean})
        log.info("ovoz yo'laklari: %s — %s", ", ".join(names[i] or "?" for i in order), res.get("izoh"))
        if not res.get("ok"):
            return None
        await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", clean, "-af",
                   f"aresample=44100,apad=whole_dur={dur:.4f}", "-ac", "1", "-c:a", "pcm_s16le", "-t", f"{dur:.4f}", out],
                  timeout=300)
        return "asl tildagi yo'lak ayirildi"
    finally:
        for p in parts + [clean]:
            try:
                os.remove(p)
            except OSError:
                pass


async def plain_voice(movie_wav, total, src=None):
    """Sahnadan personajlar ovozi (mono WAV), gap oraliqlari, gap balandligi (dBFS) va oraliqlar aniq dublaj chegarasimi.
    Natija movie_wav yonida saqlanadi — faqat qo'shiq almashganda qayta hisoblanmaydi. src: (kino fayli, sahna boshi)."""
    base = os.path.splitext(movie_wav)[0]
    voice, meta, wav16 = base + "_voice.wav", base + "_voice.json", base + "_voice16.wav"
    st = os.stat(movie_wav)
    key = (f"{st.st_mtime_ns}:{st.st_size}:{total:.3f}:{DIALOG_FILTER}:{int(os.path.exists(DEEP_FILTER))}:"
           f"{src[0] if src else ''}:{float(src[1]) if src else 0:.3f}:toza{int(PLAIN_TOZA)}")
    try:
        with open(meta, encoding="utf-8") as f:
            m = json.load(f)
        if m.get("key") == key and os.path.exists(voice):
            return voice, m["segs"], float(m["rms"]), bool(m["aniq"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    how, tight = "", False
    if PLAIN_TOZA and src and src[0] and os.path.exists(src[0]):
        try:
            how = await strip_original(src[0], float(src[1]), total, voice) or ""
        except (FFError, ValueError) as e:
            log.warning("asl tildagi yo'lakni ayirib bo'lmadi: %r", e)
    if not how and src and src[0] and os.path.exists(src[0]):
        try:
            if await center_channel(src[0], float(src[1]), total, voice):
                how = "5.1 markaz kanali"
        except FFError as e:
            log.warning("markaz kanalini olib bo'lmadi: %r", e)
    if not how:
        await center_extract(movie_wav, total, voice)
        how = "stereo markazi" if DIALOG_FILTER else "mono"
    try:
        await voice_to_wav(voice, wav16)
        pr = await speech_probs(wav16)
        if pr is None:
            hop, p = energy_probs(wav16)
            how += ", balandlik bo'yicha"
        else:
            hop, p = pr
            how += ", Silero VAD"
        segs = speech_segments(p, hop)
        if segs and await isolate_voice(voice, total):   # gap joylari topilgach: endi faqat odam ovozi qoladi
            how += ", musiqadan tozalandi"
            await voice_to_wav(voice, wav16)
        if segs and PLAIN_TOZA:      # dublajdan ancha past gaplar (asl til) — jim
            try:
                res = await _toza({"voice": voice, "segs": segs})
                if res.get("spans"):
                    segs, tight = [tuple(q) for q in res["spans"]], True
                    how += f", faqat dublaj (asl til ostida: {res.get('over', 0) * 100:.0f}%)"
            except (FFError, ValueError) as e:
                log.warning("past ovozdagi asl gapni ajratib bo'lmadi: %r", e)
        rms = speech_rms(wav16, segs)
    finally:
        try:
            os.remove(wav16)
        except OSError:
            pass
    try:
        with open(meta, "w", encoding="utf-8") as f:
            json.dump({"key": key, "segs": segs, "rms": rms, "aniq": tight, "how": how}, f)
    except OSError:
        pass
    log.info("personajlar ovozi: %s — %d ta gap, jami %.0f s, %.1f dBFS", how, len(segs),
             sum(b - a for a, b in segs), rms)
    return voice, segs, rms, tight


def write_envelope(path, total, segs, inside, outside, pad=(0.15, 0.25), ramp=(0.08, 0.25), join=0.4, sr=ENV_SR):
    """Gap oraliqlarida `inside`, qolgan joyda `outside` bo'lgan silliq balandlik egri chizig'i (mono 16-bit WAV).
    pad — gapdan oldin/keyin zaxira, ramp — o'tish davomiyligi, join — shundan yaqin gaplar bitta deb olinadi."""
    spans = []
    for a, b in sorted(segs):
        a, b = max(0.0, a - pad[0]), min(total, b + pad[1])
        if b <= a:
            continue
        if spans and a - spans[-1][1] < join + ramp[0] + ramp[1]:
            spans[-1][1] = max(spans[-1][1], b)
        else:
            spans.append([a, b])
    n = int((total + 1.0) * sr)
    if spans:
        xp, fp = [], []
        for a, b in spans:
            xp += [a - ramp[0], a, b, b + ramp[1]]
            fp += [outside, inside, inside, outside]
        env = np.interp(np.arange(n, dtype=np.float64) / sr, xp, fp, left=outside, right=outside)
    else:
        env = np.full(n, outside, dtype=np.float64)
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(np.round(np.clip(env, 0.0, 1.0) * 32767).astype(np.int16).tobytes())
    return path


def pitch_filter(ratio, total):
    """Ovoz ohangini ratio barobar ko'taradi (yoki tushiradi), davomiyligi va lab harakatiga mosligi saqlanadi.
    atempo ovozni ~16 ms erta chiqaradi (o'lchangan, uzun videoda ham o'zgarmaydi) — adelay shuni qoplaydi."""
    if abs(ratio - 1.0) < 0.005:
        return ""
    sr = int(round(44100 * ratio))
    return (f"aresample=44100,asetrate={sr},aresample=44100,atempo={44100 / sr:.7f},adelay=16:all=1,"
            f"apad=whole_dur={total:.4f},atrim=0:{total:.4f},")


async def plain_voice_mix(video_path, movie_wav, total, out, music, target=TARGET_LUFS, src=None, pitch=1.0):
    """Qo'shiq (doim bir xil, gap paytida PLAIN_DUCK_DB ga past) + faqat gap paytidagi personajlar ovozi.
    pitch — ovoz ohangi necha barobar ko'tariladi (1 — aslicha)."""
    voice, segs, vrms, tight = await plain_voice(movie_wav, total, src)
    base = os.path.splitext(out)[0]
    edge = dict(pad=(0.0, 0.0), ramp=(0.03, 0.10), join=0.0) if tight else dict(pad=(0.15, 0.25), ramp=(0.08, 0.25), join=0.4)
    gate = write_envelope(base + "_gate.wav", total, segs, 1.0, 0.0, **edge)
    duck = write_envelope(base + "_duck.wav", total, segs, 10 ** (-PLAIN_DUCK_DB / 20.0), 1.0,
                          pad=(0.15, 0.3), ramp=(0.35, 0.9), join=1.2)
    try:
        vg = max(-12.0, min(24.0, PLAIN_VOICE_RMS - vrms)) if segs else 0.0
        mg = await music_gain(music, total, PLAIN_MUSIC_LUFS,
                              max(-40.0, min(20.0, PLAIN_MUSIC_RMS - float(music.get("rms", -20.0)))))
        fade_out = max(0.0, total - 0.35)
        # kirishlar: [0] personajlar ovozi, [1] qo'shiq, [2] gap «darvozasi», [3] qo'shiq pasayishi
        fc = (
            f"[0:a]aformat=sample_fmts=fltp:channel_layouts=mono,highpass=f=90,lowpass=f=8000,{pitch_filter(pitch, total)}"
            f"volume={vg:.1f}dB,{VOICE_CLEAR}[v0];"
            "[2:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=mono[g];"
            f"[v0][g]amultiply,pan=stereo|c0=c0|c1=c0,afade=t=in:st=0:d=0.04,afade=t=out:st={fade_out:.3f}:d=0.35[vo];"
            f"[1:a]atrim=start={float(music.get('start', 0)):.2f},asetpts=PTS-STARTPTS,aresample=44100,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,volume={mg:.1f}dB,{MUSIC_ROOM},"
            f"afade=t=in:st=0:d=1.5,afade=t=out:st={max(0.0, total - 2.5):.2f}:d=2.5,atrim=end={total:.3f}[mu0];"
            "[3:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=mono,pan=stereo|c0=c0|c1=c0[k];"
            "[mu0][k]amultiply[mu];"
            f"[vo][mu]amix=inputs=2:duration=first:normalize=0,{LIMITER}[a]"
        )
        inputs = [([], voice), (["-stream_loop", "-1"], music["path"]), ([], gate), ([], duck)]
        await _mix_encode(video_path, inputs, fc, total, out, target, -10.0, 14.0)
        log.info("oddiy video ovozi: personajlar %+.1f dB (ohangi ×%.2f), qo'shiq %+.1f dB (gapda −%.1f dB)", vg, pitch, mg,
                 PLAIN_DUCK_DB)
    finally:
        for f in (gate, duck):
            try:
                os.remove(f)
            except OSError:
                pass


async def voice_swap_mix(video_path, movie_wav, total, out, pitch, target=TARGET_LUFS, src=None):
    """Qo'shiqsiz: videoning o'z foni (musiqasi, shovqini) o'zgarmaydi, faqat odam ovozining ohangi almashadi."""
    voice, segs, _, tight = await plain_voice(movie_wav, total, src)
    if not segs:
        raise RuntimeError("videoda gap topilmadi")
    base = os.path.splitext(movie_wav)[0]
    speech, fon = base + "_gap.wav", base + "_fon.wav"
    gate = os.path.splitext(out)[0] + "_gate.wav"
    try:
        await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", movie_wav, "-af",
                   f"pan=mono|c0=0.5*c0+0.5*c1,aresample=44100,apad=whole_dur={total:.4f}", "-c:a", "pcm_s16le", "-t",
                   f"{total:.4f}", speech], timeout=600)
        if not await isolate_voice(speech, total):
            raise RuntimeError("ovozni fondan ajratib bo'lmadi")
        res = await _toza({"mix": movie_wav, "speech": speech, "voice": voice, "segs": segs, "out": fon})
        edge = dict(pad=(0.0, 0.0), ramp=(0.03, 0.10), join=0.0) if tight else dict(pad=(0.15, 0.25), ramp=(0.08, 0.25), join=0.4)
        write_envelope(gate, total, segs, 1.0, 0.0, **edge)
        fc = (f"[0:a]aformat=sample_fmts=fltp:channel_layouts=mono,{pitch_filter(pitch, total)}volume={res['gain']:.4f}[v0];"
              "[2:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=mono[g];"
              "[v0][g]amultiply,pan=stereo|c0=c0|c1=c0[vo];"
              f"[1:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,apad=whole_dur={total:.4f}[fo];"
              f"[fo][vo]amix=inputs=2:duration=first:normalize=0,{LIMITER}[a]")
        await _mix_encode(video_path, [([], voice), ([], fon), ([], gate)], fc, total, out, target, -10.0, 14.0)
        log.info("faqat ovoz ohangi almashdi (×%.2f), fon o'zgarmadi", pitch)
    finally:
        for f in (speech, fon, gate):
            if os.path.exists(f):
                os.remove(f)


async def split_ready(path, folder, total):
    """Foydalanuvchi yuborgan tayyor video: tasvir (H.264 bo'lsa — nusxa, aks holda bir marta kodlanadi) va ovoz (WAV)."""
    out, _ = await run(["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries", "stream=codec_name,pix_fmt",
                        "-of", "json", path], timeout=120)
    s = (json.loads(out or b"{}").get("streams") or [{}])[0]
    cv, cb = os.path.join(folder, "tayyor.mp4"), os.path.join(folder, "tayyor_bg.wav")
    if s.get("codec_name") == "h264" and s.get("pix_fmt") == "yuv420p":
        enc = ["-c:v", "copy"]
    else:
        enc = ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-c:v", "libx264", "-preset", FINAL_PRESET, "-crf",
               "18", "-threads", ENC_THREADS]
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", path, "-map", "0:V:0", "-an", *enc, "-movflags", "+faststart",
               cv, "-map", "0:a:0", "-vn", "-af",
               f"aresample=44100:async=1:first_pts=0,aformat=channel_layouts=stereo,apad=whole_dur={total:.4f}",
               "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", "-t", f"{total:.4f}", cb], timeout=max(900.0, total * 20))
    return cv, cb


async def plain_mux(video_path, movie_wav, total, out, music=None, size=None, target=TARGET_LUFS, music_rel_db=None,
                    src=None, pitch=1.0):
    """Oddiy video. Qo'shiq bo'lsa — plain_voice_mix: qo'shiq doim bir xil, faqat personajlar gapirganda biroz
    pasayadi; kinodan faqat personajlar ovozi qoladi (orqa fon eshitilmaydi). Qo'shiqsiz (yoki PLAIN_BG=1, yoki
    ajratish ishlamasa) — eski usul: kino ovozi to'liq. Video nusxalanadi (qayta kodlanmaydi).
    music: {"path", "start", "rms"}; src: (kino fayli, sahna boshi) — 5.1 kinoda markaz kanalini olish uchun.
    pitch: ovoz ohangi (PLAIN_PITCH — o'zgartirilgan, 1 — aslicha). Eski usulda kinoning butun ovoziga qo'llanadi."""
    total = float(total)
    if music and not PLAIN_BG:
        try:
            await plain_voice_mix(video_path, movie_wav, total, out, music, target, src, pitch)
            return {"width": size or SIZE, "height": frame_h(size), "duration": total}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("personajlar ovozini ajratib bo'lmadi — eski usulda aralashtiriladi: %r", e)
    elif abs(pitch - 1.0) >= 0.005:
        try:
            await voice_swap_mix(video_path, movie_wav, total, out, pitch, target, src)
            return {"width": size or SIZE, "height": frame_h(size), "duration": total}
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("faqat ovozni almashtirib bo'lmadi — butun tovush ohangi almashadi: %r", e)
    rel = PLAIN_MUSIC_DB if music_rel_db is None else float(music_rel_db)
    mv = max(-12.0, min(24.0, -20.0 - wav_rms_db(movie_wav)))
    fade_out = max(0.0, total - 0.35)
    # kirishlar: [0] kino ovozi, [1] musiqa
    fc = (f"[0:a]aformat=sample_fmts=fltp:channel_layouts=stereo,{pitch_filter(pitch, total)}volume={mv:.1f}dB,"
          f"afade=t=in:st=0:d=0.04,afade=t=out:st={fade_out:.3f}:d=0.35")
    if music:
        mg = max(-40.0, min(20.0, (-20.0 + rel) - float(music.get("rms", -20.0))))
        fc += (
            ",asplit=2[mv][sc];"
            f"[1:a]atrim=start={float(music.get('start', 0)):.2f},asetpts=PTS-STARTPTS,aresample=44100,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,volume={mg:.1f}dB,"
            f"afade=t=in:st=0:d=1.5,afade=t=out:st={max(0.0, total - 2.5):.2f}:d=2.5,atrim=end={total:.3f}[mu0];"
            "[mu0][sc]sidechaincompress=threshold=0.08:ratio=2:attack=60:release=800[mua];"
            "[mv][mua]amix=inputs=2:duration=first:normalize=0,"
        )
    else:
        fc += ","
    fc += f"{LIMITER}[a]"
    inputs = [([], movie_wav)]
    if music:
        inputs.append((["-stream_loop", "-1"], music["path"]))
    await _mix_encode(video_path, inputs, fc, total, out, target, -10.0, 14.0)
    return {"width": size or SIZE, "height": frame_h(size), "duration": total}


async def swap_audio(video_src, audio_src, out):
    """video_src ning videosi (nusxa) + audio_src ning ovozi (nusxa) → out. Faqat musiqa almashganda 9:16 variantni
    qaytadan kodlamaslik uchun: daqiqalar o'rniga bir necha soniya."""
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", video_src, "-i", audio_src, "-map", "0:v:0",
               "-map", "1:a:0", "-c", "copy", "-shortest", "-movflags", "+faststart", out], timeout=600)


def vertical_dims(size):
    vh = int(round(size * 16 / 9 / 2)) * 2
    return size, vh, (vh - frame_h(size)) // 2


async def make_vertical(square_mp4, out, total=60.0, size=None, plain=False, mb=None):
    """9:16 (Reels) variant: kvadrat video o'rtada, orqasida uning xiralashtirilgan nusxasi.
    plain=True — effektsiz: tepada va pastda shunchaki qora maydon."""
    size = size or SIZE
    vw, vh, top = vertical_dims(size)
    mr = video_maxrate(total, mb)
    cw, ch = int(size * 0.47) // 2 * 2, int(size * 0.83) // 2 * 2
    if plain:
        fc = f"[0:v]pad={vw}:{vh}:0:{top}:black,format=yuv420p[v]"
    else:
        # fonni kichraytirib xiralashtirish → kattalashtirish: chiroyli va juda arzon
        fc = (f"[0:v]split=2[va][vb];[va]crop={cw}:{ch}:(iw-{cw})/2:0,scale=144:256,boxblur=4:1,"
              f"scale={vw}:{vh}:flags=bilinear,eq=brightness=-0.12:saturation=0.8[bg];[bg][vb]overlay=0:{top},"
              "setsar=1,format=yuv420p[v]")
    await run([
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_threads", THREADS, "-filter_complex_threads", THREADS,
        "-i", square_mp4, "-filter_complex", fc, "-map", "[v]", "-map", "0:a:0",
        "-c:v", "libx264", "-preset", FINAL_PRESET, *x264_opts(), "-crf", CRF, "-maxrate", f"{mr}k",
        "-bufsize", f"{2 * mr}k", "-profile:v", "high", "-threads", ENC_THREADS, "-c:a", "copy",
        "-movflags", "+faststart", out,
    ], timeout=1800)
    return {"width": vw, "height": vh}


async def shrink(src, out, total, mb=None):
    """Katta videoni oddiy Telegram bot chegarasiga (MAX_MB) sig'adigan qilib qayta siqadi (zaxira yo'l)."""
    mr = video_maxrate(total, mb or MAX_MB)
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-threads", THREADS, "-i", src, "-map", "0:v:0",
               "-map", "0:a:0?", "-c:v", "libx264", "-preset", FINAL_PRESET, *x264_opts(), "-crf", f"{float(CRF) + 2:g}",
               "-maxrate", f"{mr}k", "-bufsize", f"{2 * mr}k", "-pix_fmt", "yuv420p", "-profile:v", "high",
               "-threads", ENC_THREADS, "-c:a", "copy", "-movflags", "+faststart", out],
              timeout=max(900.0, float(total) * 20))


async def thumb(src, out, at=1.0):
    """Telegram uchun kichik muqova rasmi (katta video MTProto orqali yuborilganda)."""
    await run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", f"{at:.2f}", "-i", src, "-frames:v", "1",
               "-vf", "scale=320:-2", "-q:v", "4", out], timeout=60)
    return out


# ---------------- 4K qilish (kattalashtirish + tiniqlashtirish) ----------------

UP_KBPS = int(os.environ.get("UPSCALE_KBPS", "18000"))   # 4K video bitreyti chegarasi (kbit/s)
UP_PRESET = os.environ.get("UPSCALE_PRESET", "veryfast")
UP_CRF = os.environ.get("UPSCALE_CRF", "18")
# Kattalashtirishdan oldin yengil shovqin tozalash (siqish «kvadratchalari» kattalashib ketmasin), keyin tiniqlashtirish
UP_DENOISE = os.environ.get("UPSCALE_DENOISE", "hqdn3d=1.5:1.2:4:4")
# avvalgi «unsharp=5:5:0.9» bilan deyarli bir xil, lekin bir necha barobar arzon 3x3 yadro
UP_SHARPEN = os.environ.get("UPSCALE_SHARPEN", "convolution=0m='-1 -1 -1 -1 17 -1 -1 -1 -1':0rdiv=0.111111")
# Xotirani tejaydigan x264 sozlamasi. Eskisi (lookahead 10, B-kadrlar, 2 oqim) 4K da 530–870 MB yerdi va 512 MB li
# bepul serverni o'chirib qo'yardi; bu sozlama: 2160x2160 ~160 MB, 3840x2160 ~240 MB, sifati deyarli o'sha (SSIM 0.997)
UP_X264 = os.environ.get("UPSCALE_X264", "rc-lookahead=0:mbtree=0:bframes=0:ref=1:sync-lookahead=0:subme=0")


async def video_info(path):
    """Videoning ko'rinadigan eni/bo'yi (telefon aylantirishi hisobga olinadi), kadr tezligi va uzunligi."""
    out, _ = await run([
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,r_frame_rate:stream_tags=rotate:stream_side_data=rotation:format=duration",
        "-of", "json", path,
    ], timeout=180)
    j = json.loads(out or b"{}")
    s = (j.get("streams") or [{}])[0]
    w, h = int(s.get("width") or 0), int(s.get("height") or 0)
    rot = 0
    try:
        rot = int(float((s.get("tags") or {}).get("rotate") or 0))
    except ValueError:
        pass
    for sd in s.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(float(sd["rotation"]))
            except (TypeError, ValueError):
                pass
    if abs(rot) % 180 == 90:
        w, h = h, w
    fps = 0.0
    try:
        a, b = (s.get("r_frame_rate") or "0/1").split("/")
        fps = float(a) / float(b) if float(b) else 0.0
    except ValueError:
        pass
    dur = float((j.get("format") or {}).get("duration") or 0)
    return {"width": w, "height": h, "fps": fps, "duration": dur}


def dims_4k(w, h, long_side=3840, short_side=2160):
    """4K o'lchami: gorizontal → 3840x2160 ichiga, vertikal → 2160x3840 ichiga, kvadrat → 2160x2160.
    long_side/short_side bilan boshqa o'lcham (masalan, 2K: 2560/1440). Qaytaradi (eni, bo'yi, koeffitsient)."""
    if not w or not h:
        return 0, 0, 0.0
    f = min(long_side / w, short_side / h) if w >= h else min(short_side / w, long_side / h)
    return int(round(w * f / 2)) * 2, int(round(h * f / 2)) * 2, f


def trim_memory():
    """Botning bo'shagan, lekin hali ushlab turgan xotirasini tizimga qaytaradi (og'ir ffmpeg ishidan oldin)."""
    try:
        import ctypes
        import gc
        gc.collect()
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def mem_room():
    """Konteynerda yana qancha xotira bor (bayt): chegara − qaytarib olinmaydigan (anon) xotira. Bilinmasa — None.
    Fayl keshi hisobga olinmaydi: tizim uni kerak bo'lganda o'zi bo'shatadi."""
    try:
        if os.path.exists("/sys/fs/cgroup/memory.max"):                     # cgroup v2
            lim = open("/sys/fs/cgroup/memory.max").read().strip()
            if not lim.isdigit():
                return None
            stat = dict(x.split()[:2] for x in open("/sys/fs/cgroup/memory.stat") if len(x.split()) >= 2)
            used = int(stat.get("anon", 0)) + int(stat.get("shmem", 0)) + int(stat.get("kernel_stack", 0))
            return int(lim) - used
        base = "/sys/fs/cgroup/memory/"
        if os.path.exists(base + "memory.limit_in_bytes"):                  # cgroup v1
            lim = int(open(base + "memory.limit_in_bytes").read().strip())
            if lim > 1 << 45:
                return None
            stat = dict(x.split()[:2] for x in open(base + "memory.stat") if len(x.split()) >= 2)
            return lim - int(stat.get("total_rss", stat.get("rss", 0)))
    except (OSError, ValueError):
        return None
    return None


async def upscale_4k(src, out, W, H, total, fps=0.0, on_progress=None):
    """Videoni W×H (4K) ga kattalashtiradi: yengil shovqin tozalash → tiniqlashtirish → lanczos kattalashtirish.
    60 kadr/s videolar 30 ga tushiriladi (bepul serverda 2 barobar tezroq, ko'zga farqi kam)."""
    # tiniqlashtirish kattalashtirishdan OLDIN (kichik kadrda) — 2 barobar tezroq, natija deyarli bir xil
    vf = [x for x in (UP_DENOISE if UP_DENOISE.strip() not in ("", "0", "off") else "",
                      UP_SHARPEN if UP_SHARPEN.strip() not in ("", "0", "off") else "",
                      f"scale={W}:{H}:flags=lanczos") if x]
    if fps > 31:
        vf.insert(0, "fps=30")
    vf.append("format=yuv420p")
    # hamma joyda 1 oqim: har bir qo'shimcha oqim 4K kadrlarni xotirada ushlab turadi
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-filter_threads", "1", "-threads", "1", "-i", src,
           "-map", "0:v:0", "-map", "0:a:0?", "-vf", ",".join(vf),
           "-c:v", "libx264", "-preset", UP_PRESET, "-crf", UP_CRF, "-maxrate", f"{UP_KBPS}k",
           "-bufsize", f"{2 * UP_KBPS}k", "-profile:v", "high", "-level", "5.1",
           *(["-x264-params", UP_X264] if UP_X264.strip() else []), "-threads", "1",
           "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out]
    await run_progress(cmd, total, on_progress or (lambda s: None), timeout=max(3600.0, float(total) * 150))
    return {"width": W, "height": H}
