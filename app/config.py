import base64
import hashlib
import os
from dataclasses import dataclass
from typing import Mapping


def _truthy(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _normalize_db_url(url: str) -> str:
    # Railway віддає postgres:// або postgresql://, а SQLAlchemy з psycopg3 потребує драйвер у схемі
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


@dataclass(frozen=True)
class Settings:
    app_name: str
    public_base_url: str
    secret_key: str
    encryption_key: str
    database_url: str
    media_dir: str
    tiktok_client_key: str
    tiktok_client_secret: str
    tiktok_scopes: str
    tiktok_audited: bool
    contact_email: str
    max_upload_mb: int
    max_active_posts: int
    max_posts_per_day: int
    max_schedule_days: int
    max_accounts: int
    admin_open_ids: frozenset
    failed_retention_hours: int
    record_retention_days: int
    worker_enabled: bool

    @property
    def cookie_secure(self) -> bool:
        return self.public_base_url.startswith("https://")

    @property
    def redirect_uri(self) -> str:
        return f"{self.public_base_url}/auth/tiktok/callback"

    @property
    def fernet_key(self) -> bytes:
        if self.encryption_key:
            return self.encryption_key.encode()
        digest = hashlib.sha256(("enc:" + self.secret_key).encode()).digest()
        return base64.urlsafe_b64encode(digest)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env

        def req(name: str) -> str:
            value = (env.get(name) or "").strip()
            if not value:
                raise RuntimeError(f"Не задана змінна оточення {name}")
            return value

        media_dir = env.get("MEDIA_DIR", "/data/media")
        default_db = f"sqlite:///{os.path.dirname(media_dir.rstrip('/')) or '.'}/app.db"
        secret = req("SECRET_KEY")
        if len(secret) < 32:
            raise RuntimeError("SECRET_KEY має бути не коротшим за 32 символи")

        return cls(
            app_name=env.get("APP_NAME", "MGblisher"),
            public_base_url=req("PUBLIC_BASE_URL").rstrip("/"),
            secret_key=secret,
            encryption_key=env.get("ENCRYPTION_KEY", ""),
            database_url=_normalize_db_url(env.get("DATABASE_URL") or default_db),
            media_dir=media_dir,
            tiktok_client_key=req("TIKTOK_CLIENT_KEY"),
            tiktok_client_secret=req("TIKTOK_CLIENT_SECRET"),
            tiktok_scopes=env.get("TIKTOK_SCOPES", "user.info.basic,video.publish,video.upload"),
            tiktok_audited=_truthy(env.get("TIKTOK_AUDITED"), False),
            contact_email=env.get("CONTACT_EMAIL", "artemblonskij520@gmail.com"),
            max_upload_mb=int(env.get("MAX_UPLOAD_MB", "1024")),
            max_active_posts=int(env.get("MAX_ACTIVE_POSTS", "20")),
            max_posts_per_day=int(env.get("MAX_POSTS_PER_DAY", "15")),
            max_schedule_days=int(env.get("MAX_SCHEDULE_DAYS", "30")),
            max_accounts=int(env.get("MAX_ACCOUNTS", "4")),
            admin_open_ids=frozenset(x.strip() for x in env.get("ADMIN_OPEN_IDS", "").split(",") if x.strip()),
            failed_retention_hours=int(env.get("FAILED_RETENTION_HOURS", "72")),
            record_retention_days=int(env.get("RECORD_RETENTION_DAYS", "90")),
            worker_enabled=_truthy(env.get("WORKER_ENABLED"), True),
        )
