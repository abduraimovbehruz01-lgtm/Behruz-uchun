"""Rasmlarni saqlash.

Ikki usul:
- STORAGE_CHAT_ID berilgan bo'lsa: rasmlar botingiz orqali yopiq Telegram kanalga yuboriladi va
  bepul, cheksiz saqlanadi. Sayt ularni Telegram'dan olib ko'rsatadi (keshlab).
- Aks holda: rasmlar DATA_DIR/media papkasiga yoziladi.
"""
import hashlib
import os
import threading
import time
from collections import OrderedDict

import httpx

from . import config

MEDIA_DIR = os.path.join(config.DATA_DIR, "media")
CACHE_DIR = os.path.join(config.DATA_DIR, "cache")
os.makedirs(MEDIA_DIR, exist_ok=True)
os.makedirs(CACHE_DIR, exist_ok=True)

API = f"https://api.telegram.org/bot{config.BOT_TOKEN}"
FILE_API = f"https://api.telegram.org/file/bot{config.BOT_TOKEN}"

ALLOWED = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def _ext(filename):
    ext = os.path.splitext(filename or "")[1].lower()
    return ext if ext in ALLOWED else ".jpg"


def use_telegram():
    return bool(config.BOT_TOKEN and config.STORAGE_CHAT_ID)


def save(data: bytes, filename: str, ext: str = "") -> str:
    """Rasm yoki video bo'lagini saqlaydi va uning havola-kodini (ref) qaytaradi."""
    ext = ext or _ext(filename)
    if use_telegram():
        files = {"document": (f"img{ext}", data)}
        for _ in range(6):
            r = httpx.post(f"{API}/sendDocument", data={"chat_id": config.STORAGE_CHAT_ID,
                                                        "disable_notification": "true",
                                                        "disable_content_type_detection": "true"},
                           files=files, timeout=180)
            j = r.json()
            wait = (j.get("parameters") or {}).get("retry_after")
            if not wait:
                break
            time.sleep(min(int(wait) + 1, 60))  # Telegram "sekinroq" desa kutamiz
        if not j.get("ok"):
            raise RuntimeError(f"Telegram rasmni qabul qilmadi: {j.get('description')}")
        doc = j["result"].get("document") or {}
        file_id = doc.get("file_id")
        if not file_id:
            raise RuntimeError("Telegram file_id qaytarmadi")
        return f"tg:{file_id}{ext}"
    name = hashlib.sha1(data).hexdigest()[:20] + ext
    with open(os.path.join(MEDIA_DIR, name), "wb") as f:
        f.write(data)
    return f"local:{name}"


_path_cache: "OrderedDict[str, tuple[str, float]]" = OrderedDict()


def _mime(ref):
    ext = os.path.splitext(ref)[1].lower()
    return {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(ext, "image/jpeg")


def load(ref: str):
    """(bayt, mime) yoki None qaytaradi."""
    if ref.startswith("local:"):
        name = os.path.basename(ref[6:])
        p = os.path.join(MEDIA_DIR, name)
        if not os.path.exists(p):
            return None
        with open(p, "rb") as f:
            return f.read(), _mime(name)
    if ref.startswith("tg:"):
        file_id = os.path.splitext(ref[3:])[0]
        key = hashlib.sha1(ref.encode()).hexdigest()
        cpath = os.path.join(CACHE_DIR, key)
        if os.path.exists(cpath):
            with open(cpath, "rb") as f:
                return f.read(), _mime(ref)
        if not config.BOT_TOKEN:
            return None
        r = httpx.get(f"{API}/getFile", params={"file_id": file_id}, timeout=30).json()
        if not r.get("ok"):
            return None
        got = httpx.get(f"{FILE_API}/{r['result']['file_path']}", timeout=60)
        if got.status_code != 200:
            return None
        data = got.content
        try:
            tmp = f"{cpath}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, cpath)
            _trim_cache()
        except OSError:
            pass
        return data, _mime(ref)
    return None


_last_trim = [0.0]


def _trim_cache(max_bytes=1_500_000_000):
    """Kesh 1.5 GB dan oshsa eng eski fayllarni o'chiradi."""
    if time.time() - _last_trim[0] < 300:
        return
    _last_trim[0] = time.time()
    files = []
    total = 0
    for n in os.listdir(CACHE_DIR):
        p = os.path.join(CACHE_DIR, n)
        if n.endswith(".tmp"):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        files.append((st.st_atime, st.st_size, p))
        total += st.st_size
    files.sort()
    while total > max_bytes and files:
        _, size, p = files.pop(0)
        os.remove(p)
        total -= size
