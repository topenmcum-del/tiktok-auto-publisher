import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import (Boolean, DateTime, ForeignKey, Integer, MetaData, String, Table, Text, TypeDecorator,
                        create_engine, event, inspect, insert, select, text)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Зберігає час як naive UTC (однаково для SQLite і Postgres), повертає aware UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Потрібен aware datetime")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return None if value is None else value.replace(tzinfo=timezone.utc)


class Base(DeclarativeBase):
    pass


class User(Base):
    """Власник робочого простору. Входить через будь-який зі своїх підключених TikTok-акаунтів."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    display_name: Mapped[str] = mapped_column(String(255), default="")
    avatar_url: Mapped[str] = mapped_column(Text, default="")
    suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    accounts: Mapped[list["Account"]] = relationship(back_populates="user", cascade="all, delete-orphan",
                                                     order_by="Account.id")
    posts: Mapped[list["Post"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    uploads: Mapped[list["Upload"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class Account(Base):
    """Підключений TikTok-акаунт з власними токенами."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    open_id: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(255), default="")
    avatar_url: Mapped[str] = mapped_column(Text, default="")
    access_token_enc: Mapped[str] = mapped_column(Text, default="")
    refresh_token_enc: Mapped[str] = mapped_column(Text, default="")
    access_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    refresh_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    scopes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="accounts")
    posts: Mapped[list["Post"]] = relationship(back_populates="account", cascade="all, delete-orphan")


class Post(Base):
    __tablename__ = "posts"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    mode: Mapped[str] = mapped_column(String(16))  # direct | draft
    # scheduled | publishing | processing | published | drafted | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), index=True, default="scheduled")
    caption: Mapped[str] = mapped_column(Text, default="")
    privacy_level: Mapped[str] = mapped_column(String(40), default="")
    disable_comment: Mapped[bool] = mapped_column(Boolean, default=False)
    disable_duet: Mapped[bool] = mapped_column(Boolean, default=False)
    disable_stitch: Mapped[bool] = mapped_column(Boolean, default=False)
    brand_organic: Mapped[bool] = mapped_column(Boolean, default=False)
    brand_content: Mapped[bool] = mapped_column(Boolean, default=False)
    media_path: Mapped[str] = mapped_column(Text, default="")
    media_deleted: Mapped[bool] = mapped_column(Boolean, default=False)
    original_filename: Mapped[str] = mapped_column(String(255), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration_sec: Mapped[int] = mapped_column(Integer, default=0)
    scheduled_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    publish_id: Mapped[str] = mapped_column(String(128), default="")
    fail_reason: Mapped[str] = mapped_column(Text, default="")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_polled_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    user: Mapped[User] = relationship(back_populates="posts")
    account: Mapped[Account] = relationship(back_populates="posts")


class Upload(Base):
    """Завантажене, але ще не прив'язане до поста відео (композер завантажує файл окремо, з прогресом)."""

    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    path: Mapped[str] = mapped_column(Text)
    filename: Mapped[str] = mapped_column(String(255), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration_sec: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="uploads")


class AbuseReport(Base):
    """Скарга на порушення, подана через форму /report."""

    __tablename__ = "abuse_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    email: Mapped[str] = mapped_column(String(255), default="")
    reason: Mapped[str] = mapped_column(String(64), default="")
    reference: Mapped[str] = mapped_column(String(500), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | closed
    resolution: Mapped[str] = mapped_column(Text, default="")
    handled_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)


ACTIVE_STATUSES = ("scheduled", "publishing", "processing")
FINAL_STATUSES = ("published", "drafted", "failed", "cancelled")


def _aware(value):
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def migrate_legacy(engine) -> bool:
    """Переносить дані зі старої схеми (один TikTok-акаунт = один користувач) у нову (користувач + акаунти).
    Безпечна: нічого не робить, якщо стара схема не знайдена."""
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    if "users" not in tables or "accounts" in tables:
        return False
    if "open_id" not in {c["name"] for c in insp.get_columns("users")}:
        return False

    md = MetaData()
    legacy = {name: Table(name, md, autoload_with=engine) for name in ("users", "posts", "uploads") if name in tables}
    with engine.begin() as conn:
        users = [dict(r._mapping) for r in conn.execute(select(legacy["users"]))]
        posts = [dict(r._mapping) for r in conn.execute(select(legacy["posts"]))] if "posts" in legacy else []
        uploads = [dict(r._mapping) for r in conn.execute(select(legacy["uploads"]))] if "uploads" in legacy else []
        for name in ("uploads", "posts", "users"):
            if name in legacy:
                conn.execute(text(f"DROP TABLE {name}"))

    Base.metadata.create_all(engine)

    with engine.begin() as conn:
        user_map: dict[int, int] = {}
        account_map: dict[int, int] = {}
        for u in users:
            new_user = conn.execute(insert(User.__table__).values(
                display_name=u.get("display_name") or "", avatar_url=u.get("avatar_url") or "",
                suspended=False, created_at=_aware(u.get("created_at")) or utcnow()))
            user_map[u["id"]] = new_user.inserted_primary_key[0]
            new_acc = conn.execute(insert(Account.__table__).values(
                user_id=user_map[u["id"]], open_id=u["open_id"], display_name=u.get("display_name") or "",
                avatar_url=u.get("avatar_url") or "", access_token_enc=u.get("access_token_enc") or "",
                refresh_token_enc=u.get("refresh_token_enc") or "",
                access_expires_at=_aware(u.get("access_expires_at")),
                refresh_expires_at=_aware(u.get("refresh_expires_at")),
                scopes=u.get("scopes") or "", created_at=_aware(u.get("created_at")) or utcnow()))
            account_map[u["id"]] = new_acc.inserted_primary_key[0]
        post_cols = {c.name for c in Post.__table__.columns}
        for p in posts:
            if p["user_id"] not in user_map:
                continue
            row = {k: _aware(v) for k, v in p.items() if k in post_cols}
            row["user_id"], row["account_id"] = user_map[p["user_id"]], account_map[p["user_id"]]
            conn.execute(insert(Post.__table__).values(**row))
        up_cols = {c.name for c in Upload.__table__.columns}
        for up in uploads:
            if up["user_id"] not in user_map:
                continue
            row = {k: _aware(v) for k, v in up.items() if k in up_cols}
            row["user_id"] = user_map[up["user_id"]]
            conn.execute(insert(Upload.__table__).values(**row))
    return True


class Database:
    def __init__(self, url: str):
        kwargs = {"pool_pre_ping": True}
        if url.startswith("sqlite:///") and ":memory:" not in url:
            Path(url[len("sqlite:///"):]).parent.mkdir(parents=True, exist_ok=True)
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        self.engine = create_engine(url, **kwargs)
        if url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _pragmas(dbapi_conn, _):
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()
        self.session_factory = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        migrate_legacy(self.engine)
        Base.metadata.create_all(self.engine)

    def session(self):
        return self.session_factory()
