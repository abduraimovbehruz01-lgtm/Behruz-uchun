"""Bob yuklash: rasmlar, PDF, ZIP/CBZ/EPUB. Fayl diskka tushadi, keyin fonda sahifalarga ajratilib saqlanadi."""
import asyncio
import io
import logging
import math
import os
import re
import secrets
import shutil
import tempfile
import time
import zipfile

import pillow_heif
import pypdfium2 as pdfium
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import bot as tgbot
from . import config, storage
from .db import Chapter, Manga, Page, SessionLocal, now
from .main import need_admin

pillow_heif.register_heif_opener()
log = logging.getLogger("yuklash")
router = APIRouter()
JOBS: dict = {}                  # ish id -> {"holat": ishda|ok|xato, "matn", "t"}
MAX_PAGES = 600
MAX_IMG = 40 * 1024 * 1024
PDF_W = 1080                     # PDF sahifasi shu enga keltiriladi
SLICE_H = 3000                   # uzun (webtoon) sahifa shuncha pikseldan bo'laklanadi
_one = asyncio.Lock()            # xotira kam: bir vaqtda bitta bob tayyorlanadi


class Bad(Exception):
    pass


def natural_key(name):
    return [(0, int(t), "") if t.isdigit() else (1, 0, t.lower()) for t in re.split(r"(\d+)", name) if t]


def _jpeg(im):
    if im.mode != "RGB":
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (255, 255, 255))
        bg.paste(im, mask=im.split()[-1])
        im = bg
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def norm_image(data):
    """Brauzer ochadigan rasm o'zgarmaydi; HEIC, AVIF, BMP, TIFF JPEG ga o'giriladi. Rasm bo'lmasa None."""
    try:
        im = Image.open(io.BytesIO(data))
        fmt = im.format
        if im.width * im.height > 120e6:
            raise Bad("Rasm juda katta")
        if fmt in ("JPEG", "PNG", "WEBP", "GIF"):
            return data, "." + {"JPEG": "jpg"}.get(fmt, fmt.lower())
        return _jpeg(ImageOps.exif_transpose(im)), ".jpg"
    except Bad:
        raise
    except Exception:
        return None


def pdf_pages(path):
    try:
        doc = pdfium.PdfDocument(path)
    except pdfium.PdfiumError as e:
        raise Bad("PDF ochilmadi: parol bilan himoyalangan yoki buzilgan") from e
    try:
        for i in range(len(doc)):
            page = doc[i]
            w, h = page.get_size()
            sc = PDF_W / w
            n = max(1, math.ceil(h * sc / SLICE_H - 0.15))
            for k in range(n):
                top, bot = h * k / n, h * (n - 1 - k) / n
                bm = page.render(scale=sc, crop=(0, bot, 0, top))
                yield _jpeg(bm.to_pil()), ".jpg"
                bm.close()
            page.close()
    finally:
        doc.close()


def iter_pages(files, skipped):
    """[(nom, yo'l)] -> (bayt, kengaytma) ketma-ket. O'qilmagan fayl nomlari skipped ga tushadi."""
    for name, path in sorted(files, key=lambda f: natural_key(f[0])):
        with open(path, "rb") as f:
            head = f.read(1024)
        if b"%PDF" in head:
            yield from pdf_pages(path)
        elif zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                infos = [i for i in z.infolist() if not i.is_dir() and "__MACOSX" not in i.filename
                         and not os.path.basename(i.filename).startswith(".")]
                for i in sorted(infos, key=lambda i: natural_key(i.filename)):
                    if i.flag_bits & 1:
                        raise Bad("ZIP parol bilan himoyalangan")
                    if i.file_size > MAX_IMG:
                        skipped.append(i.filename)
                        continue
                    got = norm_image(z.read(i))
                    if got:
                        yield got
        elif head.startswith((b"Rar!", b"7z\xbc\xaf")):
            raise Bad(f"{name}: RAR va 7z ochilmaydi. ZIP yoki PDF qilib yuklang")
        else:
            got = norm_image(open(path, "rb").read()) if os.path.getsize(path) <= MAX_IMG else None
            if got:
                yield got
            else:
                skipped.append(name)


def _work(job, files, mid, number, title, price):
    refs, skipped = [], []
    for data, ext in iter_pages(files, skipped):
        if len(refs) >= MAX_PAGES:
            raise Bad(f"Sahifa juda ko‘p ({MAX_PAGES} dan oshdi). Boblarga bo‘lib yuklang")
        refs.append(storage.save(data, "sahifa" + ext))
        job["matn"] = f"Bob {number} tayyorlanmoqda: {len(refs)} sahifa saqlandi…"
    if not refs:
        raise Bad("Bu fayllardan sahifa chiqmadi. Rasm, PDF, ZIP yoki CBZ yuklang")
    with SessionLocal() as db:
        m = db.get(Manga, mid)
        if not m:
            raise Bad("Asar topilmadi")
        ch = Chapter(manga_id=mid, number=number, title=title, price=price)
        db.add(ch)
        try:
            db.flush()
        except IntegrityError:
            raise Bad(f"Bob {number} allaqachon bor") from None
        db.add_all(Page(chapter_id=ch.id, idx=i, ref=r) for i, r in enumerate(refs))
        m.updated = now()
        db.commit()
        return m.id, m.title, m.slug, len(refs), skipped


async def _run(job, tmp, files, mid, number, title, price, notify):
    try:
        async with _one:
            i, t, slug, n, skipped = await asyncio.to_thread(_work, job, files, mid, number, title, price)
        text = f"✅ Bob {number} joylandi ({n} sahifa)."
        if skipped:
            text += " O‘qilmadi: " + ", ".join(skipped[:5])
        job.update(holat="ok", matn=text)
        if notify:
            tgbot.schedule(tgbot.notify_new_chapter(i, t, slug, number))
    except Exception as e:
        if not isinstance(e, (Bad, RuntimeError)):
            log.exception("bob yuklash")
        job.update(holat="xato", matn="❌ " + (str(e) if isinstance(e, (Bad, RuntimeError)) else "Bob joylanmadi, qayta urinib ko‘ring"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@router.post("/admin/asar/{mid}/bob")
async def upload_chapter(request: Request, mid: int, number: int = Form(...), title: str = Form(""),
                         price: int = Form(0), notify: str = Form(""), files: list[UploadFile] = File(...)):
    def bad(text):
        return JSONResponse({"ok": False, "xato": text}, 400)
    with SessionLocal() as db:
        need_admin(request, db)
        if not db.get(Manga, mid):
            return bad("Asar topilmadi")
        if db.scalar(select(Chapter.id).where(Chapter.manga_id == mid, Chapter.number == number)):
            return bad(f"Bob {number} allaqachon bor")
    if config.BOT_TOKEN and not storage.use_telegram():
        return bad("Avval yopiq kanalni ulang (STORAGE_CHAT_ID), aks holda sahifalar o‘chib ketadi")
    tmp = tempfile.mkdtemp(prefix="bob_")
    saved = []
    for i, f in enumerate(files):
        p = os.path.join(tmp, f"{i:04d}")
        with open(p, "wb") as out:
            await asyncio.to_thread(shutil.copyfileobj, f.file, out, 1 << 20)
        if os.path.getsize(p):
            saved.append((f.filename or str(i), p))
        await f.close()
    if not saved:
        shutil.rmtree(tmp, ignore_errors=True)
        return bad("Fayl bo‘sh")
    for k in [k for k, v in JOBS.items() if time.time() - v["t"] > 86400]:
        JOBS.pop(k)
    jid = secrets.token_hex(6)
    job = JOBS[jid] = {"holat": "ishda", "matn": f"Bob {number} tayyorlanmoqda…", "t": time.time()}
    job["task"] = asyncio.create_task(_run(job, tmp, saved, mid, number, title.strip()[:200], max(0, price), notify))
    return {"ok": True, "ish": jid}


@router.get("/admin/ish/{jid}")
def job_status(request: Request, jid: str):
    with SessionLocal() as db:
        need_admin(request, db)
    j = JOBS.get(jid)
    if not j:
        return {"holat": "xato", "matn": "Ish topilmadi: server qayta ishga tushgan bo‘lishi mumkin. Bob ro‘yxatda bo‘lmasa, qayta yuklang."}
    return {"holat": j["holat"], "matn": j["matn"]}
