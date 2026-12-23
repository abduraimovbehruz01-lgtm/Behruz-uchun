"""Sayt sozlamalari. Hammasi muhit o'zgaruvchilaridan (environment) olinadi."""
import os


def _env(name, default=""):
    return os.environ.get(name, default).strip()


SITE_NAME = _env("SITE_NAME", "Oʻzbekcha Mangalar")
SITE_URL = (_env("SITE_URL") or _env("RENDER_EXTERNAL_URL") or "http://localhost:8000").rstrip("/")
SECRET_KEY = _env("SECRET_KEY", "dev-secret-ozgartiring")

_db = _env("DATABASE_URL", "sqlite:///./data/site.db")
if _db.startswith("postgres://"):
    _db = "postgresql+psycopg://" + _db[len("postgres://"):]
elif _db.startswith("postgresql://"):
    _db = "postgresql+psycopg://" + _db[len("postgresql://"):]
DATABASE_URL = _db

DATA_DIR = _env("DATA_DIR", "./data")

# Telegram
BOT_TOKEN = _env("BOT_TOKEN")
BOT_USERNAME = _env("BOT_USERNAME").lstrip("@")
ADMIN_IDS = {int(x) for x in _env("ADMIN_IDS").replace(" ", "").split(",") if x.isdigit()}
# Botdagi /admin orqali qo'shilgan adminlar (bazadan yuklanadi). ADMIN_IDS — bosh adminlar.
EXTRA_ADMINS: set[int] = set()
# Rasmlar saqlanadigan yopiq kanal ID si (masalan -1001234567890). Bo'sh bo'lsa rasmlar diskka yoziladi.
STORAGE_CHAT_ID = _env("STORAGE_CHAT_ID")

# To'lov
PAY_CARD_NUMBER = _env("PAY_CARD_NUMBER", "[KARTA RAQAMI]")
PAY_CARD_OWNER = _env("PAY_CARD_OWNER", "[KARTA EGASI]")
PAY_ADMIN_USERNAME = _env("PAY_ADMIN_USERNAME").lstrip("@")
PAYMENT_WEBHOOK_SECRET = _env("PAYMENT_WEBHOOK_SECRET", "")
ORDER_TTL_MINUTES = int(_env("ORDER_TTL_MINUTES", "30") or 30)

# Faqat lokal sinov uchun: Telegram'siz kirish (serverda O'CHIQ turishi kerak)
DEV_LOGIN = _env("DEV_LOGIN", "0") == "1"

# Tanga paketlari: (tanga, bonus, narx so'mda)
PACKS = [
    (20, 0, 10_000),
    (40, 0, 20_000),
    (60, 5, 30_000),
    (80, 10, 40_000),
    (100, 20, 50_000),
    (200, 40, 100_000),
]
BEST_PACK_INDEX = 4
