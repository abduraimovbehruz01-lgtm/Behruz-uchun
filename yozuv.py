"""Begona yozuvlarni topish: kinoga kuydirilgan reklama tasmasi (bukmeker va h.k.), titr va logotip kadrlari.
1) arzon belgilar — kichik kadrda (numpy); 2) Gemini kadrlar varag'iga qarab tasdiqlaydi (bitta videoga 1–3 so'rov)."""
import asyncio
import base64
import io
import logging

import numpy as np

log = logging.getLogger("yozuv")
TW, TH = 160, 200          # render_shot chiqaradigan kichik kadr (4:5)


def read_thumbs(path, w=TW, h=TH):
    x = np.fromfile(path, dtype=np.uint8)
    n = len(x) // (w * h * 3)
    return x[:n * w * h * 3].reshape(n, h, w, 3)


def _strip(rgb):
    """Pastki qismda butun enlik bo'ylab keskin chegara va uning ostida rangli, yozuvga to'la tasma bormi."""
    f = rgb.astype(np.int16)
    g = f.mean(axis=2)
    h, w = g.shape
    k = max(1, h // 100)
    for y in range(int(h * 0.60), int(h * 0.93)):
        step = np.abs(f[min(h - 1, y + k)] - f[y - 1]).max(axis=1)
        if (step > 28).mean() < 0.8:
            continue
        s = f[y + k:]
        if len(s) < h * 0.06:
            break
        gs = g[y + k:]
        sat = (s.max(axis=2) - s.min(axis=2))
        edges = (np.abs(np.diff(gs, axis=1)) > 22).mean()
        above = (np.abs(np.diff(g[max(0, y - len(s)):y - k], axis=1)) > 22).mean()
        colored, straight = (sat > 60).mean(), (step > 28).mean()
        if colored > 0.45 and edges > above * 1.6 and (edges > 0.14 or (edges > 0.07 and colored > 0.6 and straight > 0.9)):
            return y
    return 0


def is_banner(rgb):
    return bool(_strip(rgb) or _strip(rgb[::-1]))


def is_card(rgb):
    """Qora (bir xil) fonda yorug' yozuv: titr, studiya nomi, logotip."""
    f = rgb.astype(np.int16)
    g = f.mean(axis=2)
    dark = g < 26
    if dark.mean() < 0.80 or float(g[dark].std()) > 5.0:
        return False
    bright = g > 150
    if not 0.004 < bright.mean() < 0.16:
        return False
    rows = bright.any(axis=1).mean()
    sharp = (np.abs(np.diff(g, axis=1)) > 70).sum() / max(1, bright.sum())
    return bool(rows < 0.45 and sharp > 0.35)


def bad_kind(rgb):
    return "reklama" if is_banner(rgb) else ("titr" if is_card(rgb) else "")


def bad_frames(frames):
    """Ketma-ket kadrlar uchun: {raqam: turi}. Reklama tasmasi bir kadrda topilsa, xuddi o'sha tasma boshqa kadrlarda ham
    qidiriladi — orqa fon gavjum bo'lib, belgilar yetmagan kadrlar ham qolib ketmaydi."""
    res, tpl = {}, []
    for i, f in enumerate(frames):
        k = bad_kind(f)
        if not k:
            continue
        res[i] = k
        if k == "reklama" and len(tpl) < 12:
            flip = not _strip(f)
            g = f[::-1] if flip else f
            tpl.append((flip, _strip(g) + 3, g.astype(np.int16)))
    for i, f in enumerate(frames):
        if i in res:
            continue
        for flip, y, t in tpl:
            g = (f[::-1] if flip else f)[y:].astype(np.int16)
            if (np.abs(g - t[y:]).max(axis=2) < 40).mean() > 0.7:
                res[i] = "reklama"
                break
    return res


SCHEMA = {"type": "OBJECT", "properties": {"yomon": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"n": {"type": "INTEGER"},
                                     "tur": {"type": "STRING", "enum": ["reklama", "titr"]}},
    "required": ["n", "tur"]}}}, "required": ["yomon"]}

PROMPT = (
    "These are numbered frames of a short movie clip (the yellow number is in the top left corner of each frame). "
    "Find the frames that contain foreign text which was NOT part of the filmed scene:\n"
    "- \"reklama\": an advertising banner or strip laid over the picture (betting, casino, bookmaker, promo code, "
    "bonus, website, Telegram channel advert), even if only a part of it is visible;\n"
    "- \"titr\": a text card or credits: studio or production company name, logo screen, movie title, actor or crew "
    "names, «based on…», end credits.\n"
    "Do NOT report: signs, screens, books, clothes, shops or other text that physically exists in the filmed scene, "
    "dialogue subtitles, a small translucent logo in a corner, dark frames without text. "
    "If there is nothing, return an empty list. Give \"n\" and \"tur\" for every bad frame.")


def sheet(frames, cols=8, first=0):
    from PIL import Image, ImageDraw, ImageFont
    rows = (len(frames) + cols - 1) // cols
    h, w = frames[0].shape[:2]
    im = Image.new("RGB", (cols * (w + 4), rows * (h + 4)), (128, 128, 128))
    d = ImageDraw.Draw(im)
    font = ImageFont.load_default(18)
    for i, f in enumerate(frames):
        x, y = (i % cols) * (w + 4), (i // cols) * (h + 4)
        im.paste(Image.fromarray(f), (x, y))
        t = str(first + i + 1)
        d.rectangle((x, y, x + 10 + 10 * len(t), y + 21), fill=(0, 0, 0))
        d.text((x + 4, y), t, fill=(255, 230, 0), font=font)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=82)
    return b.getvalue()


async def ask(gem, session, frames):
    """Gemini qaysi kadrlarda begona yozuv borligini aytadi: {kadr raqami (0 dan): turi}. Ishlamasa — bo'sh."""
    if not frames:
        return {}
    try:
        parts = [{"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(sheet(frames)).decode()}},
                 {"text": PROMPT}]
        d = await gem.generate_json(session, parts, SCHEMA, temperature=0.0, timeout=60, budget=90, max_wait=0, light=True)
        res = {int(x["n"]) - 1: str(x.get("tur") or "reklama") for x in d.get("yomon") or []
               if 1 <= int(x.get("n") or 0) <= len(frames)}
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log.warning("Gemini kadrlarni tekshira olmadi: %r", e)
        return {}
    if len(res) > len(frames) * 0.6:      # deyarli hammasi «yomon» — ishonib bo'lmaydi (masalan, doimiy logotip)
        log.info("Gemini %d/%d kadrni yomon dedi — hisobga olinmaydi", len(res), len(frames))
        return {}
    return res


def clean_span(start, end, bad, min_len, pad=1.0):
    """[start, end] ichidan yomon vaqtlarsiz eng uzun bo'lak; min_len dan qisqa bo'lsa — None."""
    pts = [start - pad] + sorted(t for t in bad if start - pad <= t <= end + pad) + [end + pad]
    a, b = max(((x + pad, y - pad) for x, y in zip(pts, pts[1:])), key=lambda s: s[1] - s[0])
    return (round(a, 3), round(b, 3)) if b - a >= min_len else None
