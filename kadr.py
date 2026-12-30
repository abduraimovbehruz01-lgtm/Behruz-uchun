"""Kinoni KO'RISH: matn yozishdan oldin (watch), matnni tekshirishda (check_text) va kadr tanlashda (match). Lahzalar ro'yxati kinoning faqat ovozidan yozilgan, shuning uchun gapi kam
sahnalarda (jang, quvish) vaqtlar adashadi va kadr diktor gapiga mos kelmaydi. Bu yerda:
1) butun kinoning kalit kadrlari kichik rasm qilib olinadi (bitta o'qish);
2) Gemini butun kino varaqlarini ko'rib, har gapga mos joylarni topadi;
3) shu joylarning hamma kadrlarini ko'rib, har gapga kerakli sondagi aniq kadrlarni tanlaydi.
Har qanday xatoda eski tartib (matn bo'yicha taxminiy joy) qoladi — video baribir yasaladi."""
import asyncio
import base64
import bisect
import glob
import logging
import os
import re
import shutil

import numpy as np

import gemini
import video
import yozuv

log = logging.getLogger("kadr")
W, H = 200, 250            # kichik kadr (4:5) — tomoshabin ko'radigan qirqim bilan bir xil
PER_SHEET, COLS = 24, 6
MAX_FRAMES = 720           # 1-bosqichda ko'rsatiladigan kadrlar (30 varaq)
NEAR = 14.0                # 2-bosqich: topilgan joyning ikki yonidan shuncha soniya
END = 0.93                 # oxirgi titrlar olinmaydi
MIN_LUMA = 12.0

FIND_SCHEMA = {"type": "OBJECT", "properties": {"gaplar": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"n": {"type": "INTEGER"}, "korinishi": {"type": "STRING"},
                                     "kadrlar": {"type": "ARRAY", "items": {"type": "INTEGER"}}},
    "required": ["n", "korinishi", "kadrlar"]}}}, "required": ["gaplar"]}
WATCH_SCHEMA = {"type": "OBJECT", "properties": {
    "asl_nomi": {"type": "STRING"}, "yil": {"type": "STRING"}, "ishonch": {"type": "INTEGER"},
    "qahramonlar": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "ism": {"type": "STRING"}, "kim": {"type": "STRING"}}, "required": ["ism", "kim"]}},
    "qisqacha": {"type": "STRING"},
    "lahzalar": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "kadr": {"type": "INTEGER"}, "voqea": {"type": "STRING"}, "ball": {"type": "INTEGER"}},
        "required": ["kadr", "voqea", "ball"]}}},
    "required": ["asl_nomi", "ishonch", "qahramonlar", "qisqacha", "lahzalar"]}
CHECK_SCHEMA = {"type": "OBJECT", "properties": {"gaplar": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"n": {"type": "INTEGER"}, "korinishi": {"type": "STRING"},
                                     "togri": {"type": "BOOLEAN"}, "sabab": {"type": "STRING"},
                                     "yangi": {"type": "STRING"},
                                     "kadrlar": {"type": "ARRAY", "items": {"type": "INTEGER"}}},
    "required": ["n", "korinishi", "togri", "yangi", "kadrlar"]}}}, "required": ["gaplar"]}
PICK_SCHEMA = {"type": "OBJECT", "properties": {"gaplar": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"n": {"type": "INTEGER"}, "kadrlar": {"type": "ARRAY", "items": {"type": "INTEGER"}}},
    "required": ["n", "kadrlar"]}}}, "required": ["gaplar"]}


async def index(movie, outdir, duration):
    """Butun kinoning kalit kadrlari: [(vaqt, rasm fayli), ...] vaqt bo'yicha."""
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir)
    crop = video._crop(W).split(",scale=")[0]
    _, err = await video.run([
        "ffmpeg", "-nostdin", "-v", "info", "-nostats", "-threads", video.THREADS, "-skip_frame", "nokey",
        "-t", f"{duration * END:.2f}", "-copyts", "-i", movie, "-map", "0:V:0", "-an", "-sn",
        "-vf", f"{crop},scale={W}:{H}:flags=bilinear,setsar=1,showinfo", "-fps_mode", "passthrough", "-q:v", "4",
        os.path.join(outdir, "%06d.jpg")], timeout=3600)
    times = [float(x) for x in re.findall(r"pts_time:\s*(-?[\d.]+)", err.decode("utf-8", "ignore"))]
    files = sorted(glob.glob(os.path.join(outdir, "*.jpg")))
    if not files or abs(len(files) - len(times)) > 2:
        raise RuntimeError(f"kadrlar soni mos emas: {len(files)} / {len(times)}")
    return sorted(zip(times, files))


def _img(path):
    from PIL import Image
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"))


def _good(items):
    """Qop-qora, reklama yoki titrli kadrlarni olib tashlaydi. Qaytaradi [(vaqt, kadr)]."""
    fr = [(t, _img(p)) for t, p in items]
    bad = yozuv.bad_frames([f for _, f in fr])
    return [x for i, x in enumerate(fr) if i not in bad and float(x[1].mean()) >= MIN_LUMA]


def _part(frames, first):
    return {"inline_data": {"mime_type": "image/jpeg",
                            "data": base64.b64encode(yozuv.sheet(frames, COLS, first)).decode()}}


def _ts(t):
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def _numbers(data, key, n_max):
    """{gap raqami (0 dan): [kadr raqamlari (0 dan)]} — takrorsiz, chegaradan chiqmagan."""
    res = {}
    for x in data.get(key) or []:
        try:
            ks = [int(k) - 1 for k in x.get("kadrlar") or []]
            res[int(x["n"]) - 1] = list(dict.fromkeys(k for k in ks if 0 <= k < n_max))
        except (TypeError, ValueError, KeyError):
            continue
    return res


MODEST = "- Never use frames or events with nudity, undressing, intimate caressing or bed scenes."


def _about(job):
    chars = "; ".join(f"{c['ism']} — {c['kim']}" for c in (job.characters or [])[:20])
    return ((f"Movie: «{job.title or job.name}».\n" if job.title or job.name else "")
            + (f"What happens (made by listening only): {job.summary[:2500]}\n" if job.summary else "")
            + (f"Characters: {chars}\n" if chars else "")
            + (gemini.MEN_NOTE + f"The hero («men») is: {job.hero}.\n" if job.style == "men" else ""))


def find_prompt(job, texts):
    mom = "\n".join(f"{_ts(m['t'])} — {m['voqea'][:220]}" for m in (job.moments or [])[:140])
    return (
        "Above are numbered frames of a whole movie in chronological order (the yellow number is in the top left corner; the "
        "movie time of every sheet is written before it). A narrator tells the story below and pictures from the movie "
        "must show EXACTLY what is being said at that moment.\n" + _about(job)
        + (f"Moments noted by listening to the sound (times may be wrong, trust the pictures):\n{mom}\n" if mom else "")
        + "\nNARRATION:\n" + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
        + "\n\nFor EVERY sentence: \"n\" — its number; \"korinishi\" — in a few words what the viewer must see (who, where, "
        "what action or object); \"kadrlar\" — 2–4 frame numbers from the places of the movie where exactly this is seen, the best "
        "first, preferably from different places of the same event.\n"
        "- The place, the persons and the action or object of the sentence must match: if the sentence says a train, a "
        "creature or a hospital, find the frames with that train, creature or hospital. Look through all the sheets.\n"
        "- Work out who is who from the story and the faces, and keep it consistent.\n"
        "- If the thing itself is not in any frame, take the frames of the same event right before or after it, with the "
        "person the sentence is about. Never take an unrelated person or place.\n"
        "- For general sentences take the person spoken about, not from the last 15% of the movie.\n" + MODEST)


def watch_prompt(job):
    mom = "\n".join(f"{_ts(m['t'])} — {m['voqea'][:300]}" for m in (job.moments or [])[:140])
    chars = "; ".join(f"{c['ism']} — {c['kim']}" for c in (job.characters or [])[:25])
    return (
        "Above are numbered frames of a whole movie in chronological order (the yellow number is in the top left corner; the "
        f"movie time of every sheet is written before it). Title or file name given by the user: «{job.name or ''}».\n"
        "Below are notes made by someone who only LISTENED to the movie and saw nothing: they often confuse who is who, the "
        "sex of the characters, places and actions.\n"
        f"Summary by ear: {(job.summary or '')[:2500]}\nCharacters by ear: {chars}\nMoments by ear:\n{mom}\n\n"
        "Look at the pictures, connect them with what was heard and correct the notes. Answer in Uzbek (Latin script):\n"
        "- \"asl_nomi\", \"yil\", \"ishonch\": the original (English) title and year if you recognise the movie by the actors, "
        "pictures and names, and your certainty 0–10 (empty title and 0 if you do not);\n"
        "- \"qahramonlar\": the characters: \"ism\"; \"kim\" — man or woman, how he or she looks, role, relation to others. The one who is "
        "on the screen most is usually the main hero: put him or her first and write «bosh qahramon»;\n"
        "- \"qisqacha\": 6–10 sentences: what really happens in the movie from beginning to end, with the right names;\n"
        "- \"lahzalar\": 40–70 moments in chronological order over the WHOLE movie: \"kadr\" — the number of the frame where it is "
        "seen; \"voqea\" — 1–3 sentences: who does what, where, with what, why; first of all what is VISIBLE in the picture (action, "
        "place, object), then what is said, taken from the notes; \"ball\" — how gripping it is, 1–10 (be strict).\n"
        "Write nothing that is neither seen nor heard. If you are not sure who a person is, describe the person instead of guessing a name.")


def check_prompt(job, texts):
    return (
        "Above are numbered frames of a whole movie in chronological order (the yellow number is in the top left corner; the "
        "movie time of every sheet is written before it). Below is an Uzbek teaser voice-over written for this movie. While it is "
        "read, frames of exactly what is being said will be on the screen, so every sentence must be true and visible.\n" + _about(job)
        + "Moments of the movie:\n" + "\n".join(f"{_ts(m['t'])} — {m['voqea'][:260]}"
                                                   for m in gemini.teaser_moments(job.moments or [], job.duration)[:140])
        + "\n\nVOICE-OVER:\n" + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(texts))
        + "\n\nFor EVERY sentence:\n"
        "- \"korinishi\": what the viewer must see (who, where, what action or object);\n"
        "- \"togri\": false if the sentence contradicts the movie (wrong person, sex, profession, place, object or event) or tells an "
        "event that is not in any frame and not in the moments; true if it is right, also for general sentences about the hero;\n"
        "- \"sabab\": what is wrong (in Uzbek);\n"
        "- \"yangi\": only if togri is false — a new sentence in the same lively spoken Uzbek, about the same length, telling a "
        "real and clearly visible event that fits between its neighbours; otherwise an empty string. The whole text with your replacements "
        "must remain one connected story about the same hero, without repetitions. The last sentence must stay "
        + ("a concrete surprising fact or event" if job.style == "men" else
           "a concrete event broken off half-way at the most exciting point") + ": no question, no comment, never the ending of the movie, no movie title. An empty cliffhanger such as «Va ostonada esa…» is wrong if nothing like that is seen;\n"
        f"- New sentences and frames must not be from after {_ts(job.duration * 0.85)} (the ending is a secret);\n"
        "- \"kadrlar\": 2–4 frame numbers where the sentence (the new one, if you replaced it) is really seen, the best first, "
        "from different shots.\n"
        "- Do not touch sentences that are right.\n" + MODEST)


def pick_prompt(job, texts, need):
    return (
        "Above, for every sentence of a movie narration there is a sheet of candidate frames (the yellow number is in the top left "
        "corner). The frames shown on the screen must match what the narrator is saying.\n" + _about(job)
        + "\nNARRATION (in brackets — how many frames are needed):\n"
        + "\n".join(f"{i + 1}. {t} [{need[i]}]" for i, t in enumerate(texts))
        + "\n\nFor EVERY sentence choose frames ONLY from its own sheet: \"n\" — the sentence number, \"kadrlar\" — the frame "
        "numbers in the order they should be shown: the needed quantity plus 2 spare ones at the end.\n"
        "- First of all the frames where the person, place, action or object of the sentence is really visible; the order "
        "follows the words of the sentence (what is said first is shown first).\n"
        "- Never choose a frame with a different person or place than the sentence is about; fewer frames are better than wrong ones.\n"
        + MODEST + "\n"
        "- Of two equal frames prefer the clear, bright and sharp one. Do not choose nearly identical frames.")


async def _ask(gem, session, parts, schema):
    return await gem.generate_json(session, parts, schema, temperature=0.1, timeout=180, budget=400, max_wait=90,
                                   prefer_strong=True)


def _thin(items, n):
    """Vaqt bo'yicha bir tekis siyraklashtiradi (ko'pi bilan n ta)."""
    if len(items) <= n:
        return items
    lo, hi = items[0][0], items[-1][0]
    step, res, nxt = (hi - lo) / n, [], lo
    for x in items:
        if x[0] >= nxt:
            res.append(x)
            nxt = max(nxt + step, x[0] + step * 0.5)
    return res[:n]


def candidates(items, places, limit=PER_SHEET):
    """Topilgan joylar atrofidagi hamma kalit kadrlar; joylarga navbat bilan teng o'rin beriladi."""
    times = [t for t, _ in items]
    groups = []
    for p in places:
        a, b = bisect.bisect_left(times, p - NEAR), bisect.bisect_right(times, p + NEAR)
        # tez almashadigan (0,8 s dan qisqa) kadr emas — ekranda 2 soniya boshqa narsa ko'rinib qolmasin
        ks = [k for k in range(a, b) if k + 1 >= len(items) or times[k + 1] - times[k] >= 0.8] or list(range(a, b))
        groups.append(sorted(ks, key=lambda k: abs(times[k] - p)))
    res = []
    while any(groups) and len(res) < limit:
        for g in groups:
            while g:
                k = g.pop(0)
                if k not in res:
                    res.append(k)
                    break
    return [items[k] for k in sorted(res[:limit])]


def _small(f):
    g = f.mean(axis=2)[25:225]                       # 4:5 kadrning qora hoshiyasi hisobga kirmasin
    return g.reshape(20, 10, 20, 10).mean(axis=(1, 3))


def similar(a, b):
    """Deyarli bir xil kadrmi (o'sha odam, o'sha rakurs)."""
    return float(np.abs(a - b).mean()) < 7.0


def assign(shots, picked, pools, look=None):
    """Tanlangan kadrlarni sahnalarga beradi. Bir joy ikki marta ishlatilmaydi. Qaytaradi: nechta sahna aniq topildi."""
    used, done, shown = [], 0, []
    look = look or {}
    by = {}
    for sh in shots:
        by.setdefault(sh["sentence"], []).append(sh)

    def free(t, d):
        return not video._overlaps(t, d, used, gap=0.05)
    for s, group in by.items():
        want = list(picked.get(s) or [])
        if not want:
            continue
        # yetmasa — tanlangan kadrlarga eng yaqinlari (o'sha sahnaning davomi)
        rest = sorted((t for t in pools.get(s) or [] if t not in want), key=lambda t: min(abs(t - w) for w in want))
        queue = want + [t for t in rest if min(abs(t - w) for w in want) <= 8.0]
        for sh in group:
            d = sh["frames"] / video.FPS
            ok = [x for x in queue if free(x, d)]
            # bitta kadr ekranda qotib qolmasin: avval hali ko'rsatilmagan rakurslar
            t = next((x for x in ok if x not in look or not any(similar(look[x], q) for q in shown)), ok[0] if ok else None)
            if t is None:
                continue
            if t in look:
                shown.append(look[t])
            queue.remove(t)
            used.append((t, t + d))
            sh["t"], sh["aniq"] = round(t + 0.01, 3), True
            done += 1
        for sh in group:
            sh["zaxira"] = [round(t + 0.01, 3) for t in queue[:6]]
    return done


async def overview(items, start):
    """Butun kino varaqlari: (kadrlar vaqti, so'rov qismlari)."""
    def work():
        coarse = _good(_thin([x for x in items if x[0] >= start], MAX_FRAMES))
        parts = []
        for a in range(0, len(coarse), PER_SHEET):
            c = coarse[a:a + PER_SHEET]
            parts += [{"text": f"Frames {a + 1}–{a + len(c)}, movie time {_ts(c[0][0])}–{_ts(c[-1][0])}:"},
                      _part([f for _, f in c], a)]
        return [t for t, _ in coarse], parts
    times, parts = await asyncio.to_thread(work)
    if len(times) < 10:
        raise RuntimeError("kadrlar juda kam")
    return times, parts


async def watch(gem, session, job, items):
    """Matn yozishdan oldin: ovozdan yozilgan lahzalar, qahramonlar va mazmun kinoni ko'rib tuzatiladi."""
    times, parts = await overview(items, min(60.0, job.duration * 0.01))
    d = await _ask(gem, session, parts + [{"text": watch_prompt(job)}], WATCH_SCHEMA)
    res = []
    for m in d.get("lahzalar") or []:
        try:
            k, ball = int(m["kadr"]) - 1, max(0, min(10, int(m.get("ball") or 0)))
        except (TypeError, ValueError, KeyError):
            continue
        text = re.sub(r"\s+", " ", str(m.get("voqea") or "")).strip()
        if 0 <= k < len(times) and text:
            res.append({"t": round(times[k], 2), "voqea": text, "kuchli": ball >= 8, "ball": ball})
    if len(res) < 12:
        raise RuntimeError(f"ko'rib yozilgan lahzalar kam: {len(res)}")
    job.moments = sorted(res, key=lambda m: m["t"])
    job.summary = str(d.get("qisqacha") or "").strip() or job.summary
    chars = [{"ism": str(c.get("ism") or "").strip(), "kim": str(c.get("kim") or "").strip()}
             for c in d.get("qahramonlar") or [] if str(c.get("ism") or "").strip()]
    job.characters = chars or job.characters
    name = str(d.get("asl_nomi") or "").strip()
    if name and int(d.get("ishonch") or 0) >= 8:
        job.asl_nomi = f"{name} {re.sub(r'[^0-9]', '', str(d.get('yil') or ''))[:4]}".strip()
    log.info("kino ko'rildi: %d lahza, nomi «%s» (ishonch %s), qahramonlar: %s", len(res), name, d.get("ishonch"),
             "; ".join(f"{c['ism']} — {c['kim'][:60]}" for c in chars[:6]))


async def check_text(gem, session, job, script, items):
    """Tayyor matnni kino bilan solishtiradi: kinoga zid yoki kadrda yo'q gaplar almashtiriladi, har gapning joyi yoziladi."""
    idx = [i for i, s in enumerate(script) if not s.get("cta")]
    times, parts = await overview(items, min(60.0, job.duration * 0.01))
    d = await _ask(gem, session, parts + [{"text": check_prompt(job, [script[i]["matn"] for i in idx])}], CHECK_SCHEMA)
    places, fixed = _numbers(d, "gaplar", len(times)), []
    for x in d.get("gaplar") or []:
        try:
            j = int(x.get("n") or 0) - 1
        except (TypeError, ValueError):
            continue
        if not 0 <= j < len(idx):
            continue
        s = script[idx[j]]
        new = re.sub(r"\s+", " ", str(x.get("yangi") or "")).strip()
        wrong = x.get("togri") is False
        good_new = 3 <= len(new.split()) <= 28 and not gemini.INDECENT.search(new)
        if wrong and good_new:
            fixed.append(f"{j + 1}) {s['matn']} → {new} ({x.get('sabab') or ''})")
            s["matn"] = new
        if (not wrong or good_new) and places.get(j):
            s["joylar"] = [round(times[k], 2) for k in places[j][:4]]
            s["start"], s["end"] = round(max(0.0, s["joylar"][0] - 3), 2), round(min(job.duration, s["joylar"][0] + 12), 2)
    log.info("matn kino bilan solishtirildi: %d/%d gap tuzatildi; %s", len(fixed), len(idx), " | ".join(fixed)[:1500])
    return len(fixed)


async def match(gem, session, job, script, shots, items):
    """shots dagi vaqtlarni gaplarga ko'rib moslaydi (joyida o'zgartiradi)."""
    idx = [i for i, s in enumerate(script) if not s.get("cta")]
    texts = [script[i]["matn"] for i in idx]
    need = [max(1, sum(1 for sh in shots if sh["sentence"] == i)) for i in idx]
    start = min(60.0, job.duration * 0.01)
    items = [x for x in items if x[0] >= start]
    places = {j: list(script[i].get("joylar") or []) for j, i in enumerate(idx)}   # matn tekshirilganda topilgan joylar
    if not all(places.values()):
        times, parts = await overview(items, 0)
        found = _numbers(await _ask(gem, session, parts + [{"text": find_prompt(job, texts)}], FIND_SCHEMA), "gaplar",
                         len(times))
        del parts
        for j in places:
            places[j] = places[j] or [times[k] for k in found.get(j, [])[:4]]
    log.info("1-bosqich: %d/%d gapga joy topildi", sum(bool(p) for p in places.values()), len(texts))
    if not any(places.values()):
        raise RuntimeError("Gemini hech bir gapga joy topmadi")

    def dense():
        parts, owner, pools, look, n = [], [], {}, {}, 0
        for j in range(len(texts)):
            if not places[j]:
                continue
            c = _good(candidates(items, places[j]))
            if not c:
                continue
            pools[j] = [t for t, _ in c]
            look.update((t, _small(f)) for t, f in c)
            parts += [{"text": f"Candidates for sentence {j + 1}: frames {n + 1}–{n + len(c)}"}, _part([f for _, f in c], n)]
            owner += [(j, t) for t, _ in c]
            n += len(c)
        return parts, owner, pools, look
    parts, owner, pools, look = await asyncio.to_thread(dense)
    try:
        ans = _numbers(await _ask(gem, session, parts + [{"text": pick_prompt(job, texts, need)}], PICK_SCHEMA), "gaplar",
                       len(owner))
    except Exception as e:      # 2-so'rov ishlamasa ham 1-bosqichdagi joylar eski taxmindan aniqroq
        log.warning("2-bosqich ishlamadi: %r", e)
        ans = {}
    picked = {}
    for j in pools:
        good = [owner[k][1] for k in ans.get(j, []) if owner[k][0] == j]
        picked[idx[j]] = good or sorted(pools[j], key=lambda t: min(abs(t - p) for p in places[j]))[:need[j]]
    done = assign(shots, picked, {idx[j]: p for j, p in pools.items()}, look)
    log.info("kadrlar ko'rib tanlandi: %d/%d sahna; %s", done, len(shots),
             [(i + 1, [round(t) for t in picked.get(i, [])]) for i in idx])
    return done
