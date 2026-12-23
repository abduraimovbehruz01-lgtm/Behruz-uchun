"""Oʻzbekcha Mangalar — asosiy veb-ilova."""
import asyncio
import hashlib
import hmac
import io
import json
import logging
import re
import secrets
import zipfile
from contextlib import asynccontextmanager
from datetime import timedelta
from urllib.parse import parse_qsl

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (HTMLResponse, JSONResponse, PlainTextResponse,
                               RedirectResponse, Response)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from starlette.middleware.sessions import SessionMiddleware

from . import bot as tgbot
from . import config, payments, storage
from .db import (BankMessage, Bookmark, Chapter, Comment, LoginToken, Manga,
                 Order, Page, Purchase, Rating, SessionLocal, User, View,
                 init_db, now)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("site")


@asynccontextmanager
async def lifespan(app):
    init_db()
    task = asyncio.create_task(tgbot.run())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
app.add_middleware(SessionMiddleware, secret_key=config.SECRET_KEY, max_age=60 * 60 * 24 * 180,
                   same_site="lax", https_only=config.SITE_URL.startswith("https://"))
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")

KINDS = ["Manga", "Manhva", "Manhua", "Komiks"]
GENRES = ["Jangari", "Sarguzasht", "Fantastika", "Isekai", "Drama", "Komediya", "Romantika",
          "Maktab hayoti", "Jang san'ati", "G'ayritabiiy", "Dahshat", "Sirli", "Tarixiy", "Sport"]


# ---------- yordamchilar ----------

def fmt_sum(n):
    return payments.fmt_sum(n)


def ago(dt):
    if not dt:
        return ""
    d = now() - dt
    s = d.total_seconds()
    if s < 3600:
        return f"{max(1, int(s // 60))} daqiqa oldin"
    if s < 86400:
        return f"{int(s // 3600)} soat oldin"
    if s < 7 * 86400:
        return f"{int(s // 86400)} kun oldin"
    return dt.strftime("%d.%m.%y")


def media_url(ref):
    return f"/media/{ref}" if ref else ""


templates.env.globals.update(site_name=config.SITE_NAME, fmt_sum=fmt_sum, ago=ago, media_url=media_url,
                             config=config)


def get_user(request, db):
    uid = request.session.get("uid")
    if not uid:
        return None
    u = db.get(User, uid)
    if not u or u.is_blocked:
        request.session.clear()
        return None
    return u


def render(request, name, db, **ctx):
    ctx.setdefault("user", get_user(request, db))
    ctx["request"] = request
    ctx["bot_username"] = config.BOT_USERNAME
    return templates.TemplateResponse(request, name, ctx)


def need_login(request, db):
    u = get_user(request, db)
    if not u:
        raise HTTPException(status_code=303, headers={"Location": "/kirish?keyin=" + request.url.path})
    return u


def need_admin(request, db):
    u = need_login(request, db)
    if not u.is_admin:
        raise HTTPException(403, "Faqat admin uchun")
    return u


TR = str.maketrans({"ʻ": "", "'": "", "’": "", "`": "", "ʼ": ""})


def slugify(text):
    s = text.lower().translate(TR)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or secrets.token_hex(4)


def ratings_map(db, ids):
    if not ids:
        return {}
    rows = db.execute(select(Rating.manga_id, func.avg(Rating.score), func.count())
                      .where(Rating.manga_id.in_(ids)).group_by(Rating.manga_id)).all()
    return {mid: (round(float(avg), 1), cnt) for mid, avg, cnt in rows}


def chapter_counts(db, ids):
    if not ids:
        return {}
    rows = db.execute(select(Chapter.manga_id, func.count()).where(Chapter.manga_id.in_(ids))
                      .group_by(Chapter.manga_id)).all()
    return dict(rows)


def decorate(db, mangas):
    ids = [m.id for m in mangas]
    r = ratings_map(db, ids)
    c = chapter_counts(db, ids)
    for m in mangas:
        m.rating = r.get(m.id, (None, 0))[0]
        m.chapter_count = c.get(m.id, 0)
    return mangas


def top_by_views(db, days, limit=10):
    if days:
        since = now() - timedelta(days=days)
        rows = db.execute(select(View.manga_id, func.count().label("c")).where(View.created >= since)
                          .group_by(View.manga_id).order_by(func.count().desc()).limit(limit)).all()
        ids = [r[0] for r in rows]
        found = {m.id: m for m in db.scalars(select(Manga).where(Manga.id.in_(ids)))} if ids else {}
        res = [found[i] for i in ids if i in found]
        if len(res) < limit:  # ko'rishlar kam bo'lsa umumiy ro'yxat bilan to'ldiramiz
            extra = db.scalars(select(Manga).where(Manga.id.not_in(ids or [0]))
                               .order_by(Manga.views.desc()).limit(limit - len(res))).all()
            res += list(extra)
        return decorate(db, res)
    return decorate(db, list(db.scalars(select(Manga).order_by(Manga.views.desc()).limit(limit))))


# ---------- ommaviy sahifalar ----------

@app.get("/", response_class=HTMLResponse)
def home(request: Request, sahifa: int = 1):
    with SessionLocal() as db:
        hero = list(db.scalars(select(Manga).where(Manga.featured).order_by(Manga.updated.desc()).limit(9)))
        if len(hero) < 5:
            hero += [m for m in db.scalars(select(Manga).order_by(Manga.views.desc()).limit(9)) if m not in hero]
        hero = decorate(db, hero[:9])
        popular = top_by_views(db, 0, 12)
        videos = decorate(db, list(db.scalars(select(Manga).where(Manga.video_url != "")
                                              .order_by(Manga.views.desc()).limit(10))))
        per = 10
        total = db.scalar(select(func.count()).select_from(Manga).where(Manga.chapters.any())) or 0
        pages = max(1, (total + per - 1) // per)
        sahifa = min(max(1, sahifa), pages)
        updated = list(db.scalars(select(Manga).where(Manga.chapters.any()).order_by(Manga.updated.desc())
                                  .offset((sahifa - 1) * per).limit(per)))
        last = {}
        for m in updated:
            last[m.id] = list(db.scalars(select(Chapter).where(Chapter.manga_id == m.id)
                                         .order_by(Chapter.number.desc()).limit(3)))
        ranks = {"haftalik": top_by_views(db, 7), "oylik": top_by_views(db, 30), "hammasi": top_by_views(db, 0)}
        pick = db.scalar(select(Manga).where(Manga.pick).order_by(Manga.updated.desc()))
        return render(request, "home.html", db, hero=hero, popular=popular, videos=videos, updated=updated,
                      last=last, ranks=ranks, pick=pick, page=sahifa, pages=pages)


@app.get("/katalog", response_class=HTMLResponse)
def catalog(request: Request, q: str = "", janr: str = "", tur: str = "", tartib: str = "yangi"):
    with SessionLocal() as db:
        st = select(Manga)
        if q:
            st = st.where(Manga.title.ilike(f"%{q}%"))
        if janr:
            st = st.where(Manga.genres.ilike(f"%{janr}%"))
        if tur:
            st = st.where(Manga.kind == tur)
        st = st.order_by(Manga.views.desc() if tartib == "mashhur" else
                         Manga.title.asc() if tartib == "nom" else Manga.updated.desc())
        items = decorate(db, list(db.scalars(st.limit(200))))
        return render(request, "catalog.html", db, items=items, q=q, janr=janr, tur=tur, tartib=tartib,
                      genres=GENRES, kinds=KINDS)


@app.get("/videolar", response_class=HTMLResponse)
def videos(request: Request):
    with SessionLocal() as db:
        items = decorate(db, list(db.scalars(select(Manga).where(Manga.video_url != "")
                                             .order_by(Manga.updated.desc()))))
        return render(request, "videos.html", db, items=items)


@app.get("/saqlanganlar", response_class=HTMLResponse)
def saved(request: Request):
    with SessionLocal() as db:
        u = need_login(request, db)
        items = decorate(db, list(db.scalars(select(Manga).join(Bookmark, Bookmark.manga_id == Manga.id)
                                             .where(Bookmark.user_id == u.id)
                                             .order_by(Bookmark.created.desc()))))
        return render(request, "saved.html", db, items=items)


def owned_ids(db, user, manga_id):
    if not user:
        return set()
    return set(db.scalars(select(Purchase.chapter_id).join(Chapter, Chapter.id == Purchase.chapter_id)
                          .where(Purchase.user_id == user.id, Chapter.manga_id == manga_id)))


@app.get("/manga/{slug}", response_class=HTMLResponse)
def manga_page(request: Request, slug: str, tartib: str = "eski"):
    with SessionLocal() as db:
        m = db.scalar(select(Manga).where(Manga.slug == slug))
        if not m:
            raise HTTPException(404, "Asar topilmadi")
        user = get_user(request, db)
        decorate(db, [m])
        chapters = sorted(m.chapters, key=lambda c: c.number, reverse=(tartib == "yangi"))
        owned = owned_ids(db, user, m.id)
        saved = bool(user and db.scalar(select(Bookmark).where(Bookmark.user_id == user.id,
                                                              Bookmark.manga_id == m.id)))
        saves = db.scalar(select(func.count()).select_from(Bookmark).where(Bookmark.manga_id == m.id))
        my_rating = user and db.scalar(select(Rating.score).where(Rating.user_id == user.id,
                                                                 Rating.manga_id == m.id))
        comments = list(db.scalars(select(Comment).where(Comment.manga_id == m.id)
                                   .order_by(Comment.created.desc()).limit(100)))
        for c in comments:
            _ = c.user
        similar = []
        if m.genre_list:
            similar = decorate(db, list(db.scalars(select(Manga).where(Manga.id != m.id,
                                                                       Manga.genres.ilike(f"%{m.genre_list[0]}%"))
                                                   .order_by(Manga.views.desc()).limit(10))))
        return render(request, "manga.html", db, user=user, m=m, chapters=chapters, owned=owned, saved=saved,
                      saves=saves, my_rating=my_rating, comments=comments, similar=similar, tartib=tartib)


@app.post("/manga/{slug}/saqlash")
def toggle_save(request: Request, slug: str):
    with SessionLocal() as db:
        u = need_login(request, db)
        m = db.scalar(select(Manga).where(Manga.slug == slug))
        if not m:
            raise HTTPException(404)
        b = db.scalar(select(Bookmark).where(Bookmark.user_id == u.id, Bookmark.manga_id == m.id))
        if b:
            db.delete(b)
        else:
            db.add(Bookmark(user_id=u.id, manga_id=m.id))
        db.commit()
    return RedirectResponse(f"/manga/{slug}", 303)


@app.post("/manga/{slug}/baho")
def rate(request: Request, slug: str, baho: int = Form(...)):
    with SessionLocal() as db:
        u = need_login(request, db)
        m = db.scalar(select(Manga).where(Manga.slug == slug))
        if not m or not 1 <= baho <= 10:
            raise HTTPException(400)
        r = db.scalar(select(Rating).where(Rating.user_id == u.id, Rating.manga_id == m.id))
        if r:
            r.score = baho
        else:
            db.add(Rating(user_id=u.id, manga_id=m.id, score=baho))
        db.commit()
    return RedirectResponse(f"/manga/{slug}", 303)


@app.post("/manga/{slug}/izoh")
def comment(request: Request, slug: str, matn: str = Form(...)):
    with SessionLocal() as db:
        u = need_login(request, db)
        m = db.scalar(select(Manga).where(Manga.slug == slug))
        matn = matn.strip()[:2000]
        if m and matn:
            db.add(Comment(manga_id=m.id, user_id=u.id, text=matn))
            db.commit()
    return RedirectResponse(f"/manga/{slug}#izohlar", 303)


@app.post("/izoh/{cid}/ochirish")
def delete_comment(request: Request, cid: int):
    with SessionLocal() as db:
        u = need_login(request, db)
        c = db.get(Comment, cid)
        if c and (c.user_id == u.id or u.is_admin):
            slug = db.get(Manga, c.manga_id).slug
            db.delete(c)
            db.commit()
            return RedirectResponse(f"/manga/{slug}#izohlar", 303)
    return RedirectResponse("/", 303)


@app.get("/oqish/{slug}/{number}", response_class=HTMLResponse)
def reader(request: Request, slug: str, number: int):
    with SessionLocal() as db:
        m = db.scalar(select(Manga).where(Manga.slug == slug))
        if not m:
            raise HTTPException(404, "Asar topilmadi")
        ch = db.scalar(select(Chapter).where(Chapter.manga_id == m.id, Chapter.number == number))
        if not ch:
            raise HTTPException(404, "Bob topilmadi")
        user = get_user(request, db)
        owned = owned_ids(db, user, m.id)
        unlocked = ch.price == 0 or ch.id in owned
        prev = db.scalar(select(Chapter).where(Chapter.manga_id == m.id, Chapter.number < number)
                         .order_by(Chapter.number.desc()))
        nxt = db.scalar(select(Chapter).where(Chapter.manga_id == m.id, Chapter.number > number)
                        .order_by(Chapter.number.asc()))
        if unlocked:
            m.views += 1
            db.add(View(manga_id=m.id))
            db.commit()
        pages = list(ch.pages) if unlocked else []
        all_ch = list(db.scalars(select(Chapter).where(Chapter.manga_id == m.id).order_by(Chapter.number)))
        return render(request, "reader.html", db, user=user, m=m, ch=ch, pages=pages, unlocked=unlocked,
                      prev=prev, nxt=nxt, all_ch=all_ch, owned=owned)


@app.post("/oqish/{slug}/{number}/ochish")
def unlock(request: Request, slug: str, number: int):
    with SessionLocal() as db:
        u = need_login(request, db)
        m = db.scalar(select(Manga).where(Manga.slug == slug))
        ch = m and db.scalar(select(Chapter).where(Chapter.manga_id == m.id, Chapter.number == number))
        if not ch:
            raise HTTPException(404)
        if ch.price > 0 and not db.scalar(select(Purchase).where(Purchase.user_id == u.id,
                                                                 Purchase.chapter_id == ch.id)):
            # balansni atomik kamaytirish
            res = db.execute(User.__table__.update().where(User.id == u.id, User.balance >= ch.price)
                             .values(balance=User.balance - ch.price))
            if res.rowcount == 0:
                db.rollback()
                return RedirectResponse("/tanga?kam=1", 303)
            db.add(Purchase(user_id=u.id, chapter_id=ch.id, price=ch.price))
            db.commit()
    return RedirectResponse(f"/oqish/{slug}/{number}", 303)


@app.get("/sahifa/{page_id}")
def page_image(request: Request, page_id: int):
    with SessionLocal() as db:
        p = db.get(Page, page_id)
        if not p:
            raise HTTPException(404)
        ch = p.chapter
        if ch.price > 0:
            u = get_user(request, db)
            if not u or not (u.is_admin or db.scalar(select(Purchase).where(Purchase.user_id == u.id,
                                                                             Purchase.chapter_id == ch.id))):
                raise HTTPException(403)
        ref = p.ref
    got = storage.load(ref)
    if not got:
        raise HTTPException(404)
    data, mime = got
    return Response(data, media_type=mime, headers={"Cache-Control": "private, max-age=86400"})


@app.get("/media/{ref:path}")
def media(ref: str):
    with SessionLocal() as db:  # faqat muqovalar ochiq
        if not db.scalar(select(Manga.id).where(Manga.cover == ref)):
            raise HTTPException(404)
    got = storage.load(ref)
    if not got:
        raise HTTPException(404)
    data, mime = got
    return Response(data, media_type=mime, headers={"Cache-Control": "public, max-age=604800"})


# ---------- tanga va to'lov ----------

@app.get("/tanga", response_class=HTMLResponse)
def coins(request: Request, kam: int = 0):
    with SessionLocal() as db:
        packs = [dict(i=i, coins=c, bonus=b, price=p, best=(i == config.BEST_PACK_INDEX))
                 for i, (c, b, p) in enumerate(config.PACKS)]
        return render(request, "coins.html", db, packs=packs, kam=kam)


@app.post("/tanga/buyurtma")
def new_order(request: Request, paket: int = Form(...), usul: str = Form("card")):
    with SessionLocal() as db:
        u = need_login(request, db)
        if not 0 <= paket < len(config.PACKS) or usul not in ("card", "admin"):
            raise HTTPException(400)
        o = payments.create_order(db, u, paket, usul)
    if usul == "admin" and config.PAY_ADMIN_USERNAME:
        return RedirectResponse(f"/tanga/buyurtma/{o.id}", 303)
    return RedirectResponse(f"/tanga/buyurtma/{o.id}", 303)


@app.get("/tanga/buyurtma/{oid}", response_class=HTMLResponse)
def order_page(request: Request, oid: int):
    with SessionLocal() as db:
        u = need_login(request, db)
        payments.expire_old(db)
        o = db.get(Order, oid)
        if not o or o.user_id != u.id:
            raise HTTPException(404)
        left = max(0, int((o.created + timedelta(minutes=config.ORDER_TTL_MINUTES) - now()).total_seconds()))
        return render(request, "order.html", db, user=u, o=o, left=left)


@app.get("/api/buyurtma/{oid}")
def order_status(request: Request, oid: int):
    with SessionLocal() as db:
        u = get_user(request, db)
        payments.expire_old(db)
        o = db.get(Order, oid)
        if not u or not o or o.user_id != u.id:
            return JSONResponse({"status": "unknown"}, 404)
        return {"status": o.status, "balance": u.balance}


@app.post("/tanga/buyurtma/{oid}/bekor")
def cancel_order(request: Request, oid: int):
    with SessionLocal() as db:
        u = need_login(request, db)
        o = db.get(Order, oid)
        if o and o.user_id == u.id and o.status == "pending":
            o.status = "cancelled"
            db.commit()
    return RedirectResponse("/tanga", 303)


@app.post("/api/bank-notify")
async def bank_notify(request: Request, secret: str = ""):
    """Bank xabarini qabul qiladi. Telefon avtomatikasi (iPhone Shortcuts / Android SMS Forwarder)
    shu manzilga xabar matnini yuboradi: ?secret=... va body: matn yoki {"text": "..."}"""
    if not config.PAYMENT_WEBHOOK_SECRET or not hmac.compare_digest(secret, config.PAYMENT_WEBHOOK_SECRET):
        raise HTTPException(403)
    raw = (await request.body()).decode("utf-8", "ignore")
    text = raw
    try:
        j = json.loads(raw)
        if isinstance(j, dict):
            text = str(j.get("text") or j.get("message") or j.get("msg") or j.get("body") or raw)
    except ValueError:
        if "=" in raw and "&" in raw or raw.startswith("text="):
            text = dict(parse_qsl(raw)).get("text", raw)
    with SessionLocal() as db:
        result, order = payments.handle_bank_text(db, text)
    if order:
        tgbot.schedule(tgbot.notify_paid(order))
    return {"ok": True, "result": result, "order": order.id if order else None}


# ---------- kirish ----------

@app.get("/kirish", response_class=HTMLResponse)
def login_page(request: Request, keyin: str = "/"):
    with SessionLocal() as db:
        if get_user(request, db):
            return RedirectResponse(keyin if keyin.startswith("/") else "/", 303)
        tok = secrets.token_urlsafe(16).replace("-", "a").replace("_", "b")
        db.add(LoginToken(token=tok))
        db.commit()
        request.session["login_token"] = tok
        return render(request, "login.html", db, token=tok, keyin=keyin if keyin.startswith("/") else "/")


@app.get("/api/kirish/{token}")
def login_poll(request: Request, token: str):
    if request.session.get("login_token") != token:
        return {"ok": False}
    with SessionLocal() as db:
        t = db.get(LoginToken, token)
        if not t or now() - t.created > timedelta(minutes=15):
            return {"ok": False, "expired": True}
        if t.user_id:
            request.session["uid"] = t.user_id
            request.session.pop("login_token", None)
            db.delete(t)
            db.commit()
            return {"ok": True}
    return {"ok": False}


@app.post("/api/tg-webapp")
async def webapp_auth(request: Request):
    """Telegram Mini App ichida ochilganda avtomatik kirish."""
    data = (await request.json()).get("initData", "")
    if not config.BOT_TOKEN or not data:
        return {"ok": False}
    pairs = dict(parse_qsl(data, keep_blank_values=True))
    their_hash = pairs.pop("hash", "")
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    key = hmac.new(b"WebAppData", config.BOT_TOKEN.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(key, check.encode(), hashlib.sha256).hexdigest(), their_hash):
        return {"ok": False}
    tg = json.loads(pairs.get("user", "{}"))
    if not tg.get("id"):
        return {"ok": False}
    with SessionLocal() as db:
        u = db.scalar(select(User).where(User.tg_id == tg["id"]))
        if not u:
            u = User(tg_id=tg["id"], name=" ".join(x for x in [tg.get("first_name"), tg.get("last_name")] if x),
                     username=tg.get("username") or "")
            db.add(u)
            db.commit()
        if u.is_blocked:
            return {"ok": False}
        fresh = request.session.get("uid") != u.id
        request.session["uid"] = u.id
    return {"ok": True, "fresh": fresh}


@app.get("/chiqish")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/", 303)


@app.get("/dev-kirish")
def dev_login(request: Request, admin: int = 1):
    if not config.DEV_LOGIN:
        raise HTTPException(404)
    with SessionLocal() as db:
        tg = (next(iter(config.ADMIN_IDS)) if admin and config.ADMIN_IDS else 1000)
        u = db.scalar(select(User).where(User.tg_id == tg))
        if not u:
            u = User(tg_id=tg, name="Sinov foydalanuvchi")
            db.add(u)
            db.commit()
        request.session["uid"] = u.id
    return RedirectResponse("/", 303)


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots():
    return f"User-agent: *\nDisallow: /admin\nDisallow: /api\nSitemap: {config.SITE_URL}/sitemap.xml\n"


@app.get("/sitemap.xml")
def sitemap():
    with SessionLocal() as db:
        slugs = list(db.scalars(select(Manga.slug)))
    urls = [f"{config.SITE_URL}/", f"{config.SITE_URL}/katalog"] + [f"{config.SITE_URL}/manga/{s}" for s in slugs]
    body = '<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + \
        "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>"
    return Response(body, media_type="application/xml")


# ---------- admin ----------

@app.get("/admin", response_class=HTMLResponse)
def admin_home(request: Request):
    with SessionLocal() as db:
        u = need_admin(request, db)
        payments.expire_old(db)
        today = now().replace(hour=0, minute=0, second=0, microsecond=0)
        stats = dict(
            income=db.scalar(select(func.coalesce(func.sum(Order.price), 0)).where(Order.status == "paid",
                                                                                     Order.paid_at >= today)),
            coins=db.scalar(select(func.coalesce(func.sum(Order.coins + Order.bonus), 0))
                            .where(Order.status == "paid", Order.paid_at >= today)),
            new_users=db.scalar(select(func.count()).select_from(User).where(User.created >= today)),
            pending=db.scalar(select(func.count()).select_from(Order).where(Order.status == "pending")),
            users=db.scalar(select(func.count()).select_from(User)),
            mangas=db.scalar(select(func.count()).select_from(Manga)),
            month=db.scalar(select(func.coalesce(func.sum(Order.price), 0)).where(
                Order.status == "paid", Order.paid_at >= now() - timedelta(days=30))),
        )
        orders = list(db.scalars(select(Order).where(Order.status == "pending").order_by(Order.created.desc())))
        for o in orders:
            _ = o.user
        bank = list(db.scalars(select(BankMessage).order_by(BankMessage.created.desc()).limit(8)))
        return render(request, "admin/home.html", db, user=u, stats=stats, orders=orders, bank=bank, tab="home")


@app.get("/admin/asarlar", response_class=HTMLResponse)
def admin_mangas(request: Request, q: str = ""):
    with SessionLocal() as db:
        u = need_admin(request, db)
        st = select(Manga).order_by(Manga.updated.desc())
        if q:
            st = st.where(Manga.title.ilike(f"%{q}%"))
        items = decorate(db, list(db.scalars(st)))
        return render(request, "admin/mangas.html", db, user=u, items=items, q=q, tab="mangas")


@app.get("/admin/asar/yangi", response_class=HTMLResponse)
def admin_manga_new(request: Request):
    with SessionLocal() as db:
        u = need_admin(request, db)
        return render(request, "admin/manga_form.html", db, user=u, m=None, kinds=KINDS, genres=GENRES,
                      tab="mangas")


async def _read_upload(f: UploadFile | None):
    if not f or not f.filename:
        return None
    data = await f.read()
    return data or None


@app.post("/admin/asar/saqlash")
async def admin_manga_save(request: Request, mid: int = Form(0), title: str = Form(...), kind: str = Form("Manhva"),
                           status: str = Form("Davom etmoqda"), genres: list[str] = Form([]),
                           description: str = Form(""), video_url: str = Form(""), featured: str = Form(""),
                           pick: str = Form(""), cover: UploadFile | None = File(None)):
    cover_data = await _read_upload(cover)
    cover_ref = await asyncio.to_thread(storage.save, cover_data, cover.filename) if cover_data else None
    with SessionLocal() as db:
        need_admin(request, db)
        m = db.get(Manga, mid) if mid else None
        if not m:
            base = slugify(title)
            slug, n = base, 2
            while db.scalar(select(Manga.id).where(Manga.slug == slug)):
                slug, n = f"{base}-{n}", n + 1
            m = Manga(slug=slug, title=title)
            db.add(m)
        m.title = title.strip()
        m.kind = kind if kind in KINDS else "Manhva"
        m.status = status
        m.genres = ", ".join(g for g in genres if g in GENRES)
        m.description = description.strip()
        m.video_url = video_url.strip()
        m.featured = bool(featured)
        m.pick = bool(pick)
        if cover_ref:
            m.cover = cover_ref
        m.updated = now() if not mid else m.updated
        db.commit()
        return RedirectResponse(f"/admin/asar/{m.id}", 303)


@app.get("/admin/asar/{mid}", response_class=HTMLResponse)
def admin_manga_edit(request: Request, mid: int, xato: str = "", ok: str = ""):
    with SessionLocal() as db:
        u = need_admin(request, db)
        m = db.get(Manga, mid)
        if not m:
            raise HTTPException(404)
        chapters = sorted(m.chapters, key=lambda c: c.number, reverse=True)
        counts = dict(db.execute(select(Page.chapter_id, func.count()).join(Chapter)
                                 .where(Chapter.manga_id == m.id).group_by(Page.chapter_id)).all())
        next_num = (max((c.number for c in m.chapters), default=0)) + 1
        return render(request, "admin/manga_form.html", db, user=u, m=m, kinds=KINDS, genres=GENRES,
                      chapters=chapters, counts=counts, next_num=next_num, xato=xato, ok=ok, tab="mangas")


@app.post("/admin/asar/{mid}/ochirish")
def admin_manga_delete(request: Request, mid: int):
    with SessionLocal() as db:
        need_admin(request, db)
        m = db.get(Manga, mid)
        if m:
            db.delete(m)
            db.commit()
    return RedirectResponse("/admin/asarlar", 303)


def _natural_key(name):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


@app.post("/admin/asar/{mid}/bob")
async def admin_chapter_upload(request: Request, mid: int, number: int = Form(...), title: str = Form(""),
                               price: int = Form(0), notify: str = Form(""),
                               files: list[UploadFile] = File(...)):
    with SessionLocal() as db:
        need_admin(request, db)
        m = db.get(Manga, mid)
        if not m:
            raise HTTPException(404)
        if db.scalar(select(Chapter.id).where(Chapter.manga_id == mid, Chapter.number == number)):
            return RedirectResponse(f"/admin/asar/{mid}?xato=Bob+{number}+allaqachon+bor", 303)
    images = []
    for f in files:
        data = await f.read()
        if not data:
            continue
        if f.filename.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for name in sorted(z.namelist(), key=_natural_key):
                    if name.lower().rsplit(".", 1)[-1] in ("jpg", "jpeg", "png", "webp", "gif") and not name.startswith("__MACOSX"):
                        images.append((name, z.read(name)))
        else:
            images.append((f.filename, data))
    images.sort(key=lambda x: _natural_key(x[0]))
    if not images:
        return RedirectResponse(f"/admin/asar/{mid}?xato=Rasm+topilmadi", 303)
    refs = []
    for name, data in images:
        refs.append(await asyncio.to_thread(storage.save, data, name))
    with SessionLocal() as db:
        m = db.get(Manga, mid)
        ch = Chapter(manga_id=mid, number=number, title=title.strip(), price=max(0, price))
        db.add(ch)
        db.flush()
        for i, r in enumerate(refs):
            db.add(Page(chapter_id=ch.id, idx=i, ref=r))
        m.updated = now()
        db.commit()
        if notify:
            tgbot.schedule(tgbot.notify_new_chapter(m.id, m.title, m.slug, number))
    return RedirectResponse(f"/admin/asar/{mid}?ok=Bob+{number}+joylandi+({len(refs)}+sahifa)", 303)


@app.post("/admin/bob/{cid}/narx")
def admin_chapter_price(request: Request, cid: int, price: int = Form(...)):
    with SessionLocal() as db:
        need_admin(request, db)
        ch = db.get(Chapter, cid)
        if not ch:
            raise HTTPException(404)
        ch.price = max(0, price)
        db.commit()
        return RedirectResponse(f"/admin/asar/{ch.manga_id}", 303)


@app.post("/admin/bob/{cid}/ochirish")
def admin_chapter_delete(request: Request, cid: int):
    with SessionLocal() as db:
        need_admin(request, db)
        ch = db.get(Chapter, cid)
        mid = ch.manga_id if ch else 0
        if ch:
            db.delete(ch)
            db.commit()
    return RedirectResponse(f"/admin/asar/{mid}", 303)


@app.get("/admin/tolovlar", response_class=HTMLResponse)
def admin_orders(request: Request, holat: str = ""):
    with SessionLocal() as db:
        u = need_admin(request, db)
        payments.expire_old(db)
        st = select(Order).order_by(Order.created.desc()).limit(300)
        if holat:
            st = st.where(Order.status == holat)
        orders = list(db.scalars(st))
        for o in orders:
            _ = o.user
        bank = list(db.scalars(select(BankMessage).order_by(BankMessage.created.desc()).limit(50)))
        return render(request, "admin/orders.html", db, user=u, orders=orders, holat=holat, bank=bank,
                      tab="orders")


@app.post("/admin/tolov/{oid}/{action}")
def admin_order_action(request: Request, oid: int, action: str):
    with SessionLocal() as db:
        need_admin(request, db)
        o = db.get(Order, oid)
        if not o:
            raise HTTPException(404)
        if action == "tasdiq" and o.status in ("pending", "expired", "cancelled"):
            payments.mark_paid(db, o, note="admin tasdiqladi")
            tgbot.schedule(tgbot.notify_paid(o))
        elif action == "rad" and o.status == "pending":
            o.status = "rejected"
            db.commit()
    return RedirectResponse(request.headers.get("referer") or "/admin/tolovlar", 303)


@app.post("/admin/bank-test")
def admin_bank_test(request: Request, matn: str = Form(...)):
    with SessionLocal() as db:
        need_admin(request, db)
        result, order = payments.handle_bank_text(db, matn)
    if order:
        tgbot.schedule(tgbot.notify_paid(order))
    return RedirectResponse("/admin/tolovlar", 303)


@app.get("/admin/foydalanuvchilar", response_class=HTMLResponse)
def admin_users(request: Request, q: str = ""):
    with SessionLocal() as db:
        u = need_admin(request, db)
        st = select(User).order_by(User.created.desc()).limit(200)
        if q:
            qq = q.lstrip("@")
            cond = User.name.ilike(f"%{qq}%") | User.username.ilike(f"%{qq}%")
            if qq.isdigit():
                cond = cond | (User.tg_id == int(qq)) | (User.id == int(qq))
            st = st.where(cond)
        users = list(db.scalars(st))
        return render(request, "admin/users.html", db, user=u, users=users, q=q, tab="users")


@app.post("/admin/foydalanuvchi/{uid}/tanga")
def admin_user_coins(request: Request, uid: int, miqdor: int = Form(...)):
    with SessionLocal() as db:
        need_admin(request, db)
        target = db.get(User, uid)
        if target:
            target.balance = max(0, target.balance + miqdor)
            db.commit()
    return RedirectResponse(request.headers.get("referer") or "/admin/foydalanuvchilar", 303)


@app.post("/admin/foydalanuvchi/{uid}/blok")
def admin_user_block(request: Request, uid: int):
    with SessionLocal() as db:
        need_admin(request, db)
        target = db.get(User, uid)
        if target and not target.is_admin:
            target.is_blocked = not target.is_blocked
            db.commit()
    return RedirectResponse(request.headers.get("referer") or "/admin/foydalanuvchilar", 303)


@app.exception_handler(404)
async def not_found(request: Request, exc):
    with SessionLocal() as db:
        d = getattr(exc, "detail", "") or ""
        r = render(request, "error.html", db, code=404, text=d if d and d != "Not Found" else "Sahifa topilmadi")
        r.status_code = 404
        return r


@app.exception_handler(403)
async def forbidden(request: Request, exc):
    with SessionLocal() as db:
        r = render(request, "error.html", db, code=403, text="Bu sahifaga kirish huquqingiz yo'q")
        r.status_code = 403
        return r
