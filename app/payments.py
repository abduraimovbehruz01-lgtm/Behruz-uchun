"""Tanga buyurtmalari va bank xabaridan avtomatik to'lovni tanib olish.

Qanday ishlaydi:
1. Foydalanuvchi paket tanlaydi -> har bir buyurtmaga NOYOB summa beriladi (masalan 50 000 + 137 = 50 137).
2. Foydalanuvchi shu summani kartangizga o'tkazadi.
3. Kartangizga pul tushgani haqidagi bank xabari (SMS yoki bank botining xabari) saytning
   /api/bank-notify manziliga yuboriladi (telefon avtomatikasi yoki bot orqali).
4. Sayt xabardan summani topadi, shu summadagi kutilayotgan buyurtmani topadi va tangani qo'shadi.
"""
import random
import re
from datetime import timedelta

from sqlalchemy import select, update

from . import config
from .db import BankMessage, Order, User, now

DEBIT_WORDS = ("spisan", "списан", "oplata", "оплата", "pokupka", "покупка", "chiqim", "yechildi",
               "to'lov amalga", "списание", "снятие", "snyatie", "otkaz", "отказ")
CREDIT_WORDS = ("popoln", "пополн", "zachisl", "зачисл", "kirim", "tushdi", "o'tkazma", "otkazma",
                "perevod", "перевод", "postuplen", "поступлен", "+")

# 50 137.00 / 50,137.00 / 50 137,00 / 50137 so'm / UZS 50 137.00
AMOUNT_RE = re.compile(
    r"(?<![\d*])(\d{1,3}(?:[ \u00a0.,]\d{3})+|\d{4,9})(?:[.,](\d{2}))?(?!\d)\s*(?:uzs|so['ʻ’`]?m|sum|сум)?",
    re.IGNORECASE)


def parse_amounts(text: str):
    """Matndagi barcha pul summalarini (butun so'mda) qaytaradi."""
    out = []
    for m in AMOUNT_RE.finditer(text):
        raw = m.group(1)
        digits = re.sub(r"[ \u00a0.,]", "", raw)
        if not digits.isdigit():
            continue
        v = int(digits)
        if 1000 <= v <= 100_000_000:
            out.append(v)
    return out


def is_debit(text: str):
    t = text.lower()
    return any(w in t for w in DEBIT_WORDS) and not any(w in t for w in ("popoln", "пополн", "kirim", "zachisl", "зачисл"))


def expire_old(db):
    limit = now() - timedelta(minutes=config.ORDER_TTL_MINUTES)
    for o in db.scalars(select(Order).where(Order.status == "pending", Order.method == "card",
                                            Order.created < limit)):
        o.status = "expired"
    db.commit()


def create_order(db, user: User, pack_index: int, method: str) -> Order:
    coins, bonus, price = config.PACKS[pack_index]
    expire_old(db)
    # Foydalanuvchining eski kutilayotgan karta buyurtmalarini bekor qilamiz
    for o in db.scalars(select(Order).where(Order.user_id == user.id, Order.status == "pending")):
        o.status = "cancelled"
    used = set(db.scalars(select(Order.amount).where(Order.status.in_(("pending", "review")))))
    amount = price
    if method == "card":
        choices = [price + k for k in range(1, 1000) if price + k not in used]
        amount = random.choice(choices)
    o = Order(user_id=user.id, coins=coins, bonus=bonus, price=price, amount=amount, method=method)
    db.add(o)
    db.commit()
    return o


def mark_paid(db, order: Order, note=""):
    # ikki admin birdan bossa yoki bank xabari bilan bir vaqtga tushsa ham tanga bir marta qo'shiladi
    res = db.execute(update(Order).where(Order.id == order.id, Order.status != "paid")
                     .values(status="paid", paid_at=now(), note=note))
    if res.rowcount == 0:
        db.rollback()
        return False
    db.execute(update(User).where(User.id == order.user_id)
               .values(balance=User.balance + order.coins + order.bonus))
    db.commit()
    db.expire_all()
    db.refresh(order)
    return True


def handle_bank_text(db, text: str):
    """Bank xabarini qayta ishlaydi. (natija, buyurtma yoki None) qaytaradi."""
    expire_old(db)
    msg = BankMessage(text=text[:2000])
    db.add(msg)
    if is_debit(text):
        msg.result = "chiqim — e'tiborsiz"
        db.commit()
        return msg.result, None
    amounts = parse_amounts(text)
    if amounts:
        msg.amount = amounts[0]
    pending = {o.amount: o for o in db.scalars(
        select(Order).where(Order.status.in_(("pending", "review")), Order.method == "card"))}
    for a in amounts:
        if a in pending:
            order = pending[a]
            mark_paid(db, order, note=f"bank xabari #{msg.id or ''}".strip())
            msg.amount = a
            msg.order_id = order.id
            msg.result = "to'lov topildi"
            db.commit()
            return msg.result, order
    msg.result = "mos buyurtma topilmadi"
    db.commit()
    return msg.result, None


def fmt_sum(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " so'm"
