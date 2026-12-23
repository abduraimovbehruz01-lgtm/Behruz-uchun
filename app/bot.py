"""Telegram bot: saytga kirish, balans, tanga, yangi bob xabarlari, bank xabarlarini qabul qilish."""
import asyncio
import logging
from html import escape

from aiogram import Bot, Dispatcher, F
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import CommandObject, CommandStart, Command
from aiogram.types import (BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Message,
                           WebAppInfo)
from sqlalchemy import func, select

from . import config, payments
from .db import Bookmark, LoginToken, SessionLocal, User, add_admin, remove_admin

log = logging.getLogger("bot")

bot: Bot | None = Bot(config.BOT_TOKEN) if config.BOT_TOKEN else None
dp = Dispatcher()


def _site_button(text="Saytni ochish", path="/"):
    url = config.SITE_URL + path
    if url.startswith("https://"):
        return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))
    return InlineKeyboardButton(text=text, url=url)


def _url_button(text, path):
    return InlineKeyboardButton(text=text, url=config.SITE_URL + path)


def main_menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [_site_button("📖 Saytni ochish")],
        [InlineKeyboardButton(text="💰 Balansim", callback_data="balance"),
         InlineKeyboardButton(text="🪙 Tanga sotib olish", callback_data="buy")],
    ])


def upsert_user(db, tg_user) -> User:
    u = db.scalar(select(User).where(User.tg_id == tg_user.id))
    name = " ".join(x for x in [tg_user.first_name, tg_user.last_name] if x)[:120]
    if not u:
        u = User(tg_id=tg_user.id, name=name, username=tg_user.username or "")
        db.add(u)
    else:
        u.name = name or u.name
        u.username = tg_user.username or u.username
    db.commit()
    return u


@dp.message(CommandStart())
async def start(msg: Message, command: CommandObject):
    arg = (command.args or "").strip()
    if arg.startswith("chek_") and arg[5:].isascii() and arg[5:].isdigit() and len(arg) < 15:
        from . import chek
        return await chek.ask_receipt(msg, int(arg[5:]))
    with SessionLocal() as db:
        user = upsert_user(db, msg.from_user)
        if arg.startswith("login_"):
            tok = db.get(LoginToken, arg[6:])
            if tok and tok.user_id is None:
                tok.user_id = user.id
                db.commit()
                await msg.answer(
                    f"✅ Saytga kirdingiz, {user.name or 'do‘stim'}!\n\nBrauzerga qayting — sahifa o‘zi yangilanadi.",
                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_url_button("Saytga qaytish", "/")]]))
                return
            await msg.answer("Bu kirish havolasi eskirgan. Saytda «Kirish» tugmasini qaytadan bosing.")
            return
        await msg.answer(
            f"Salom! <b>{config.SITE_NAME}</b>ga xush kelibsiz.\n\n"
            "Manga, manhva va manhualarni o‘zbek tilida o‘qing. Saqlagan asarlaringizda yangi bob chiqsa, "
            "shu yerga xabar keladi.",
            parse_mode="HTML", reply_markup=main_menu())


@dp.callback_query(F.data == "balance")
async def balance_cb(cb):
    with SessionLocal() as db:
        user = upsert_user(db, cb.from_user)
        await cb.message.answer(f"💰 Balansingiz: <b>{user.balance} tanga</b>", parse_mode="HTML",
                                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                                    [InlineKeyboardButton(text="🪙 Tanga sotib olish", callback_data="buy")]]))
    await cb.answer()


@dp.message(Command("balans"))
async def balance_cmd(msg: Message):
    with SessionLocal() as db:
        user = upsert_user(db, msg.from_user)
    await msg.answer(f"💰 Balansingiz: <b>{user.balance} tanga</b>", parse_mode="HTML")


@dp.message(Command("id"))
async def my_id(msg: Message):
    await msg.answer(f"Sizning Telegram ID: <code>{msg.from_user.id}</code>\nChat ID: <code>{msg.chat.id}</code>",
                     parse_mode="HTML")


@dp.channel_post(Command("id"))
async def channel_id(msg: Message):
    await msg.answer(f"Kanal ID: <code>{msg.chat.id}</code>\nBuni STORAGE_CHAT_ID ga yozing.", parse_mode="HTML")


def is_owner(tg_id):
    return tg_id in config.ADMIN_IDS


def is_admin(tg_id):
    return is_owner(tg_id) or tg_id in config.EXTRA_ADMINS


def admin_panel(db):
    """Adminlar ro'yxati va olib tashlash tugmalari (faqat bosh admin ko'radi)."""
    names = {u.tg_id: u.display for u in db.scalars(
        select(User).where(User.tg_id.in_(config.ADMIN_IDS | config.EXTRA_ADMINS)))}
    lines = ["<b>👑 Bosh admin</b>"]
    lines += [f"• {escape(names.get(i, 'Nomaʼlum'))} — <code>{i}</code>" for i in sorted(config.ADMIN_IDS)]
    lines.append("\n<b>🛡 Adminlar</b>")
    lines += [f"• {escape(names.get(i, 'Nomaʼlum'))} — <code>{i}</code>" for i in sorted(config.EXTRA_ADMINS)] or ["hali yoʻq"]
    lines.append("\n➕ Qoʻshish: <code>/admin 123456789</code> yoki <code>/admin @username</code>\n"
                 "Odam avval shu botga /start bosgan boʻlishi kerak.")
    kb = [[_site_button("⚙️ Admin panel", "/admin")]]
    kb += [[InlineKeyboardButton(text=f"❌ {names.get(i, i)}", callback_data=f"adm_del:{i}")]
           for i in sorted(config.EXTRA_ADMINS)]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=kb)


@dp.message(Command("admin"), F.chat.type == "private")
async def admin_cmd(msg: Message, command: CommandObject):
    me = msg.from_user.id
    arg = (command.args or "").strip()
    if not config.ADMIN_IDS:
        await msg.answer(f"Bosh admin hali belgilanmagan.\nSizning ID: <code>{me}</code>\n"
                         "Uni Render → Environment ga <code>ADMIN_IDS</code> nomi bilan qoʻshing.", parse_mode="HTML")
        return
    if not is_admin(me):
        await msg.answer("Bu buyruq faqat adminlar uchun.")
        return
    if not is_owner(me):
        await msg.answer("Siz adminsiz. Admin qoʻshish va olib tashlashni faqat bosh admin qiladi.",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_site_button("⚙️ Admin panel", "/admin")]]))
        return
    with SessionLocal() as db:
        if arg:
            q = select(User).where(User.tg_id == int(arg)) if arg.isascii() and arg.isdigit() and len(arg) < 16 else \
                select(User).where(func.lower(User.username) == arg.lstrip("@").lower())
            found = list(db.scalars(q)) if arg.lstrip("@") else []
            if len(found) != 1 or not found[0].tg_id:
                await msg.answer("Bunday odam topilmadi. U avval shu botga /start bossin, keyin qayta urinib koʻring "
                                 "(ID bilan qoʻshish ishonchliroq, uni /id buyrugʻi koʻrsatadi).")
                return
            u = found[0]
            if is_admin(u.tg_id):
                await msg.answer(f"{u.display} allaqachon admin.")
                return
            add_admin(db, u.tg_id, me)
            await msg.answer(f"✅ {u.display} admin qilindi.")
        text, kb = admin_panel(db)
    await msg.answer(text, parse_mode="HTML", reply_markup=kb)


@dp.callback_query(F.data.startswith("adm_del:"))
async def admin_del(cb):
    if not is_owner(cb.from_user.id):
        await cb.answer("Faqat bosh admin olib tashlay oladi.", show_alert=True)
        return
    with SessionLocal() as db:
        remove_admin(db, int(cb.data.split(":")[1]))
        text, kb = admin_panel(db)
    await cb.message.edit_text(text, parse_mode="HTML", reply_markup=kb)
    await cb.answer("Olib tashlandi")


@dp.message(F.forward_origin)
async def forwarded(msg: Message):
    """Admin bank xabarini botga forward qilsa — to'lov sifatida tekshiriladi."""
    if not is_admin(msg.from_user.id) or not (msg.text or msg.caption):
        raise SkipHandler()   # forward qilingan chek bo'lishi mumkin — keyingi handler ko'radi
    text = msg.text or msg.caption or ""
    with SessionLocal() as db:
        result, order = payments.handle_bank_text(db, text)
    if order:
        await msg.answer(f"✅ To'lov topildi: buyurtma #{order.id}, {payments.fmt_sum(order.amount)}")
        await notify_paid(order)
    else:
        await msg.answer(f"ℹ️ {result}")


async def notify_paid(order):
    if not bot:
        return
    with SessionLocal() as db:
        u = db.get(User, order.user_id)
        if not u or not u.tg_id:
            return
        try:
            await bot.send_message(u.tg_id,
                                   f"✅ To'lov qabul qilindi!\n+{order.coins + order.bonus} tanga qo'shildi.\n"
                                   f"Balans: <b>{u.balance} tanga</b>", parse_mode="HTML",
                                   reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_site_button("📖 O'qishni davom ettirish")]]))
        except Exception as e:  # foydalanuvchi botni bloklagan bo'lishi mumkin
            log.warning("notify_paid: %s", e)


async def notify_new_chapter(manga_id: int, manga_title: str, slug: str, number: int):
    if not bot:
        return
    with SessionLocal() as db:
        ids = list(db.scalars(select(User.tg_id).join(Bookmark, Bookmark.user_id == User.id)
                              .where(Bookmark.manga_id == manga_id, User.tg_id.is_not(None))))
    kb = InlineKeyboardMarkup(inline_keyboard=[[_site_button("📖 O'qish", f"/oqish/{slug}/{number}")]])
    for tg in ids:
        try:
            await bot.send_message(tg, f"🔥 Yangi bob chiqdi!\n<b>{manga_title}</b> — Bob {number}",
                                   parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            log.info("new chapter notify %s: %s", tg, e)
        await asyncio.sleep(0.05)


async def notify_new_episode(manga_id: int, manga_title: str, slug: str, season: int, number: int):
    if not bot:
        return
    with SessionLocal() as db:
        ids = list(db.scalars(select(User.tg_id).join(Bookmark, Bookmark.user_id == User.id)
                              .where(Bookmark.manga_id == manga_id, User.tg_id.is_not(None))))
    kb = InlineKeyboardMarkup(inline_keyboard=[[_site_button("▶️ Tomosha qilish", f"/video/{slug}/{season}/{number}")]])
    for tg in ids:
        try:
            await bot.send_message(tg, f"🎬 Yangi video!\n<b>{escape(manga_title)}</b> — {season}-fasl, {number}-qism",
                                   parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            log.info("new episode notify %s: %s", tg, e)
        await asyncio.sleep(0.05)


def schedule(coro):
    """Sinxron koddan bot vazifasini ishga tushirish."""
    if not bot or _loop is None:
        coro.close()
        return
    asyncio.run_coroutine_threadsafe(coro, _loop)


_loop = None


async def setup_menu():
    """Bot chatidagi doimiy Mini App tugmasi va buyruqlar ro'yxati."""
    try:
        if config.SITE_URL.startswith("https://"):
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="📖 Mangalar", web_app=WebAppInfo(url=config.SITE_URL + "/")))
        await bot.set_my_commands([
            BotCommand(command="start", description="Botni ishga tushirish"),
            BotCommand(command="tanga", description="Tanga sotib olish"),
            BotCommand(command="balans", description="Tanga balansim"),
            BotCommand(command="id", description="Telegram ID raqamim"),
        ])
        log.info("Mini App tugmasi o'rnatildi")
    except Exception as e:  # menyu o'rnatilmasa ham bot ishlayversin
        log.warning("setup_menu: %s", e)


async def run():
    global _loop
    _loop = asyncio.get_running_loop()
    if not bot:
        log.warning("BOT_TOKEN berilmagan — bot ishlamaydi")
        return
    await bot.delete_webhook(drop_pending_updates=False)
    me = await bot.get_me()
    if not config.BOT_USERNAME:
        config.BOT_USERNAME = me.username
    log.info("Bot ishga tushdi: @%s", me.username)
    await setup_menu()
    await dp.start_polling(bot, handle_signals=False)
