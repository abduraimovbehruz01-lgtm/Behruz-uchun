"""Ma'lumotlar bazasi jadvallari."""
import os
from datetime import datetime, timezone

from sqlalchemy import (BigInteger, Boolean, DateTime, ForeignKey, Integer, String, Text,
                        UniqueConstraint, create_engine, event)
from sqlalchemy.orm import (DeclarativeBase, Mapped, mapped_column,
                            relationship, sessionmaker)

from . import config


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


if config.DATABASE_URL.startswith("sqlite"):
    os.makedirs(config.DATA_DIR, exist_ok=True)
    engine = create_engine(config.DATABASE_URL, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")
else:
    engine = create_engine(config.DATABASE_URL, pool_pre_ping=True)

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    tg_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    username: Mapped[str] = mapped_column(String(64), default="")
    balance: Mapped[int] = mapped_column(Integer, default=0)
    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)

    @property
    def is_admin(self):
        return self.tg_id is not None and (self.tg_id in config.ADMIN_IDS or self.tg_id in config.EXTRA_ADMINS)

    @property
    def display(self):
        return self.name or (("@" + self.username) if self.username else f"Foydalanuvchi {self.id}")


class Manga(Base):
    __tablename__ = "mangas"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="Manhva")  # Manga / Manhva / Manhua / Komiks
    status: Mapped[str] = mapped_column(String(30), default="Davom etmoqda")
    genres: Mapped[str] = mapped_column(String(300), default="")  # vergul bilan
    description: Mapped[str] = mapped_column(Text, default="")
    cover: Mapped[str] = mapped_column(String(300), default="")
    video_url: Mapped[str] = mapped_column(String(300), default="")
    featured: Mapped[bool] = mapped_column(Boolean, default=False)
    pick: Mapped[bool] = mapped_column(Boolean, default=False)  # "Tanlov" bloki
    views: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated: Mapped[datetime] = mapped_column(DateTime, default=now)
    chapters: Mapped[list["Chapter"]] = relationship(back_populates="manga", cascade="all, delete-orphan",
                                                     order_by="Chapter.number")

    @property
    def genre_list(self):
        return [g.strip() for g in self.genres.split(",") if g.strip()]


class Chapter(Base):
    __tablename__ = "chapters"
    __table_args__ = (UniqueConstraint("manga_id", "number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    manga_id: Mapped[int] = mapped_column(ForeignKey("mangas.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200), default="")
    price: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)
    manga: Mapped[Manga] = relationship(back_populates="chapters")
    pages: Mapped[list["Page"]] = relationship(back_populates="chapter", cascade="all, delete-orphan",
                                               order_by="Page.idx")


class Page(Base):
    __tablename__ = "pages"
    id: Mapped[int] = mapped_column(primary_key=True)
    chapter_id: Mapped[int] = mapped_column(ForeignKey("chapters.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer)
    ref: Mapped[str] = mapped_column(String(300))
    chapter: Mapped[Chapter] = relationship(back_populates="pages")


class Purchase(Base):
    __tablename__ = "purchases"
    __table_args__ = (UniqueConstraint("user_id", "chapter_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    chapter_id: Mapped[int] = mapped_column(ForeignKey("chapters.id", ondelete="CASCADE"))
    price: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)


class Bookmark(Base):
    __tablename__ = "bookmarks"
    __table_args__ = (UniqueConstraint("user_id", "manga_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    manga_id: Mapped[int] = mapped_column(ForeignKey("mangas.id", ondelete="CASCADE"), index=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)


class Episode(Base):
    """Asar videosining bitta qismi: YouTube, to'g'ridan-to'g'ri havola yoki yuklangan fayl."""
    __tablename__ = "episodes"
    __table_args__ = (UniqueConstraint("manga_id", "season", "number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    manga_id: Mapped[int] = mapped_column(ForeignKey("mangas.id", ondelete="CASCADE"), index=True)
    season: Mapped[int] = mapped_column(Integer, default=1)
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200), default="")
    price: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String(10))  # youtube / link / file
    url: Mapped[str] = mapped_column(String(500), default="")  # youtube: video ID; link: manzil
    mime: Mapped[str] = mapped_column(String(40), default="video/mp4")
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    created: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    parts: Mapped[list["EpisodePart"]] = relationship(cascade="all, delete-orphan", passive_deletes=True,
                                                      order_by="EpisodePart.idx")


class EpisodePart(Base):
    __tablename__ = "episode_parts"
    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"), index=True)
    idx: Mapped[int] = mapped_column(Integer)
    ref: Mapped[str] = mapped_column(String(300))
    size: Mapped[int] = mapped_column(Integer)


class EpisodePurchase(Base):
    __tablename__ = "episode_purchases"
    __table_args__ = (UniqueConstraint("user_id", "episode_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"))
    price: Mapped[int] = mapped_column(Integer, default=0)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)


class EpisodeView(Base):
    __tablename__ = "episode_views"
    id: Mapped[int] = mapped_column(primary_key=True)
    manga_id: Mapped[int] = mapped_column(ForeignKey("mangas.id", ondelete="CASCADE"), index=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class VideoLike(Base):
    __tablename__ = "video_likes"
    __table_args__ = (UniqueConstraint("user_id", "manga_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    manga_id: Mapped[int] = mapped_column(ForeignKey("mangas.id", ondelete="CASCADE"), index=True)
    value: Mapped[int] = mapped_column(Integer)  # 1 yoqdi, -1 yoqmadi


class Rating(Base):
    __tablename__ = "ratings"
    __table_args__ = (UniqueConstraint("user_id", "manga_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    manga_id: Mapped[int] = mapped_column(ForeignKey("mangas.id", ondelete="CASCADE"), index=True)
    score: Mapped[int] = mapped_column(Integer)


class View(Base):
    __tablename__ = "views"
    id: Mapped[int] = mapped_column(primary_key=True)
    manga_id: Mapped[int] = mapped_column(ForeignKey("mangas.id", ondelete="CASCADE"), index=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Comment(Base):
    __tablename__ = "comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    manga_id: Mapped[int] = mapped_column(ForeignKey("mangas.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)
    user: Mapped[User] = relationship()


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    coins: Mapped[int] = mapped_column(Integer)
    bonus: Mapped[int] = mapped_column(Integer, default=0)
    price: Mapped[int] = mapped_column(Integer)
    amount: Mapped[int] = mapped_column(Integer, index=True)  # aynan o'tkaziladigan summa
    method: Mapped[str] = mapped_column(String(20), default="card")  # card / admin
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    user: Mapped[User] = relationship()


class Receipt(Base):
    """Foydalanuvchi botga yuborgan to'lov cheki (skrinshot, PDF ...)."""
    __tablename__ = "receipts"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str] = mapped_column(String(300))
    unique_id: Mapped[str] = mapped_column(String(80), index=True)
    filename: Mapped[str] = mapped_column(String(200), default="")
    created: Mapped[datetime] = mapped_column(DateTime, default=now)


class Setting(Base):
    """Botdan o'zgartiriladigan sozlamalar (masalan, to'lov kartasi)."""
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(String(300), default="")


def set_card(db, number, owner):
    for k, v in (("card_number", number), ("card_owner", owner)):
        db.merge(Setting(key=k, value=v))
    db.commit()
    config.PAY_CARD_NUMBER, config.PAY_CARD_OWNER = number, owner


class BankMessage(Base):
    __tablename__ = "bank_messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result: Mapped[str] = mapped_column(String(60), default="")
    created: Mapped[datetime] = mapped_column(DateTime, default=now)


class LoginToken(Base):
    __tablename__ = "login_tokens"
    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)


class Admin(Base):
    """Bosh admin botdagi /admin orqali qo'shgan adminlar."""
    __tablename__ = "admins"
    tg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    added_by: Mapped[int] = mapped_column(BigInteger)
    created: Mapped[datetime] = mapped_column(DateTime, default=now)


def add_admin(db, tg_id, added_by):
    if not db.get(Admin, tg_id):
        db.add(Admin(tg_id=tg_id, added_by=added_by))
        db.commit()
    config.EXTRA_ADMINS.add(tg_id)


def remove_admin(db, tg_id):
    a = db.get(Admin, tg_id)
    if a:
        db.delete(a)
        db.commit()
    config.EXTRA_ADMINS.discard(tg_id)


def init_db():
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        num = db.get(Setting, "card_number")
        if num and num.value:
            own = db.get(Setting, "card_owner")
            config.PAY_CARD_NUMBER, config.PAY_CARD_OWNER = num.value, own.value if own else ""
        config.EXTRA_ADMINS.clear()
        config.EXTRA_ADMINS.update(a.tg_id for a in db.query(Admin))
