import secrets
import time
from collections import defaultdict, deque

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException, Request
from itsdangerous import BadSignature, URLSafeTimedSerializer


class Crypto:
    """Шифрування OAuth-токенів у базі."""

    def __init__(self, key: bytes):
        self._f = Fernet(key)

    def encrypt(self, value: str) -> str:
        return self._f.encrypt(value.encode()).decode() if value else ""

    def decrypt(self, value: str) -> str:
        if not value:
            return ""
        try:
            return self._f.decrypt(value.encode()).decode()
        except InvalidToken:
            return ""


class MediaSigner:
    """Підписані тимчасові посилання, за якими TikTok забирає відео (PULL_FROM_URL)."""

    def __init__(self, secret: str):
        self._s = URLSafeTimedSerializer(secret, salt="media-link")

    def sign(self, post_id: str) -> str:
        return self._s.dumps(post_id)

    def verify(self, token: str, max_age: int = 6 * 3600) -> str | None:
        try:
            return self._s.loads(token, max_age=max_age)
        except BadSignature:
            return None


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def check_csrf(request: Request, submitted: str | None) -> None:
    expected = request.session.get("csrf", "")
    if not expected or not submitted or not secrets.compare_digest(expected, submitted):
        raise HTTPException(status_code=403, detail="Invalid CSRF token. Reload the page and try again.")


class RateLimiter:
    """Простий ліміт запитів у пам'яті (для одного інстансу)."""

    def __init__(self):
        self._hits: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str, limit: int, window_sec: int) -> bool:
        now = time.monotonic()
        q = self._hits[key]
        while q and now - q[0] > window_sec:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True

    def reset(self) -> None:
        self._hits.clear()
