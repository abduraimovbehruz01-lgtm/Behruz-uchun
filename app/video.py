"""Video bo'limi: seriallar, fasl va qismlar, pleyer, tanga bilan ochish, admin yuklashi."""
import asyncio
import re
from datetime import timedelta
from urllib.parse import urlparse

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from . import bot as tgbot
from . import config, storage
from .db import (Bookmark, Comment, Episode, EpisodePart, EpisodePurchase, EpisodeView, Manga,
                 SessionLocal, User, VideoLike, now)
from .main import GENRES, decorate, get_user, need_admin, need_login, render

router = APIRouter()
PART_MAX = 12 * 1024 * 1024       # brauzer 10 MB bo'laklab yuboradi (Telegram 20 MB gacha qaytaradi)
MIMES = {"video/mp4": "video/mp4", "video/quicktime": "video/mp4", "video/webm": "video/webm"}
YT = re.compile(r"(?:youtube(?:-nocookie)?\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{11})")


# ---------- yordamchilar ----------

def decorate_video(db, mangas):
    ids = [m.id for m in mangas]
    c = dict(db.execute(select(Episode.manga_id, func.count()).where(Episode.manga_id.in_(ids))
                        .group_by(Episode.manga_id)).all()) if ids else {}
    for m in mangas:
        m.ep_count = c.get(m.id, 0)
    return mangas


def has_video():
    return Manga.id.in_(select(Episode.manga_id))


def top(db, days, limit=10):
    """Eng ko'p ko'rilgan videolar (days=0 — hamma vaqt)."""
    v = select(EpisodeView.manga_id, func.count().label("c")).group_by(EpisodeView.manga_id)
    if days:
        v = v.where(EpisodeView.created >= now() - timedelta(days=days))
    v = v.subquery()
    st = (select(Manga).outerjoin(v, v.c.manga_id == Manga.id).where(has_video())
          .order_by(func.coalesce(v.c.c, 0).desc(), Manga.updated.desc()).limit(limit))
    return decorate_video(db, decorate(db, list(db.scalars(st))))


def owned_eps(db, user, manga_id):
    if not user:
        return set()
    return set(db.scalars(select(EpisodePurchase.episode_id).join(Episode, Episode.id == EpisodePurchase.episode_id)
                          .where(EpisodePurchase.user_id == user.id, Episode.manga_id == manga_id)))


def can_watch(db, user, ep):
    if ep.price == 0:
        return True
    return bool(user and (user.is_admin or db.scalar(select(EpisodePurchase.id).where(
        EpisodePurchase.user_id == user.id, EpisodePurchase.episode_id == ep.id))))


def get_manga(db, slug):
    m = db.scalar(select(Manga).where(Manga.slug == slug))
    if not m:
        raise HTTPException(404, "Video topilmadi")
    return m


def ep_list(db, mid):
    return list(db.scalars(select(Episode).where(Episode.manga_id == mid).order_by(Episode.season, Episode.number)))


# ---------- ommaviy sahifalar ----------

@router.get("/videolar")
def old_videos():
    return RedirectResponse("/video", 301)


@router.get("/video", response_class=HTMLResponse)
def video_home(request: Request, q: str = "", janr: str = "", barchasi: int = 0):
    with SessionLocal() as db:
        latest = select(func.max(Episode.created)).where(Episode.manga_id == Manga.id).scalar_subquery()
        st = select(Manga).where(has_video())
        if q:
            st = st.where(Manga.title.ilike(f"%{q}%"))
        if janr:
            st = st.where(Manga.genres.ilike(f"%{janr}%"))
        listing = bool(q or janr or barchasi)
        items = decorate_video(db, decorate(db, list(db.scalars(st.order_by(latest.desc())
                                                                .limit(200 if listing else 10)))))
        last = {} if listing else {
            m.id: list(db.scalars(select(Episode).where(Episode.manga_id == m.id)
                                  .order_by(Episode.season.desc(), Episode.number.desc()).limit(3))) for m in items}
        ranks = {} if listing else {"haftalik": top(db, 7), "oylik": top(db, 30), "hammasi": top(db, 0)}
        return render(request, "video_home.html", db, items=items, last=last, ranks=ranks, listing=listing,
                      q=q, janr=janr, genres=GENRES)


@router.get("/video/{slug}", response_class=HTMLResponse)
def video_page(request: Request, slug: str):
    with SessionLocal() as db:
        m = get_manga(db, slug)
        user = get_user(request, db)
        decorate(db, [m])
        eps = ep_list(db, m.id)
        likes = dict(db.execute(select(VideoLike.value, func.count()).where(VideoLike.manga_id == m.id)
                                .group_by(VideoLike.value)).all())
        mine = user and db.scalar(select(VideoLike.value).where(VideoLike.manga_id == m.id,
                                                                VideoLike.user_id == user.id))
        views = db.scalar(select(func.count()).select_from(EpisodeView).where(EpisodeView.manga_id == m.id))
        saved = bool(user and db.scalar(select(Bookmark.id).where(Bookmark.user_id == user.id,
                                                                 Bookmark.manga_id == m.id)))
        comments = list(db.scalars(select(Comment).where(Comment.manga_id == m.id)
                                   .order_by(Comment.created.desc()).limit(100)))
        for c in comments:
            _ = c.user
        similar = [x for x in top(db, 0, 11) if x.id != m.id][:10]
        return render(request, "video.html", db, user=user, m=m, eps=eps, owned=owned_eps(db, user, m.id),
                      likes=likes, mine=mine, views=views, saved=saved, comments=comments, similar=similar)


@router.post("/video/{slug}/yoqdi/{value}")
def like(request: Request, slug: str, value: int):
    with SessionLocal() as db:
        u = need_login(request, db)
        m = get_manga(db, slug)
        value = 1 if value == 1 else -1
        cur = db.scalar(select(VideoLike).where(VideoLike.manga_id == m.id, VideoLike.user_id == u.id))
        if cur and cur.value == value:
            db.delete(cur)
        elif cur:
            cur.value = value
        else:
            db.add(VideoLike(manga_id=m.id, user_id=u.id, value=value))
        db.commit()
    return RedirectResponse(f"/video/{slug}", 303)


def find_ep(db, slug, season, number):
    m = get_manga(db, slug)
    ep = db.scalar(select(Episode).where(Episode.manga_id == m.id, Episode.season == season,
                                         Episode.number == number))
    if not ep:
        raise HTTPException(404, "Qism topilmadi")
    return m, ep


@router.get("/video/{slug}/{season}/{number}", response_class=HTMLResponse)
def watch(request: Request, slug: str, season: int, number: int):
    with SessionLocal() as db:
        m, ep = find_ep(db, slug, season, number)
        user = get_user(request, db)
        unlocked = can_watch(db, user, ep)
        eps = ep_list(db, m.id)
        i = [e.id for e in eps].index(ep.id)
        if unlocked:
            db.add(EpisodeView(manga_id=m.id))
            db.commit()
        return render(request, "watch.html", db, user=user, m=m, ep=ep, eps=eps, unlocked=unlocked,
                      owned=owned_eps(db, user, m.id), prev=eps[i - 1] if i else None,
                      nxt=eps[i + 1] if i + 1 < len(eps) else None)


@router.post("/video/{slug}/{season}/{number}/ochish")
def unlock_ep(request: Request, slug: str, season: int, number: int):
    back = f"/video/{slug}/{season}/{number}"
    with SessionLocal() as db:
        u = need_login(request, db)
        _, ep = find_ep(db, slug, season, number)
        if not can_watch(db, u, ep):
            res = db.execute(User.__table__.update().where(User.id == u.id, User.balance >= ep.price)
                             .values(balance=User.balance - ep.price))
            if res.rowcount == 0:
                db.rollback()
                return RedirectResponse("/tanga?kam=1", 303)
            db.add(EpisodePurchase(user_id=u.id, episode_id=ep.id, price=ep.price))
            try:
                db.commit()
            except IntegrityError:  # tugma ikki marta bosilsa tanga bir marta yechiladi
                db.rollback()
    return RedirectResponse(back, 303)


def parse_range(header, size):
    """'bytes=a-b' -> (a, b) yoki None (Range yo'q/noto'g'ri), qoniqtirib bo'lmasa ValueError."""
    g = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not g or not (g[1] or g[2]):
        return None
    if g[1]:
        a, b = int(g[1]), min(int(g[2]) if g[2] else size - 1, size - 1)
    else:
        a, b = max(0, size - int(g[2])), size - 1
    if a > b or a >= size:
        raise ValueError
    return a, b


@router.get("/video-fayl/{eid}")
def video_file(request: Request, eid: int):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep or ep.source != "file":
            raise HTTPException(404)
        if not can_watch(db, get_user(request, db), ep):
            raise HTTPException(403)
        size, mime, parts = ep.size, ep.mime, [(p.ref, p.size) for p in ep.parts]
    try:
        rng = parse_range(request.headers.get("range", ""), size)
    except ValueError:
        return JSONResponse({}, 416, headers={"Content-Range": f"bytes */{size}"})
    a, b = rng or (0, size - 1)
    todo, pos = [], 0
    for ref, n in parts:
        if pos + n > a and pos <= b:
            todo.append((ref, max(0, a - pos), min(n, b - pos + 1)))
        pos += n
    first = storage.load(todo[0][0])
    if not first:
        raise HTTPException(404, "Video fayli topilmadi")

    def stream(data):
        for i, (ref, s, e) in enumerate(todo):
            if i:
                got = storage.load(ref)
                if not got:
                    raise RuntimeError("video bo'lagi topilmadi")
                data = got[0]
            for k in range(s, e, 262144):
                yield data[k:min(k + 262144, e)]

    h = {"Accept-Ranges": "bytes", "Content-Length": str(b - a + 1), "Cache-Control": "private, max-age=3600"}
    if rng:
        h["Content-Range"] = f"bytes {a}-{b}/{size}"
    return StreamingResponse(stream(first[0]), 206 if rng else 200, media_type=mime, headers=h)


# ---------- admin ----------

def admin_ctx(db, m):
    eps = ep_list(db, m.id)
    s = max((e.season for e in eps), default=1)
    return dict(eps=eps[::-1], next_season=s, next_ep=max((e.number for e in eps if e.season == s), default=0) + 1,
                can_upload=storage.use_telegram() or not config.BOT_TOKEN)


def bad(text):
    return JSONResponse({"ok": False, "xato": text}, 400)


@router.post("/admin/video/bolak")
async def upload_part(request: Request, bolak: UploadFile = File(...)):
    with SessionLocal() as db:
        need_admin(request, db)
    if config.BOT_TOKEN and not storage.use_telegram():
        return bad("Avval yopiq kanalni ulang (STORAGE_CHAT_ID)")
    data = await bolak.read(PART_MAX + 1)
    if not data or len(data) > PART_MAX:
        return bad("Bo'lak hajmi noto'g'ri")
    try:
        ref = await asyncio.to_thread(storage.save, data, "video", ".bin")
    except Exception as e:
        return JSONResponse({"ok": False, "xato": str(e) if isinstance(e, RuntimeError) else "Saqlab bo'lmadi"}, 502)
    return {"ok": True, "ref": ref, "size": len(data)}


@router.post("/admin/asar/{mid}/qism")
async def add_episode(request: Request, mid: int):
    j = await request.json()
    try:
        season, number, price = int(j.get("fasl") or 1), int(j["qism"]), max(0, int(j.get("narx") or 0))
        parts = [(str(p["ref"]), int(p["size"])) for p in j.get("bolaklar") or []]
    except (KeyError, TypeError, ValueError):
        return bad("Qism raqami yoki narxi noto'g'ri")
    if season < 1 or number < 0:
        return bad("Fasl yoki qism raqami noto'g'ri")
    url = str(j.get("havola") or "").strip()
    ep = Episode(manga_id=mid, season=season, number=number, price=price, title=str(j.get("nom") or "").strip()[:200])
    if parts:
        if any(n <= 0 or not r.startswith(("tg:", "local:")) for r, n in parts):
            return bad("Video bo'laklari noto'g'ri")
        ep.source, ep.size = "file", sum(n for _, n in parts)
        ep.mime = MIMES.get(j.get("tur"), "video/mp4")
        ep.parts = [EpisodePart(idx=i, ref=r, size=n) for i, (r, n) in enumerate(parts)]
    elif YT.search(url):
        ep.source, ep.url = "youtube", YT.search(url)[1]
    elif url.startswith("https://") and len(url) <= 500 and urlparse(url).path.lower().endswith((".mp4", ".webm")):
        ep.source, ep.url = "link", url
    else:
        return bad("Video fayl tanlang yoki YouTube / .mp4 havolasini kiriting")
    with SessionLocal() as db:
        need_admin(request, db)
        m = db.get(Manga, mid)
        if not m:
            return bad("Asar topilmadi")
        db.add(ep)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return bad(f"{season}-fasl {number}-qism allaqachon bor")
        if j.get("xabar"):
            tgbot.schedule(tgbot.notify_new_episode(m.id, m.title, m.slug, season, number))
    return {"ok": True}


@router.post("/admin/qism/{eid}/{action}")
async def edit_episode(request: Request, eid: int, action: str):
    form = await request.form()
    with SessionLocal() as db:
        need_admin(request, db)
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404)
        mid = ep.manga_id
        if action == "narx" and str(form.get("price", "")).isdigit():
            ep.price = int(form["price"])
        elif action == "ochirish":
            db.delete(ep)
        db.commit()
    return RedirectResponse(f"/admin/asar/{mid}#videolar", 303)
