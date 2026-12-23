"""Qo'lda to'lov: foydalanuvchi chekni (skrinshot, PDF ...) botga yuboradi, adminlar ko'rib tasdiqlaydi.

/tanga — botning o'zida paket tanlash; /karta — bosh admin to'lov kartasini qo'yadi."""
import logging
import re
from datetime import timedelta
from html import escape

import httpx
from aiogram import F
from aiogram.filters import Command, CommandObject
from aiogram.types import CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Message
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import func, select, update

from . import bot as tgbot
from . import config, payments
from .bot import dp, is_admin, is_owner, upsert_user
from .db import Order, Receipt, SessionLocal, User, now, set_card

log = logging.getLogger("chek")
router = APIRouter()
MAX_RECEIPTS = 5                 # bitta buyurtmaga
OPEN = ("pending", "review", "expired", "rejected")


def ikb(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows])


def btn(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


# ---------- foydalanuvchi: paket tanlash ----------

def packs_kb():
    rows = [[btn(f"{c}{f' +{b}' if b else ''} tanga — {payments.fmt_sum(p)}", f"buy:{i}")]
            for i, (c, b, p) in enumerate(config.PACKS)]
    return ikb(*rows)


async def show_packs(msg: Message):
    if not config.PAY_CARD_NUMBER:
        return await msg.answer("To‘lov tez orada ishga tushadi. Birozdan keyin urinib ko‘ring.")
    await msg.answer("🪙 Nechta tanga olasiz?", reply_markup=packs_kb())


@dp.message(Command("tanga"), F.chat.type == "private")
async def tanga_cmd(msg: Message):
    await show_packs(msg)


@dp.callback_query(F.data == "buy")
async def buy_cb(cb):
    await cb.answer()
    await show_packs(cb.message)


def pay_text(o):
    card, own = config.PAY_CARD_NUMBER, config.PAY_CARD_OWNER
    text = (f"🧾 <b>Buyurtma #{o.id}</b>: {o.coins + o.bonus} tanga\n\n"
            f"1. Shu kartaga o‘tkazing:\n<code>{escape(card)}</code>\n{escape(own)}\n\n"
            f"2. Summa aynan: <b>{payments.fmt_sum(o.amount)}</b>\n\n"
            "3. Chekni shu yerga yuboring: skrinshot yoki PDF. Admin ko‘rib tasdiqlaydi.")
    kb = ikb([InlineKeyboardButton(text="📋 Karta", copy_text=CopyTextButton(text=re.sub(r"\D", "", card) or card)),
              InlineKeyboardButton(text="📋 Summa", copy_text=CopyTextButton(text=str(o.amount)))])
    return text, kb


@dp.callback_query(F.data.startswith("buy:"))
async def buy_pack(cb):
    i = int(cb.data[4:])
    if not config.PAY_CARD_NUMBER or not 0 <= i < len(config.PACKS):
        return await cb.answer("Hozircha to‘lov ishlamayapti.", show_alert=True)
    await cb.answer()
    with SessionLocal() as db:
        u = upsert_user(db, cb.from_user)
        if u.is_blocked:
            return
        text, kb = pay_text(payments.create_order(db, u, i, "card"))
    await cb.message.answer(text, parse_mode="HTML", reply_markup=kb)


async def ask_receipt(msg: Message, oid: int):
    """Saytdagi «Chekni botga yuborish» tugmasidan kelganda."""
    with SessionLocal() as db:
        u = upsert_user(db, msg.from_user)
        payments.expire_old(db)
        o = db.get(Order, oid)
        if not o or o.user_id != u.id:
            return await msg.answer("Bu buyurtma sizning hisobingizda topilmadi. Saytga shu Telegram hisobingiz bilan kiring.")
        if o.status == "paid":
            return await msg.answer("Bu buyurtma allaqachon to‘langan ✅")
        await msg.answer(f"📎 Buyurtma <b>#{o.id}</b>, summa <b>{payments.fmt_sum(o.amount)}</b>.\n\n"
                         "To‘lov chekini shu yerga yuboring: skrinshot yoki PDF fayl.", parse_mode="HTML")


# ---------- chekni qabul qilish ----------

def current_order(db, uid):
    """Chek tegishli buyurtma: kutilayotgani, bo'lmasa oxirgi 24 soatdagi yopilgani."""
    st = select(Order).where(Order.user_id == uid, Order.method == "card", Order.created > now() - timedelta(hours=24))
    return (db.scalar(st.where(Order.status == "pending").order_by(Order.id.desc()))
            or db.scalar(st.where(Order.status.in_(OPEN)).order_by(Order.id.desc())))


@dp.message(F.photo | F.document, F.chat.type == "private")
async def receipt(msg: Message):
    f = msg.photo[-1] if msg.photo else msg.document
    name = (getattr(f, "file_name", "") or ("chek.jpg" if msg.photo else "chek"))[:200]
    with SessionLocal() as db:
        u = upsert_user(db, msg.from_user)
        if u.is_blocked:
            return
        payments.expire_old(db)
        o = current_order(db, u.id)
        if not o:
            return await msg.answer("Ochiq buyurtma topilmadi. Avval paket tanlang, keyin chekni yuboring.",
                                    reply_markup=ikb([btn("🪙 Tanga sotib olish", "buy")]))
        n = db.scalar(select(func.count()).select_from(Receipt).where(Receipt.order_id == o.id))
        if n >= MAX_RECEIPTS:
            return await msg.answer(f"Buyurtma #{o.id} uchun cheklar yetarli, admin tekshiradi.")
        old = db.scalar(select(Receipt.order_id).where(Receipt.unique_id == f.file_unique_id, Receipt.order_id != o.id))
        db.add(Receipt(order_id=o.id, file_id=f.file_id, unique_id=f.file_unique_id, filename=name))
        o.status = "review"
        db.commit()
        cap = (f"🧾 <b>Yangi chek</b> — buyurtma #{o.id}\n"
               f"👤 {escape(u.display)}{' @' + escape(u.username) if u.username else ''} (<code>{u.tg_id}</code>)\n"
               f"💵 Kelishi kerak: <b>{payments.fmt_sum(o.amount)}</b>\n🪙 Beriladi: <b>{o.coins + o.bonus} tanga</b>\n")
        if old:
            cap += f"\n⚠️ <b>Diqqat: aynan shu chek avval #{old} buyurtmaga yuborilgan!</b>\n"
        cap += "\nTasdiqlashdan oldin pul kartaga tushganini bank ilovasida tekshiring."
        oid, amount = o.id, payments.fmt_sum(o.amount)
    kb = ikb([btn("✅ Tasdiqlash", f"ch_ok:{oid}"), btn("❌ Rad etish", f"ch_no:{oid}")])
    for a in config.ADMIN_IDS | config.EXTRA_ADMINS:
        try:
            send = tgbot.bot.send_photo if msg.photo else tgbot.bot.send_document
            await send(a, f.file_id, caption=cap, parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            log.warning("chek adminga yuborilmadi (%s): %s", a, e)
    await msg.answer(f"✅ Chek qabul qilindi.\nBuyurtma #{oid}, {amount}. Admin tekshirgach, tanga qo‘shiladi va shu yerga xabar keladi.")


# ---------- admin qarori ----------

async def notify_rejected(user_id, oid):
    if not tgbot.bot:
        return
    with SessionLocal() as db:
        u = db.get(User, user_id)
        tg = u and u.tg_id
    if not tg:
        return
    text = (f"❌ Buyurtma #{oid} cheki tasdiqlanmadi.\n\nPul o‘tkazgan bo‘lsangiz, to‘liq ko‘rinadigan chekni "
            "(summa, vaqt va karta ko‘rinsin) qayta yuboring.")
    if config.PAY_ADMIN_USERNAME:
        text += f"\nSavol bo‘lsa: @{config.PAY_ADMIN_USERNAME}"
    try:
        await tgbot.bot.send_message(tg, text)
    except Exception as e:
        log.warning("rad xabari: %s", e)


@dp.callback_query(F.data.startswith("ch_ok:") | F.data.startswith("ch_no:"))
async def decide(cb):
    if not is_admin(cb.from_user.id):
        return await cb.answer("Faqat adminlar uchun.", show_alert=True)
    ok, oid = cb.data.startswith("ch_ok:"), int(cb.data.split(":")[1])
    who = escape(cb.from_user.first_name or "admin")
    with SessionLocal() as db:
        o = db.get(Order, oid)
        if not o:
            return await cb.answer("Buyurtma topilmadi.", show_alert=True)
        if ok:
            done = payments.mark_paid(db, o, note=f"chek: admin {cb.from_user.id}")
        else:
            done = db.execute(update(Order).where(Order.id == oid, Order.status == "review")
                              .values(status="rejected", note=f"rad: admin {cb.from_user.id}")).rowcount > 0
            db.commit()
        db.refresh(o)
        status, uid = o.status, o.user_id
    if done:
        mark = f"✅ Tasdiqlandi ({who})" if ok else f"❌ Rad etildi ({who})"
        await cb.answer("Tanga qo‘shildi ✅" if ok else "Rad etildi")
    else:
        mark = {"paid": "✅ Avvalroq tasdiqlangan", "rejected": "❌ Avvalroq rad etilgan"}.get(status, "Holat o‘zgargan")
        await cb.answer(mark, show_alert=True)
    # rad etilgan chekni keyin ham tasdiqlasa bo'ladi (adashib bosilgan bo'lsa)
    kb = ikb([btn("✅ Baribir tasdiqlash", f"ch_ok:{oid}")]) if status == "rejected" else None
    try:
        await cb.message.edit_caption(caption=f"{cb.message.html_text.split(chr(10) + '— ')[0]}\n— <b>{mark}</b>",
                                      parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        log.info("chek xabari yangilanmadi: %s", e)
    if done:
        if ok:
            await tgbot.notify_paid(o)
        else:
            await notify_rejected(uid, oid)


@dp.message(Command("karta"), F.chat.type == "private")
async def karta(msg: Message, command: CommandObject):
    if not is_owner(msg.from_user.id):
        return await msg.answer("Kartani faqat bosh admin o‘zgartira oladi.")
    m = re.fullmatch(r"\s*((?:\d[ \-]?){16})\s*(.*)", command.args or "", re.S)
    if not m or not m[2].strip():
        cur = (f"Hozirgi karta: <code>{escape(config.PAY_CARD_NUMBER)}</code>, {escape(config.PAY_CARD_OWNER)}\n\n"
               if config.PAY_CARD_NUMBER else "Karta hali qo‘yilmagan.\n\n")
        return await msg.answer(cur + "Qo‘yish yoki almashtirish uchun shunday yozing:\n"
                                      "<code>/karta 8600 1234 5678 9012 Ism Familiya</code>", parse_mode="HTML")
    d = re.sub(r"\D", "", m[1])
    number, owner = " ".join(d[i:i + 4] for i in range(0, 16, 4)), " ".join(m[2].split())[:80]
    with SessionLocal() as db:
        set_card(db, number, owner)
    await msg.answer(f"✅ Karta qo‘yildi. Mijozlar shuni ko‘radi:\n<code>{number}</code>\n{escape(owner)}", parse_mode="HTML")


# ---------- admin panel ----------

def attach(db, orders):
    by = {}
    ids = [o.id for o in orders]
    if ids:
        for r in db.scalars(select(Receipt).where(Receipt.order_id.in_(ids)).order_by(Receipt.id)):
            by.setdefault(r.order_id, []).append(r)
    for o in orders:
        o.receipts = by.get(o.id, [])


SAFE = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG", "image/png"), (b"%PDF", "application/pdf"))


@router.get("/admin/chek/{rid}")
def receipt_file(request: Request, rid: int):
    from .main import need_admin
    with SessionLocal() as db:
        need_admin(request, db)
        r = db.get(Receipt, rid)
        if not r or not config.BOT_TOKEN:
            raise HTTPException(404)
        fid = r.file_id
    base = "https://api.telegram.org"
    j = httpx.get(f"{base}/bot{config.BOT_TOKEN}/getFile", params={"file_id": fid}, timeout=30).json()
    if not j.get("ok"):
        raise HTTPException(404, "Chek fayli ochilmadi (20 MB dan katta bo‘lishi mumkin). Uni botdan ko‘ring.")
    data = httpx.get(f"{base}/file/bot{config.BOT_TOKEN}/{j['result']['file_path']}", timeout=60).content
    mime = next((m for sig, m in SAFE if data.startswith(sig)), None)
    # begona fayl brauzerda sahifa bo'lib ochilmasin: faqat rasm va PDF ko'rsatiladi, qolgani yuklab olinadi
    return Response(data, media_type=mime or "application/octet-stream", headers={
        "Content-Disposition": "inline" if mime else 'attachment; filename="chek"',
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})
