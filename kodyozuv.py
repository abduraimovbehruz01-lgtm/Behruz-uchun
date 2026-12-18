"""Videoga kino/anime kodi yozuvi.

Har kino uchun 6 ta uslubdan biri olinadi (shrift, rang va bezak boshqa-boshqa). Uslublar «aralash xalta» tartibida
almashadi: 6 tasi ishlatib bo'linmaguncha hech biri qaytmaydi, keyin yangi aralash tartib boshlanadi — u oldingisidan
boshqacha bo'ladi, oldingi oxirgi uslub bilan boshlanmaydi va oldingi tartibdagi ketma-ket juftliklar (A dan keyin B)
takrorlanmaydi.

Yozuv Pillow bilan shaffof PNG qilib chiziladi (harf oralig'i, yumshoq soya, ingichka chiziqlar, ramka — ffmpeg
drawtext bularni qila olmaydi) va ffmpeg «overlay» bilan kadrning pastiga qo'yiladi. PNG — kadr eni bo'ylab pastki
tasma; ba'zi uslublarda u pastga qarab yumshoq qorayadi, shunda yozuv yorug' sahnada ham aniq o'qiladi.
"""
import hashlib
import logging
import os
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

log = logging.getLogger("kodyozuv")

FONT_DIR = os.environ.get("CODE_FONT_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
FALLBACK_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf",
)
BASE = 1080.0          # o'lchamlar 1080 px li kadr uchun, boshqa o'lchamga mutanosib o'zgaradi
BOTTOM = 0.062         # yozuv blokining pastki cheti kadr pastidan shuncha (kadr balandligiga nisbatan)

GLOW = [{"blur": 24, "dy": 0, "a": 0.40}, {"blur": 5, "dy": 2, "a": 0.62}]   # matn atrofidagi keng + aniq soya
BOX_SHADOW = [{"blur": 12, "dy": 4, "a": 0.38}]

# Matn bo'laklari: t — "label" (Kino kodi) yoki "code" (125); f — shrift fayli; s — o'lcham (px, 1080 da);
# c — rang (RGB) yoki [(tepa), (past)] gradient; a — shaffoflik; tr — harf oralig'i (px); up — katta harf;
# w — o'zgaruvchan shriftning qalinligi. {"gap": px} — bo'sh joy; {"divider": ...} — tik chiziqcha.
STYLES = [
    {   # 1. Klassik: oq, tor shrift, yozuvning ikki yonida chiziq, tagida katta raqam
        "name": "Klassik",
        "lines": [
            [{"t": "label", "f": "BebasNeue-Regular.ttf", "s": 40, "c": (255, 255, 255), "a": 0.92, "tr": 12,
              "up": True}],
            [{"t": "code", "f": "BebasNeue-Regular.ttf", "s": 106, "c": (255, 255, 255), "a": 1.0, "tr": 3}],
        ],
        "gap": 14,
        "deco": {"side_rules": {"line": 0, "len": 66, "th": 2, "gap": 22, "c": (255, 255, 255), "a": 0.72}},
        "shadow": GLOW, "band": 0.5,
    },
    {   # 2. Oltin: nafis serif — kursiv yozuv va oltin raqam, tagida uchlari so'nadigan chiziq
        "name": "Oltin",
        "lines": [
            [{"t": "label", "f": "DMSerifDisplay-Italic.ttf", "s": 48, "c": (242, 233, 214), "a": 0.96, "tr": 0.5},
             {"gap": 22},
             {"t": "code", "f": "DMSerifDisplay-Regular.ttf", "s": 88, "c": [(244, 216, 154), (190, 147, 76)],
              "a": 1.0, "tr": 1}],
        ],
        "gap": 0, "deco": {"underline": {"dy": 16, "th": 2, "c": (218, 184, 116), "a": 0.9, "extra": 44}},
        "shadow": GLOW, "band": 0.48,
    },
    {   # 3. Lenta: to'q shaffof «tabletka» ichida oq yozuv va sarg'ish raqam
        "name": "Lenta",
        "lines": [
            [{"t": "label", "f": "Poppins-SemiBold.ttf", "s": 29, "c": (255, 255, 255), "a": 0.94, "tr": 4.5,
              "up": True},
             {"divider": {"th": 2, "c": (255, 255, 255), "a": 0.34, "h": 1.3, "gap": 20}},
             {"t": "code", "f": "Poppins-ExtraBold.ttf", "s": 46, "c": (244, 187, 76), "a": 1.0, "tr": 1}],
        ],
        "gap": 0, "deco": {"pill": {"px": 34, "py": 20, "c": (13, 14, 18), "a": 0.74, "border": (255, 255, 255, 0.10)}},
        "shadow": BOX_SHADOW, "shadow_of": "box", "band": 0.0,
    },
    {   # 4. Muz: keng texno shrift, sovuq havorang, raqam tagida uchlari qayrilgan chiziq
        "name": "Muz",
        "lines": [
            [{"t": "label", "f": "Michroma-Regular.ttf", "s": 23, "c": (206, 234, 248), "a": 0.95, "tr": 8, "up": True}],
            [{"t": "code", "f": "Michroma-Regular.ttf", "s": 60, "c": (248, 252, 255), "a": 1.0, "tr": 6}],
        ],
        "gap": 20, "deco": {"tick_rule": {"dy": 18, "th": 2, "tick": 10, "c": (206, 234, 248), "a": 0.8, "extra": 36}},
        "shadow": GLOW, "band": 0.52,
    },
    {   # 5. Kinoteatr: to'q quti, chapda qizil chiziq, tor shrift
        "name": "Kinoteatr",
        "lines": [
            [{"t": "label", "f": "BarlowCondensed-Medium.ttf", "s": 37, "c": (255, 255, 255), "a": 0.88, "tr": 3,
              "up": True},
             {"gap": 18},
             {"t": "code", "f": "BarlowCondensed-Bold.ttf", "s": 56, "c": (255, 255, 255), "a": 1.0, "tr": 1}],
        ],
        "gap": 0, "deco": {"box": {"px": 28, "py": 16, "c": (10, 10, 12), "a": 0.76, "bar": 9,
                                   "bar_c": (219, 52, 54), "r": 3}},
        "shadow": BOX_SHADOW, "shadow_of": "box", "band": 0.0,
    },
    {   # 6. Ramka: klassik bosh harflar, ingichka ramka ichida (ichi yengil qoraytirilgan)
        "name": "Ramka",
        "lines": [
            [{"t": "label", "f": "Cinzel-Variable.ttf", "s": 29, "c": (244, 238, 226), "a": 0.94, "tr": 7, "up": True,
              "w": 500}],
            [{"t": "code", "f": "Cinzel-Variable.ttf", "s": 72, "c": (249, 245, 237), "a": 1.0, "tr": 4, "w": 600}],
        ],
        "gap": 16, "deco": {"frame": {"px": 40, "py": 24, "th": 2, "c": (244, 238, 226), "a": 0.75,
                                      "fill": (0, 0, 0), "fill_a": 0.26}},
        "shadow": GLOW, "band": 0.4,
    },
]

COUNT = len(STYLES)


# ---------------- uslub almashish tartibi ----------------

def _pairs(order):
    return {(order[i], order[i + 1]) for i in range(len(order) - 1)}


def new_order(prev=None, n=COUNT, rnd=random):
    """Yangi aralash tartib: oldingisidan (prev) boshqacha, oldingi oxirgisi bilan boshlanmaydi va oldingi
    tartibdagi ketma-ket juftliklar takrorlanmaydi."""
    prev = [x for x in (prev or []) if isinstance(x, int) and 0 <= x < n]
    last = prev[-1] if prev else None
    bad = _pairs(prev)
    best = None
    for _ in range(500):
        p = list(range(n))
        rnd.shuffle(p)
        if (n > 1 and p[0] == last) or p == prev:
            continue
        if best is None:
            best = p
        if not (_pairs(p) & bad):
            return p
    if best is None:                       # n=1 yoki juda omadsiz holat
        best = list(range(n))
        if n > 1 and best[0] == last:
            best = best[1:] + best[:1]
    return best


def next_style(state, n=COUNT, rnd=random):
    """state — saqlanadigan holat: {"tartib": [...], "i": keyingi o'rin}. Navbatdagi uslub raqamini va yangi holatni
    qaytaradi. Holat buzuq bo'lsa (yoki uslublar soni o'zgargan bo'lsa) — yangi tartib boshlanadi."""
    st = state if isinstance(state, dict) else {}
    order, i = st.get("tartib"), st.get("i", 0)
    ok = isinstance(order, list) and sorted(order) == list(range(n)) and isinstance(i, int) and i >= 0
    if not ok:
        order, i = new_order(None, n, rnd), 0
    elif i >= len(order):
        order, i = new_order(order, n, rnd), 0
    return order[i], {"tartib": order, "i": i + 1}


# ---------------- chizish ----------------

_FONTS = {}


def _font(name, px, weight=None):
    key = (name, px, weight)
    if key in _FONTS:
        return _FONTS[key]
    f = None
    try:
        f = ImageFont.truetype(os.path.join(FONT_DIR, name), px)
        if weight:
            try:
                f.set_variation_by_axes([weight])
            except Exception:
                pass                        # o'zgaruvchan shrift qo'llanmasa — odatiy qalinlik
    except Exception:
        if name != "-":
            log.warning("shrift topilmadi: %s — zaxira shrift", name)
        for p in FALLBACK_FONTS:
            try:
                f = ImageFont.truetype(p, px)
                break
            except Exception:
                continue
        if f is None:
            f = ImageFont.load_default()
    _FONTS[key] = f
    return f


def _missing(font, text):
    """Shriftda yo'q harf bormi (u «kvadrat» bo'lib chiqmasin)."""
    try:
        blank = font.getmask("\uffff").tobytes()
        return any(not ch.isspace() and font.getmask(ch).tobytes() == blank for ch in set(text))
    except Exception:
        return False


def _measure(font, text, track):
    widths = [font.getlength(ch) for ch in text]
    w = sum(widths) + track * max(0, len(text) - 1)
    try:
        _, t, _, b = font.getbbox(text or "0", anchor="ls")
        top, bottom = -t, max(0, b)       # siyoh: bazaviy chiziqdan yuqorisi va pasti
    except Exception:
        top, bottom = font.getmetrics()
    return w, widths, top, bottom


def _mask(size):
    return Image.new("L", size, 0)


def _layer(size, color, mask, alpha=1.0, span=None):
    """Rangli qatlam (to'g'ri alfa bilan — chetlari qoraymaydi). color — RGB yoki [(tepa), (past)] gradient,
    span — gradientning yuqori va pastki chegarasi (y0, y1)."""
    w, h = size
    if isinstance(color, list):
        top, bot = color
        y0, y1 = span or (0, h)
        col = Image.new("RGB", (1, h))
        for y in range(h):
            k = min(1.0, max(0.0, (y - y0) / max(1.0, y1 - y0)))
            col.putpixel((0, y), tuple(int(top[j] + (bot[j] - top[j]) * k) for j in range(3)))
        lay = col.resize((w, h)).convert("RGBA")
    else:
        lay = Image.new("RGBA", (w, h), tuple(color) + (255,))
    lay.putalpha(mask if alpha >= 0.999 else mask.point(lambda v: int(v * alpha + 0.5)))
    return lay


def render(label, code, style_id, size=1080, path=None):
    """Kod yozuvini shaffof PNG (kadr eni × tasma balandligi) qilib chizadi.
    Qaytaradi: (rasm, tasma balandligi, yozuv blokining yuqori cheti kadr pastidan necha px)."""
    st = STYLES[style_id % COUNT]
    k = size / BASE

    def px(v):
        return max(1, int(round(v * k)))

    # 1) o'lchash
    lines = []
    for spec in st["lines"]:
        items, lw, ltop, lbot = [], 0.0, 0, 0
        for it in spec:
            if set(it) == {"gap"}:
                items.append({"kind": "gap", "w": px(it["gap"])})
            elif "divider" in it:
                dv = it["divider"]
                items.append({"kind": "div", "dv": dv, "w": 2 * px(dv["gap"]) + px(dv["th"])})
            else:
                text = label if it["t"] == "label" else code
                text = text.upper() if it.get("up") else text
                font = _font(it["f"], px(it["s"]), it.get("w"))
                if _missing(font, text):
                    font = _font("-", px(it["s"] * 0.82))       # zaxira (DejaVu): harflar to'liq chiqsin
                tr = it.get("tr", 0) * k
                w, widths, top, bottom = _measure(font, text, tr)
                items.append({"kind": "text", "it": it, "text": text, "font": font, "tr": tr, "w": w,
                              "widths": widths, "top": top, "bottom": bottom})
                ltop, lbot = max(ltop, top), max(lbot, bottom)
            lw += items[-1]["w"]
        lines.append({"items": items, "w": lw, "top": ltop, "bottom": lbot})

    deco = st.get("deco") or {}
    gap = px(st.get("gap", 0))
    content_w = max(ln["w"] for ln in lines)
    content_h = sum(ln["top"] + ln["bottom"] for ln in lines) + gap * (len(lines) - 1)
    pad_l = pad_r = pad_y = 0
    for key in ("pill", "box", "frame"):
        if key in deco:
            pad_l = pad_r = px(deco[key]["px"])
            pad_y = px(deco[key]["py"])
            if key == "box":
                pad_l += px(deco[key].get("bar", 0))
    rule = deco.get("underline") or deco.get("tick_rule")
    rule_h = (px(rule["dy"]) + px(rule["th"])) if rule else 0

    box_w, box_h = content_w + pad_l + pad_r, content_h + 2 * pad_y
    block_h = box_h + rule_h
    W = size
    H = int(min(size * 0.5, max(size * 0.36, block_h + size * BOTTOM + px(170))))
    bx0 = (W - box_w) / 2
    by1 = H - size * BOTTOM - rule_h       # quti (yoki matn) pastki cheti; chiziq undan pastda
    by0 = by1 - box_h

    layers = []                            # (qatlam, turi): turi "text" / "box" / None — soya nimadan olinishi

    # 2) quti, tabletka, ramka
    if "pill" in deco or "box" in deco:
        dd = deco.get("pill") or deco.get("box")
        rect = [bx0, by0, bx0 + box_w, by1]
        r = box_h / 2 if "pill" in deco else px(dd.get("r", 0))
        m = _mask((W, H))
        ImageDraw.Draw(m).rounded_rectangle(rect, radius=r, fill=255)
        layers.append((_layer((W, H), dd["c"], m, dd["a"]), "box"))
        if dd.get("border"):
            m = _mask((W, H))
            ImageDraw.Draw(m).rounded_rectangle(rect, radius=r, outline=255, width=px(1.5))
            layers.append((_layer((W, H), dd["border"][:3], m, dd["border"][3]), None))
        if dd.get("bar"):
            m = _mask((W, H))
            ImageDraw.Draw(m).rectangle([bx0, by0, bx0 + px(dd["bar"]) - 1, by1], fill=255)
            layers.append((_layer((W, H), dd["bar_c"], m), None))
    if "frame" in deco:
        dd = deco["frame"]
        rect = [bx0, by0, bx0 + box_w, by1]
        if dd.get("fill_a"):
            m = _mask((W, H))
            ImageDraw.Draw(m).rectangle(rect, fill=255)
            layers.append((_layer((W, H), dd["fill"], m, dd["fill_a"]), None))
        m = _mask((W, H))
        ImageDraw.Draw(m).rectangle(rect, outline=255, width=px(dd["th"]))
        layers.append((_layer((W, H), dd["c"], m, dd["a"]), "text"))

    # 3) matn
    y = by0 + pad_y
    cx0 = bx0 + pad_l
    spans = []                             # har qator: (x0, x1, yuqori, bazaviy chiziq, past)
    for ln in lines:
        base = y + ln["top"]
        x = cx0 + (content_w - ln["w"]) / 2
        x_start = x
        for item in ln["items"]:
            if item["kind"] == "div":
                dv = item["dv"]
                hh = ln["top"] * dv.get("h", 1.2)
                mid = base - ln["top"] / 2
                xm = x + px(dv["gap"])
                m = _mask((W, H))
                ImageDraw.Draw(m).rectangle([xm, mid - hh / 2, xm + px(dv["th"]) - 1, mid + hh / 2], fill=255)
                layers.append((_layer((W, H), dv["c"], m, dv["a"]), None))
            elif item["kind"] == "text":
                m = _mask((W, H))
                d = ImageDraw.Draw(m)
                xx = x
                for ch, cw in zip(item["text"], item["widths"]):
                    d.text((xx, base), ch, font=item["font"], fill=255, anchor="ls")
                    xx += cw + item["tr"]
                it = item["it"]
                layers.append((_layer((W, H), it["c"], m, it.get("a", 1.0),
                                      span=(base - item["top"], base + item["bottom"])), "text"))
            x += item["w"]
        spans.append((x_start, x, base - ln["top"], base, base + ln["bottom"]))
        y = base + ln["bottom"] + gap

    # 4) chiziqlar
    if "side_rules" in deco:
        dd = deco["side_rules"]
        x0, x1, top, base, _ = spans[dd["line"]]
        mid = (top + base) / 2
        th, ln_, g = px(dd["th"]), px(dd["len"]), px(dd["gap"])
        m = _mask((W, H))
        d = ImageDraw.Draw(m)
        d.rectangle([x0 - g - ln_, mid - th / 2, x0 - g - 1, mid + th / 2 - 1], fill=255)
        d.rectangle([x1 + g, mid - th / 2, x1 + g + ln_ - 1, mid + th / 2 - 1], fill=255)
        layers.append((_layer((W, H), dd["c"], m, dd["a"]), "text"))
    if rule:
        x0, x1 = min(s[0] for s in spans), max(s[1] for s in spans)
        ex, th = px(rule.get("extra", 0)), px(rule["th"])
        yl = by1 + px(rule["dy"])
        lx0, lx1 = x0 - ex, x1 + ex
        m = _mask((W, H))
        d = ImageDraw.Draw(m)
        d.rectangle([lx0, yl, lx1, yl + th - 1], fill=255)
        if "tick_rule" in deco:
            tk = px(rule["tick"])
            d.rectangle([lx0, yl - tk, lx0 + th - 1, yl + th - 1], fill=255)
            d.rectangle([lx1 - th + 1, yl - tk, lx1, yl + th - 1], fill=255)
        else:                              # uchlari yumshoq so'nadi
            fade = Image.new("L", (W, 1), 0)
            sp = max(1.0, (lx1 - lx0) * 0.3)
            for xx in range(max(0, int(lx0)), min(W, int(lx1) + 1)):
                fade.putpixel((xx, 0), int(255 * max(0.0, min(1.0, (xx - lx0) / sp, (lx1 - xx) / sp))))
            m = Image.composite(m, _mask((W, H)), fade.resize((W, H)))
        layers.append((_layer((W, H), rule["c"], m, rule["a"]), "text"))

    # 5) yig'ish: pastki qorayish → soyalar → qatlamlar
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    if st.get("band"):                     # pastga qarab sezilmas darajada qorayadi (chegarasi ko'rinmaydi)
        g = Image.new("L", (1, H), 0)
        for yy in range(H):
            t = yy / max(1, H - 1)
            g.putpixel((0, yy), int(255 * st["band"] * (t * t * (3 - 2 * t)) ** 1.15))
        out = Image.alpha_composite(out, _layer((W, H), (0, 0, 0), g.resize((W, H))))
    src_kind = st.get("shadow_of", "text")
    src = _mask((W, H))
    for lay, kind in layers:
        if kind == src_kind:
            src = Image.composite(Image.new("L", (W, H), 255), src, lay.getchannel("A"))
    for sh in st.get("shadow") or []:
        blur = src.filter(ImageFilter.GaussianBlur(px(sh["blur"])))
        if sh.get("dy"):
            moved = _mask((W, H))
            moved.paste(blur, (0, px(sh["dy"])))
            blur = moved
        out = Image.alpha_composite(out, _layer((W, H), (0, 0, 0), blur, sh["a"]))
    for lay, _ in layers:
        out = Image.alpha_composite(out, lay)
    if path:
        out.save(path)
    return out, H, int(round(H - by0))


def make(workdir, label, code, style_id, size=1080):
    """PNG faylni yasaydi (aynan shu yozuv avval chizilgan bo'lsa — qayta chizmaydi).
    Qaytaradi: (fayl, tasma balandligi, yozuv blokining yuqori cheti kadr pastidan necha px)."""
    key = hashlib.sha1(f"{label}|{code}|{style_id}|{size}|{COUNT}".encode("utf-8")).hexdigest()[:12]
    path = os.path.join(workdir, f"kod_{key}.png")
    info = path + ".txt"
    try:
        if os.path.exists(path):
            with open(info, encoding="utf-8") as f:
                h, top = (int(x) for x in f.read().split())
                return path, h, top
    except (OSError, ValueError):
        pass
    _, h, top = render(label, code, style_id, size, path)
    with open(info, "w", encoding="utf-8") as f:
        f.write(f"{h} {top}")
    return path, h, top


def ffmpeg_overlay(png, size, band_h):
    """-vf zanjirining oxiriga qo'shiladigan bo'lak: PNG kadrning pastiga butun video davomida qo'yiladi."""
    p = png.replace("\\", "/").replace("'", "")
    return (f"null[kodv];movie='{p}',format=rgba[kodp];"
            f"[kodv][kodp]overlay=x=0:y={int(size) - int(band_h)}:eof_action=repeat")
