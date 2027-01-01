import logging
import os
import re
import secrets
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy import func, select, update
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .config import Settings
from .db import ACTIVE_STATUSES, AbuseReport, Account, Database, Post, Upload, User, utcnow
from .media import MediaStore, UploadError
from .security import Crypto, MediaSigner, RateLimiter, check_csrf, csrf_token
from .tiktok import TikTokClient, TikTokError
from .worker import Worker

log = logging.getLogger("app")
BASE = Path(__file__).parent
MAX_CAPTION = 2200
MAX_PENDING_UPLOADS = 5
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
REPORT_REASONS = {
    "illegal": "Illegal content",
    "abuse": "Child safety, violence, hate or harassment",
    "copyright": "Copyright or trademark infringement",
    "spam": "Spam, scam or misleading content",
    "impersonation": "Impersonation",
    "other": "Something else",
}


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        self.message, self.status = message, status
        super().__init__(message)


class PostPayload(BaseModel):
    account_id: int | None = None
    upload_id: str | None = None
    mode: str = "direct"
    caption: str = ""
    privacy_level: str = ""
    allow_comment: bool = False
    allow_duet: bool = False
    allow_stitch: bool = False
    commercial: bool = False
    brand_organic: bool = False
    brand_content: bool = False
    consent: bool = False
    when: str = "now"
    scheduled_local: str = ""
    tz: str = "UTC"


def create_app(settings: Settings | None = None, tiktok: TikTokClient | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    db = Database(settings.database_url)
    db.create_all()
    crypto = Crypto(settings.fernet_key)
    signer = MediaSigner(settings.secret_key)
    store = MediaStore(settings.media_dir)
    tiktok = tiktok or TikTokClient(settings.tiktok_client_key, settings.tiktok_client_secret,
                                    settings.redirect_uri, settings.tiktok_scopes)
    limiter = RateLimiter()
    worker = Worker(settings, db, crypto, signer, tiktok, store)
    templates = Jinja2Templates(directory=str(BASE / "templates"))
    verify_dir = BASE / "verify"

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if settings.worker_enabled:
            worker.start()
        yield
        worker.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.worker, app.state.limiter, app.state.db = worker, limiter, db
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, same_site="lax",
                       https_only=settings.cookie_secure, max_age=14 * 86400)
    app.mount("/static", StaticFiles(directory=str(BASE / "static")), name="static")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: https:; media-src 'self' blob:; "
            "style-src 'self'; script-src 'self'; base-uri 'none'; form-action 'self'; "
            "connect-src 'self'; frame-ancestors 'none'",
        )
        if settings.cookie_secure:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return resp

    # ---------- допоміжне ----------
    def get_db():
        s = db.session()
        try:
            yield s
        finally:
            s.close()

    def flash(request: Request, message: str, level: str = "info") -> None:
        request.session["flash"] = {"message": message, "level": level}

    def current_user(request: Request, s) -> User | None:
        uid = request.session.get("uid")
        user = s.get(User, uid) if uid else None
        if user and user.suspended:
            request.session.clear()
            flash(request, f"This workspace is suspended. Contact {settings.contact_email} if you think this is a mistake.", "error")
            return None
        return user

    def is_admin(user: User | None) -> bool:
        return bool(user) and any(a.open_id in settings.admin_open_ids for a in user.accounts)

    def require_user(request: Request, s) -> User:
        user = current_user(request, s)
        if not user:
            raise HTTPException(status_code=303, headers={"Location": "/"})
        return user

    def require_admin(request: Request, s) -> User:
        user = require_user(request, s)
        if not is_admin(user):
            raise HTTPException(404, "Page not found")
        return user

    def api_user(request: Request, s) -> User:
        user = current_user(request, s)
        if not user:
            raise ApiError("Your session expired. Please log in again.", 401)
        return user

    def api_csrf(request: Request) -> None:
        try:
            check_csrf(request, request.headers.get("x-csrf-token"))
        except HTTPException:
            raise ApiError("Your session expired. Reload the page and try again.", 403)

    def counts_for(s, user: User) -> dict:
        q = s.scalar(select(func.count()).select_from(Post).where(
            Post.user_id == user.id, Post.status.in_(ACTIVE_STATUSES)))
        h = s.scalar(select(func.count()).select_from(Post).where(
            Post.user_id == user.id, Post.status.not_in(ACTIVE_STATUSES)))
        return {"queue": q, "history": h}

    def render(request: Request, name: str, status_code: int = 200, **ctx):
        s = ctx.pop("_session", None)
        user = ctx.pop("user", None)
        if user is None and s is not None:
            user = current_user(request, s)
        base_ctx = {
            "request": request, "settings": settings, "app_name": settings.app_name,
            "user": user, "accounts": list(user.accounts) if user else [], "is_admin": is_admin(user),
            "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
            "now_year": datetime.now().year, "max_upload_mb": settings.max_upload_mb,
            "max_days": settings.max_schedule_days, "report_reasons": REPORT_REASONS,
        }
        base_ctx.update(ctx)
        return templates.TemplateResponse(request, name, base_ctx, status_code=status_code)

    def client_ip(request: Request) -> str:
        fwd = request.headers.get("x-forwarded-for", "")
        return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?"))

    @app.exception_handler(ApiError)
    async def api_error(_: Request, exc: ApiError):
        return JSONResponse({"error": exc.message}, status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": "The request was not valid. Reload the page and try again."}, status_code=400)
        return render(request, "error.html", status_code=422, title="Invalid request", detail="The request was not valid.")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code in (301, 302, 303, 307, 308) and exc.headers and "Location" in exc.headers:
            return RedirectResponse(exc.headers["Location"], status_code=exc.status_code)
        if request.url.path.startswith("/api/"):
            return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)
        titles = {403: "Access denied", 404: "Page not found", 429: "Too many requests"}
        return render(request, "error.html", status_code=exc.status_code,
                      title=titles.get(exc.status_code, "Something went wrong"), detail=str(exc.detail))

    # ---------- публічні сторінки ----------
    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, s=Depends(get_db)):
        return render(request, "index.html", _session=s)

    @app.get("/privacy", response_class=HTMLResponse)
    def privacy(request: Request, s=Depends(get_db)):
        return render(request, "privacy.html", _session=s)

    @app.get("/terms", response_class=HTMLResponse)
    def terms(request: Request, s=Depends(get_db)):
        return render(request, "terms.html", _session=s)

    @app.get("/contact", response_class=HTMLResponse)
    def contact(request: Request, s=Depends(get_db)):
        return render(request, "contact.html", _session=s)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    # Файли підтвердження власності домену TikTok: кореневі та в /media/ (для URL prefix)
    def _verify_handler(path: Path):
        def handler():
            return PlainTextResponse(path.read_text(encoding="utf-8").strip())
        return handler

    verify_files = {p.name: p for p in verify_dir.glob("*.txt")}
    for name, path in verify_files.items():
        app.add_api_route(f"/{name}", _verify_handler(path), methods=["GET"], include_in_schema=False)

    # ---------- скарги на порушення ----------
    @app.get("/report", response_class=HTMLResponse)
    def report_form(request: Request, s=Depends(get_db)):
        return render(request, "report.html", _session=s, form={})

    @app.post("/report")
    def report_submit(request: Request, csrf: str = Form(""), email: str = Form(""), reason: str = Form(""),
                      reference: str = Form(""), description: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        form = {"email": email, "reason": reason, "reference": reference, "description": description}
        error = ""
        if not limiter.allow(f"report:{client_ip(request)}", 5, 3600):
            error = "Too many reports from this address. Please try again later or email us."
        elif not EMAIL_RE.match(email.strip()) or len(email) > 255:
            error = "Enter a valid email address so we can reply to you."
        elif reason not in REPORT_REASONS:
            error = "Select what the report is about."
        elif len(description.strip()) < 10:
            error = "Please describe the problem in a few words (at least 10 characters)."
        elif len(description) > 3000 or len(reference) > 500:
            error = "The report is too long."
        if error:
            return render(request, "report.html", status_code=400, _session=s, form=form, error=error)
        s.add(AbuseReport(email=email.strip(), reason=reason, reference=reference.strip(), description=description.strip()))
        s.commit()
        flash(request, "Thank you. Your report was received and will be reviewed. We will reply to the email you provided.", "success")
        return RedirectResponse("/", status_code=303)

    # ---------- вхід та підключення акаунтів TikTok ----------
    def _start_oauth(request: Request, connect: bool):
        state = secrets.token_urlsafe(24)
        request.session["oauth_state"] = state
        request.session["oauth_connect"] = connect
        return RedirectResponse(tiktok.authorize_url(state), status_code=303)

    @app.get("/auth/tiktok/login")
    def login(request: Request):
        if not limiter.allow(f"login:{client_ip(request)}", 20, 300):
            raise HTTPException(429, "Too many login attempts. Please wait a few minutes.")
        return _start_oauth(request, False)

    @app.get("/auth/tiktok/connect")
    def connect_account(request: Request, s=Depends(get_db)):
        user = require_user(request, s)
        if len(user.accounts) >= settings.max_accounts:
            flash(request, f"You can connect at most {settings.max_accounts} TikTok accounts.", "error")
            return RedirectResponse("/settings", status_code=303)
        if not limiter.allow(f"login:{client_ip(request)}", 20, 300):
            raise HTTPException(429, "Too many attempts. Please wait a few minutes.")
        return _start_oauth(request, True)

    def _store_tokens(acc: Account, ts, info: dict, now: datetime) -> None:
        acc.display_name = info.get("display_name", "") or acc.display_name
        acc.avatar_url = info.get("avatar_url", "") or acc.avatar_url
        acc.access_token_enc = crypto.encrypt(ts.access_token)
        acc.refresh_token_enc = crypto.encrypt(ts.refresh_token)
        acc.access_expires_at = now + timedelta(seconds=ts.expires_in)
        acc.refresh_expires_at = now + timedelta(seconds=ts.refresh_expires_in)
        acc.scopes = ts.scope

    @app.get("/auth/tiktok/callback")
    def callback(request: Request, code: str | None = None, state: str | None = None,
                 error: str | None = None, s=Depends(get_db)):
        expected = request.session.pop("oauth_state", None)
        connect_mode = bool(request.session.pop("oauth_connect", False))
        back = "/settings" if connect_mode else "/"
        if error:
            flash(request, "TikTok authorization was cancelled or denied.", "error")
            return RedirectResponse(back, status_code=303)
        if not code or not state or not expected or not secrets.compare_digest(state, expected):
            raise HTTPException(400, "Invalid login request. Please start the login again.")
        try:
            ts = tiktok.exchange_code(code)
            info = tiktok.user_info(ts.access_token)
        except TikTokError as exc:
            log.warning("TikTok login failed: %s (%s)", exc.code, exc.log_id)
            flash(request, f"Login with TikTok failed: {exc.friendly}", "error")
            return RedirectResponse(back, status_code=303)
        open_id = ts.open_id or info.get("open_id", "")
        if not open_id:
            raise HTTPException(400, "TikTok did not return an account identifier.")
        now = utcnow()
        acc = s.scalar(select(Account).where(Account.open_id == open_id))

        if connect_mode:
            user = current_user(request, s)
            if not user:
                raise HTTPException(400, "Your session expired. Please log in again.")
            if acc and acc.user_id != user.id:
                flash(request, "This TikTok account is already connected to another workspace.", "error")
                return RedirectResponse("/settings", status_code=303)
            if acc is None:
                if len(user.accounts) >= settings.max_accounts:
                    flash(request, f"You can connect at most {settings.max_accounts} TikTok accounts.", "error")
                    return RedirectResponse("/settings", status_code=303)
                acc = Account(user_id=user.id, open_id=open_id)
                s.add(acc)
            _store_tokens(acc, ts, info, now)
            s.commit()
            flash(request, f"Connected {acc.display_name or 'TikTok account'}.", "success")
            return RedirectResponse("/settings", status_code=303)

        if acc is not None:
            user = acc.user
        else:
            user = User(display_name=info.get("display_name", ""), avatar_url=info.get("avatar_url", ""))
            s.add(user)
            acc = Account(user=user, open_id=open_id)
            s.add(acc)
        if user.suspended:
            flash(request, f"This workspace is suspended. Contact {settings.contact_email} if you think this is a mistake.", "error")
            return RedirectResponse("/", status_code=303)
        _store_tokens(acc, ts, info, now)
        s.commit()
        request.session.clear()  # новий сеанс після входу
        request.session["uid"] = user.id
        return RedirectResponse("/dashboard", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form("")):
        check_csrf(request, csrf)
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    # ---------- сторінки кабінету ----------
    def _filter_account(user: User, account: int | None) -> int | None:
        return account if account and any(a.id == account for a in user.accounts) else None

    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard(request: Request, account: int | None = None, s=Depends(get_db)):
        user = require_user(request, s)
        acc_id = _filter_account(user, account)
        q = select(Post).where(Post.user_id == user.id, Post.status.in_(ACTIVE_STATUSES))
        if acc_id:
            q = q.where(Post.account_id == acc_id)
        posts = list(s.scalars(q.order_by(Post.scheduled_at.asc()).limit(200)))
        return render(request, "dashboard.html", user=user, posts=posts, section="queue",
                      counts=counts_for(s, user), filter_account=acc_id)

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request, account: int | None = None, s=Depends(get_db)):
        user = require_user(request, s)
        acc_id = _filter_account(user, account)
        q = select(Post).where(Post.user_id == user.id, Post.status.not_in(ACTIVE_STATUSES))
        if acc_id:
            q = q.where(Post.account_id == acc_id)
        posts = list(s.scalars(q.order_by(Post.scheduled_at.desc()).limit(100)))
        return render(request, "history.html", user=user, posts=posts, section="history",
                      counts=counts_for(s, user), filter_account=acc_id)

    @app.get("/calendar", response_class=HTMLResponse)
    def calendar(request: Request, s=Depends(get_db)):
        user = require_user(request, s)
        posts = s.scalars(select(Post).where(Post.user_id == user.id)
                          .order_by(Post.scheduled_at.desc()).limit(300))
        data = [{"id": p.id, "at": p.scheduled_at.isoformat(), "status": p.status,
                 "caption": (p.caption or "")[:80], "file": p.original_filename}
                for p in posts]
        return render(request, "calendar.html", user=user, posts_json=data, section="queue",
                      counts=counts_for(s, user))

    @app.get("/settings", response_class=HTMLResponse)
    def account_settings(request: Request, s=Depends(get_db)):
        user = require_user(request, s)
        return render(request, "settings.html", user=user, section="settings")

    @app.get("/compose")
    def compose_redirect(date: str | None = None):
        """Старе посилання: форма тепер відкривається вікном на сторінці кабінету."""
        url = "/dashboard?new=1"
        if date and DATE_RE.match(date):
            url += f"&date={date}"
        return RedirectResponse(url, status_code=303)

    # ---------- дії над постами ----------
    def _own_post(s, user: User, post_id: str) -> Post:
        post = s.get(Post, post_id)
        if not post or post.user_id != user.id:
            raise HTTPException(404, "Post not found")
        return post

    def _cancel_post_row(s, post: Post) -> bool:
        res = s.execute(update(Post).where(Post.id == post.id, Post.status == "scheduled")
                        .values(status="cancelled", finished_at=utcnow(), updated_at=utcnow(), media_deleted=True))
        if res.rowcount == 1 and post.media_path and store.is_inside(post.media_path):
            store.delete(post.media_path)
        return res.rowcount == 1

    @app.post("/posts/{post_id}/cancel")
    def cancel_post(post_id: str, request: Request, csrf: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        user = require_user(request, s)
        post = _own_post(s, user, post_id)
        if _cancel_post_row(s, post):
            s.commit()
            flash(request, "The scheduled post was deleted and its video was removed.", "success")
        else:
            s.rollback()
            flash(request, "Only scheduled posts can be deleted.", "error")
        return RedirectResponse("/dashboard", status_code=303)

    @app.post("/posts/{post_id}/publish-now")
    def publish_now(post_id: str, request: Request, csrf: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        user = require_user(request, s)
        post = _own_post(s, user, post_id)
        res = s.execute(update(Post).where(Post.id == post.id, Post.status == "scheduled")
                        .values(scheduled_at=utcnow(), updated_at=utcnow()))
        s.commit()
        if res.rowcount != 1:
            flash(request, "This post can no longer be sent from here.", "error")
        else:
            flash(request, "Sending to TikTok now. It can take a few minutes to appear on your profile.", "success")
        return RedirectResponse("/dashboard", status_code=303)

    @app.get("/posts/{post_id}/video")
    def post_video(post_id: str, request: Request, s=Depends(get_db)):
        """Відео для превʼю в кабінеті. Лише власник і лише поки файл не видалено."""
        user = require_user(request, s)
        post = _own_post(s, user, post_id)
        if post.media_deleted or not post.media_path or not os.path.exists(post.media_path) \
                or not store.is_inside(post.media_path):
            raise HTTPException(404, "Video not available")
        ctype = "video/quicktime" if post.media_path.endswith(".mov") else "video/mp4"
        return FileResponse(post.media_path, media_type=ctype, headers={"Cache-Control": "private, no-store"})

    # ---------- керування акаунтами й даними ----------
    def _revoke(account: Account) -> None:
        try:
            token = crypto.decrypt(account.access_token_enc)
            if token:
                tiktok.revoke(token)
        except Exception:
            log.warning("Не вдалося відкликати токен TikTok для акаунта %s", account.id)

    @app.post("/accounts/{account_id}/disconnect")
    def disconnect_account(account_id: int, request: Request, csrf: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        user = require_user(request, s)
        acc = s.get(Account, account_id)
        if not acc or acc.user_id != user.id:
            raise HTTPException(404, "Account not found")
        if len(user.accounts) <= 1:
            flash(request, "This is your only connected account. Use “Delete my data” to remove everything.", "error")
            return RedirectResponse("/settings", status_code=303)
        _revoke(acc)
        for post in acc.posts:
            if post.media_path and store.is_inside(post.media_path):
                store.delete(post.media_path)
        s.delete(acc)
        s.commit()
        flash(request, "The account was disconnected and its posts and videos were deleted.", "success")
        return RedirectResponse("/settings", status_code=303)

    @app.post("/account/delete")
    def delete_account(request: Request, csrf: str = Form(""), confirm: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        user = require_user(request, s)
        if confirm != "yes":
            flash(request, "Please tick the confirmation box to delete your data.", "error")
            return RedirectResponse("/settings", status_code=303)
        for acc in user.accounts:
            _revoke(acc)
        for path in [p.media_path for p in user.posts] + [u.path for u in user.uploads]:
            if path and store.is_inside(path):
                store.delete(path)
        s.delete(user)
        s.commit()
        request.session.clear()
        flash(request, "Your data was deleted and your TikTok accounts were disconnected.", "success")
        return RedirectResponse("/", status_code=303)

    # ---------- модерація ----------
    @app.get("/admin", response_class=HTMLResponse)
    def admin_page(request: Request, s=Depends(get_db)):
        user = require_admin(request, s)
        reports = list(s.scalars(select(AbuseReport).order_by(
            (AbuseReport.status == "open").desc(), AbuseReport.created_at.desc()).limit(200)))
        users = list(s.scalars(select(User).order_by(User.id.desc()).limit(200)))
        post_counts = dict(s.execute(select(Post.user_id, func.count()).group_by(Post.user_id)).all())
        return render(request, "admin.html", user=user, section="admin", reports=reports, users=users,
                      post_counts=post_counts)

    @app.post("/admin/reports/{report_id}/close")
    def admin_close_report(report_id: int, request: Request, csrf: str = Form(""), resolution: str = Form(""),
                           s=Depends(get_db)):
        check_csrf(request, csrf)
        require_admin(request, s)
        rep = s.get(AbuseReport, report_id)
        if not rep:
            raise HTTPException(404, "Report not found")
        rep.status, rep.resolution, rep.handled_at = "closed", resolution.strip()[:2000], utcnow()
        s.commit()
        flash(request, "Report closed.", "success")
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/users/{user_id}/suspend")
    def admin_suspend(user_id: int, request: Request, csrf: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        admin = require_admin(request, s)
        target = s.get(User, user_id)
        if not target or target.id == admin.id:
            raise HTTPException(404, "User not found")
        target.suspended = True
        for post in target.posts:
            if post.status == "scheduled":
                _cancel_post_row(s, post)
        for up in list(target.uploads):
            if store.is_inside(up.path):
                store.delete(up.path)
            s.delete(up)
        s.commit()
        flash(request, "Workspace suspended: scheduled posts were cancelled and uploaded videos deleted.", "success")
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/users/{user_id}/unsuspend")
    def admin_unsuspend(user_id: int, request: Request, csrf: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        require_admin(request, s)
        target = s.get(User, user_id)
        if not target:
            raise HTTPException(404, "User not found")
        target.suspended = False
        s.commit()
        flash(request, "Workspace restored.", "success")
        return RedirectResponse("/admin", status_code=303)

    # ---------- API композера ----------
    def _account_for(user: User, account_id: int | None) -> Account:
        if account_id is None:
            if len(user.accounts) == 1:
                return user.accounts[0]
            raise ApiError("Choose which TikTok account to post to.")
        for acc in user.accounts:
            if acc.id == account_id:
                return acc
        raise ApiError("That TikTok account is not connected to your workspace.", 404)

    def _creator_for(s, account: Account):
        """Свіжа інформація про автора. Повертає (creator|None, error|None)."""
        try:
            token = worker.access_token_for(s, account, utcnow())
            return tiktok.creator_info(token), None
        except TikTokError as exc:
            return None, exc.friendly

    @app.get("/api/creator")
    def api_creator(request: Request, account_id: int | None = None, s=Depends(get_db)):
        user = api_user(request, s)
        acc = _account_for(user, account_id)
        if not limiter.allow(f"creator:{user.id}", 200, 3600):
            raise ApiError("Too many requests. Please wait a bit.", 429)
        creator, err = _creator_for(s, acc)
        return {"creator": asdict(creator) if creator else None, "error": err, "account_id": acc.id,
                "scopes": acc.scopes or "", "audited": settings.tiktok_audited}

    @app.post("/api/uploads")
    def api_upload(request: Request, video: UploadFile = File(...), s=Depends(get_db)):
        user = api_user(request, s)
        api_csrf(request)
        if not limiter.allow(f"upl:{user.id}", 30, 3600):
            raise ApiError("Too many uploads in the last hour. Please try again later.", 429)
        pending = s.scalar(select(func.count()).select_from(Upload).where(Upload.user_id == user.id))
        if pending >= MAX_PENDING_UPLOADS:
            raise ApiError("Too many unfinished uploads. Remove one and try again.")
        try:
            path, size = store.save_upload(video.filename or "", video.file, settings.max_upload_mb * 1024 * 1024)
        except UploadError as exc:
            raise ApiError(str(exc))
        try:
            duration = store.duration_seconds(path)
        except UploadError as exc:
            store.delete(path)
            raise ApiError(str(exc))
        up = Upload(user_id=user.id, path=path, filename=os.path.basename(video.filename or "")[:255],
                    size_bytes=size, duration_sec=int(duration + 0.999))
        s.add(up)
        s.commit()
        return {"id": up.id, "filename": up.filename, "size": size, "duration": up.duration_sec}

    @app.delete("/api/uploads/{upload_id}")
    def api_delete_upload(upload_id: str, request: Request, s=Depends(get_db)):
        user = api_user(request, s)
        api_csrf(request)
        up = s.get(Upload, upload_id)
        if up and up.user_id == user.id:
            if store.is_inside(up.path):
                store.delete(up.path)
            s.delete(up)
            s.commit()
        return {"ok": True}

    def _pending_upload(s, user: User, upload_id: str) -> Upload:
        up = s.get(Upload, upload_id)
        if not up or up.user_id != user.id or not os.path.exists(up.path):
            raise ApiError("The uploaded video was not found. Please upload it again.")
        return up

    def _build_fields(s, account: Account, p: PostPayload, duration_sec: int) -> dict:
        """Спільна перевірка для створення й редагування поста. Повертає поля для запису в базу."""
        now = utcnow()
        if p.mode not in ("direct", "draft"):
            raise ApiError("Unknown publishing mode.")
        caption = p.caption.replace("\r\n", "\n").strip()
        if len(caption) > MAX_CAPTION:
            raise ApiError(f"The caption is too long ({len(caption)} characters, the limit is {MAX_CAPTION}).")

        if p.when == "later":
            try:
                zone = ZoneInfo(p.tz)
            except Exception:
                zone = timezone.utc
            try:
                local = datetime.strptime(p.scheduled_local, "%Y-%m-%dT%H:%M").replace(tzinfo=zone)
            except ValueError:
                raise ApiError("Choose a valid date and time for scheduling.")
            scheduled_at = local.astimezone(timezone.utc)
            if scheduled_at < now + timedelta(minutes=1):
                raise ApiError("The scheduled time must be in the future.")
            if scheduled_at > now + timedelta(days=settings.max_schedule_days):
                raise ApiError(f"You can schedule at most {settings.max_schedule_days} days ahead.")
        else:
            scheduled_at = now

        fields = dict(mode=p.mode, caption=caption, scheduled_at=scheduled_at, privacy_level="",
                      disable_comment=False, disable_duet=False, disable_stitch=False,
                      brand_organic=False, brand_content=False)
        if p.mode == "direct":
            if "video.publish" not in (account.scopes or ""):
                raise ApiError("Direct posting permission was not granted for this account. Reconnect it and allow it, or use drafts.")
            creator, err = _creator_for(s, account)
            if creator is None:
                raise ApiError(f"Could not load your TikTok posting settings: {err}")
            if p.privacy_level not in creator.privacy_level_options:
                raise ApiError("Select who can view the video (privacy level).")
            if not settings.tiktok_audited and p.privacy_level != "SELF_ONLY":
                raise ApiError("Posts made through this app are currently limited by TikTok to the 'Only me' privacy level.")
            organic, branded = bool(p.brand_organic), bool(p.brand_content)
            if p.commercial and not (organic or branded):
                raise ApiError("You need to indicate if your content promotes yourself, a third party, or both.")
            if not p.commercial:
                organic = branded = False
            if branded and p.privacy_level == "SELF_ONLY":
                raise ApiError("Branded content visibility cannot be private.")
            if not p.consent:
                raise ApiError("Please confirm the declaration before posting.")
            limit = creator.max_video_post_duration_sec
            if limit and duration_sec > limit:
                raise ApiError(f"The video is {duration_sec} s long, but your TikTok account allows at most {limit} s.")
            fields.update(privacy_level=p.privacy_level, brand_organic=organic, brand_content=branded,
                          disable_comment=creator.comment_disabled or not p.allow_comment,
                          disable_duet=creator.duet_disabled or not p.allow_duet,
                          disable_stitch=creator.stitch_disabled or not p.allow_stitch)
        else:
            if "video.upload" not in (account.scopes or ""):
                raise ApiError("Draft upload permission was not granted for this account. Reconnect it and allow it.")
        return fields

    @app.post("/api/posts")
    def api_create_post(payload: PostPayload, request: Request, s=Depends(get_db)):
        user = api_user(request, s)
        api_csrf(request)
        if not limiter.allow(f"post:{user.id}", 40, 3600):
            raise ApiError("You have created too many posts in the last hour. Please try again later.", 429)
        now = utcnow()
        active = s.scalar(select(func.count()).select_from(Post).where(
            Post.user_id == user.id, Post.status.in_(ACTIVE_STATUSES)))
        if active >= settings.max_active_posts:
            raise ApiError(f"You can have at most {settings.max_active_posts} scheduled posts at a time.")
        today = s.scalar(select(func.count()).select_from(Post).where(
            Post.user_id == user.id, Post.created_at >= now - timedelta(hours=24)))
        if today >= settings.max_posts_per_day * max(1, len(user.accounts)):
            raise ApiError(f"Daily limit reached: at most {settings.max_posts_per_day} posts per account per 24 hours.")
        acc = _account_for(user, payload.account_id)
        if not payload.upload_id:
            raise ApiError("Upload a video first.")
        up = _pending_upload(s, user, payload.upload_id)
        fields = _build_fields(s, acc, payload, up.duration_sec)
        post = Post(user_id=user.id, account_id=acc.id, status="scheduled", media_path=up.path,
                    original_filename=up.filename, size_bytes=up.size_bytes, duration_sec=up.duration_sec, **fields)
        s.add(post)
        s.delete(up)  # файл тепер належить посту
        s.commit()
        if payload.when == "later":
            flash(request, "Your video is scheduled. It will be sent to TikTok at the chosen time.", "success")
        else:
            flash(request, "Your video was queued and will be sent to TikTok within a minute. "
                           "It may take a few more minutes for TikTok to process it.", "success")
        return {"ok": True, "id": post.id}

    @app.get("/api/posts/{post_id}")
    def api_get_post(post_id: str, request: Request, s=Depends(get_db)):
        user = api_user(request, s)
        post = s.get(Post, post_id)
        if not post or post.user_id != user.id:
            raise ApiError("Post not found.", 404)
        has_video = not post.media_deleted and bool(post.media_path) and os.path.exists(post.media_path)
        return {
            "id": post.id, "status": post.status, "mode": post.mode, "caption": post.caption,
            "account_id": post.account_id, "account_name": post.account.display_name,
            "privacy_level": post.privacy_level,
            "allow_comment": not post.disable_comment, "allow_duet": not post.disable_duet,
            "allow_stitch": not post.disable_stitch,
            "commercial": post.brand_organic or post.brand_content,
            "brand_organic": post.brand_organic, "brand_content": post.brand_content,
            "scheduled_at": post.scheduled_at.isoformat(), "filename": post.original_filename,
            "duration": post.duration_sec, "video_url": f"/posts/{post.id}/video" if has_video else "",
            "editable": post.status == "scheduled",
        }

    @app.put("/api/posts/{post_id}")
    def api_update_post(post_id: str, payload: PostPayload, request: Request, s=Depends(get_db)):
        user = api_user(request, s)
        api_csrf(request)
        post = s.get(Post, post_id)
        if not post or post.user_id != user.id:
            raise ApiError("Post not found.", 404)
        if post.status != "scheduled":
            raise ApiError("This post is already being sent and can no longer be edited.", 409)
        new_up, duration = None, post.duration_sec
        if payload.upload_id:
            new_up = _pending_upload(s, user, payload.upload_id)
            duration = new_up.duration_sec
        fields = _build_fields(s, post.account, payload, duration)
        old_path = post.media_path
        if new_up:
            fields.update(media_path=new_up.path, original_filename=new_up.filename,
                          size_bytes=new_up.size_bytes, duration_sec=new_up.duration_sec, media_deleted=False)
        res = s.execute(update(Post).where(Post.id == post.id, Post.status == "scheduled")
                        .values(updated_at=utcnow(), **fields))
        if res.rowcount != 1:  # воркер встиг забрати пост
            s.rollback()
            raise ApiError("This post is already being sent and can no longer be edited.", 409)
        if new_up:
            s.delete(new_up)
        s.commit()
        if new_up and old_path and old_path != new_up.path and store.is_inside(old_path):
            store.delete(old_path)
        flash(request, "Your changes were saved.", "success")
        return {"ok": True, "id": post.id}

    # ---------- віддача відео для TikTok (PULL_FROM_URL) ----------
    @app.api_route("/media/{token}", methods=["GET", "HEAD"])
    def media(token: str, s=Depends(get_db)):
        if token in verify_files:
            return PlainTextResponse(verify_files[token].read_text(encoding="utf-8").strip())
        name = token[:-4] if token.endswith(".mp4") else token
        post_id = signer.verify(name)
        post = s.get(Post, post_id) if post_id else None
        if not post or post.media_deleted or post.status not in ("publishing", "processing") \
                or not os.path.exists(post.media_path) or not store.is_inside(post.media_path):
            raise HTTPException(404, "Not found")
        ctype = "video/quicktime" if post.media_path.endswith(".mov") else "video/mp4"
        return FileResponse(post.media_path, media_type=ctype)

    return app


def get_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()
