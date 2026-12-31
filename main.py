import logging
import os
import secrets
import shutil
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from .config import Settings
from .db import ACTIVE_STATUSES, AccountLink, Database, Post, User, utcnow
from .media import MediaStore, UploadError
from .security import Crypto, MediaSigner, RateLimiter, check_csrf, csrf_token
from .tiktok import TikTokClient, TikTokError
from .worker import Worker

log = logging.getLogger("app")
BASE = Path(__file__).parent
MAX_CAPTION = 2200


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
            "style-src 'self'; script-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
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

    def group_accounts(s, user_id: int) -> list[User]:
        link = s.get(AccountLink, user_id)
        if not link:
            return [s.get(User, user_id)]
        return list(s.scalars(select(User).join(AccountLink, AccountLink.user_id == User.id)
                              .where(AccountLink.group_id == link.group_id).order_by(User.id)))

    def current_user(request: Request, s) -> User | None:
        uid = request.session.get("uid")
        user = s.get(User, uid) if uid else None
        if user:
            request.state.accounts = group_accounts(s, user.id)
        return user

    def require_user(request: Request, s) -> User:
        user = current_user(request, s)
        if not user:
            raise HTTPException(status_code=303, headers={"Location": "/"})
        return user

    def flash(request: Request, message: str, level: str = "info") -> None:
        request.session["flash"] = {"message": message, "level": level}

    def render(request: Request, name: str, status_code: int = 200, **ctx):
        s = ctx.pop("_session", None)
        user = ctx.pop("user", None)
        if user is None and s is not None:
            user = current_user(request, s)
        base_ctx = {
            "request": request, "settings": settings, "app_name": settings.app_name,
            "user": user, "accounts": getattr(request.state, "accounts", []), "csrf": csrf_token(request), "flash": request.session.pop("flash", None),
            "now_year": datetime.now().year,
        }
        base_ctx.update(ctx)
        return templates.TemplateResponse(request, name, base_ctx, status_code=status_code)

    def client_ip(request: Request) -> str:
        fwd = request.headers.get("x-forwarded-for", "")
        return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "?"))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code in (301, 302, 303, 307, 308) and exc.headers and "Location" in exc.headers:
            return RedirectResponse(exc.headers["Location"], status_code=exc.status_code)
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

    # ---------- вхід через TikTok ----------
    def start_login(request: Request, adding: bool):
        if not limiter.allow(f"login:{client_ip(request)}", 20, 300):
            raise HTTPException(429, "Too many login attempts. Please wait a few minutes.")
        state = secrets.token_urlsafe(24)
        request.session["oauth_state"] = state
        request.session["oauth_adding"] = adding
        return RedirectResponse(tiktok.authorize_url(state, force_screen=adding), status_code=303)

    @app.get("/auth/tiktok/login")
    def login(request: Request):
        return start_login(request, adding=False)

    @app.get("/auth/tiktok/add")
    def add_account(request: Request, s=Depends(get_db)):
        require_user(request, s)
        return start_login(request, adding=True)

    @app.get("/auth/tiktok/callback")
    def callback(request: Request, code: str | None = None, state: str | None = None,
                 error: str | None = None, s=Depends(get_db)):
        expected = request.session.pop("oauth_state", None)
        adding = request.session.pop("oauth_adding", False)
        if error:
            flash(request, "TikTok authorization was cancelled or denied.", "error")
            return RedirectResponse("/", status_code=303)
        if not code or not state or not expected or not secrets.compare_digest(state, expected):
            raise HTTPException(400, "Invalid login request. Please start the login again.")
        try:
            ts = tiktok.exchange_code(code)
            info = tiktok.user_info(ts.access_token)
        except TikTokError as exc:
            log.warning("TikTok login failed: %s (%s)", exc.code, exc.log_id)
            flash(request, f"Login with TikTok failed: {exc.friendly}", "error")
            return RedirectResponse("/", status_code=303)
        open_id = ts.open_id or info.get("open_id", "")
        if not open_id:
            raise HTTPException(400, "TikTok did not return an account identifier.")
        now = utcnow()
        user = s.scalar(select(User).where(User.open_id == open_id))
        if user is None:
            user = User(open_id=open_id)
            s.add(user)
        user.display_name = info.get("display_name", "") or user.display_name
        user.avatar_url = info.get("avatar_url", "") or user.avatar_url
        user.access_token_enc = crypto.encrypt(ts.access_token)
        user.refresh_token_enc = crypto.encrypt(ts.refresh_token)
        user.access_expires_at = now + timedelta(seconds=ts.expires_in)
        user.refresh_expires_at = now + timedelta(seconds=ts.refresh_expires_in)
        user.scopes = ts.scope
        s.flush()
        previous = current_user(request, s)
        already = previous is not None and user.id in [a.id for a in request.state.accounts]
        link = s.get(AccountLink, user.id)
        if link is None:
            link = AccountLink(user_id=user.id, group_id=secrets.token_hex(16))
            s.add(link)
        if previous is not None and previous.id != user.id:
            # вхід, коли вже є сеанс: акаунт приєднується до поточного кабінету
            own = s.get(AccountLink, previous.id)
            if own is None:
                own = AccountLink(user_id=previous.id, group_id=secrets.token_hex(16))
                s.add(own)
            link.group_id = own.group_id
        s.commit()
        request.session.clear()  # новий сеанс після входу
        request.session["uid"] = user.id
        if adding and already:
            flash(request, "TikTok returned an account that is already connected. To add another one, "
                           "log out on tiktok.com (or switch accounts there) and try again.", "error")
        elif adding:
            flash(request, "The TikTok account was added.", "success")
        return RedirectResponse("/dashboard", status_code=303)

    @app.post("/accounts/switch")
    def switch_account(request: Request, csrf: str = Form(""), account_id: int = Form(...), s=Depends(get_db)):
        check_csrf(request, csrf)
        require_user(request, s)
        if account_id not in [a.id for a in request.state.accounts]:
            raise HTTPException(404, "Account not found")
        request.session["uid"] = account_id
        return RedirectResponse("/dashboard", status_code=303)

    @app.post("/logout")
    def logout(request: Request, csrf: str = Form("")):
        check_csrf(request, csrf)
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    # ---------- кабінет ----------
    @app.get("/dashboard", response_class=HTMLResponse)
    def dashboard(request: Request, s=Depends(get_db)):
        user = require_user(request, s)
        posts = list(s.scalars(select(Post).where(Post.user_id == user.id, Post.status.in_(ACTIVE_STATUSES))
                               .order_by(Post.scheduled_at.asc()).limit(200)))
        return render(request, "dashboard.html", user=user, posts=posts, section="queue")

    @app.get("/history", response_class=HTMLResponse)
    def history(request: Request, s=Depends(get_db)):
        user = require_user(request, s)
        posts = list(s.scalars(select(Post).where(Post.user_id == user.id, Post.status.not_in(ACTIVE_STATUSES))
                               .order_by(Post.scheduled_at.desc()).limit(100)))
        return render(request, "history.html", user=user, posts=posts, section="history")

    @app.get("/calendar", response_class=HTMLResponse)
    def calendar(request: Request, s=Depends(get_db)):
        user = require_user(request, s)
        posts = s.scalars(select(Post).where(Post.user_id == user.id)
                          .order_by(Post.scheduled_at.desc()).limit(300))
        data = [{"id": p.id, "at": p.scheduled_at.isoformat(), "status": p.status,
                 "caption": (p.caption or "")[:80], "file": p.original_filename}
                for p in posts]
        return render(request, "calendar.html", user=user, posts_json=data, section="calendar")

    @app.get("/settings", response_class=HTMLResponse)
    def account_settings(request: Request, s=Depends(get_db)):
        user = require_user(request, s)
        return render(request, "settings.html", user=user, section="settings")

    @app.post("/posts/{post_id}/cancel")
    def cancel_post(post_id: str, request: Request, csrf: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        user = require_user(request, s)
        post = s.get(Post, post_id)
        if not post or post.user_id != user.id:
            raise HTTPException(404, "Post not found")
        if post.status != "scheduled":
            flash(request, "Only scheduled posts can be cancelled.", "error")
        else:
            post.status, post.finished_at, post.updated_at = "cancelled", utcnow(), utcnow()
            if post.media_path and store.is_inside(post.media_path):
                store.delete(post.media_path)
            post.media_deleted = True
            s.commit()
            flash(request, "The scheduled post was cancelled and the video was deleted.", "success")
        return RedirectResponse("/dashboard", status_code=303)

    @app.post("/account/delete")
    def delete_account(request: Request, csrf: str = Form(""), confirm: str = Form(""), s=Depends(get_db)):
        check_csrf(request, csrf)
        user = require_user(request, s)
        if confirm != "yes":
            flash(request, "Please tick the confirmation box to delete your data.", "error")
            return RedirectResponse("/settings", status_code=303)
        try:
            token = crypto.decrypt(user.access_token_enc)
            if token:
                tiktok.revoke(token)
        except Exception:
            log.warning("Не вдалося відкликати токен TikTok для користувача %s", user.id)
        for post in user.posts:
            if post.media_path and store.is_inside(post.media_path):
                store.delete(post.media_path)
        remaining = [a.id for a in request.state.accounts if a.id != user.id]
        link = s.get(AccountLink, user.id)
        if link:
            s.delete(link)
            s.flush()  # посилання треба прибрати раніше за користувача
        s.delete(user)
        s.commit()
        request.session.clear()
        if remaining:
            request.session["uid"] = remaining[0]
        flash(request, "Your data was deleted and your TikTok account was disconnected.", "success")
        return RedirectResponse("/dashboard" if remaining else "/", status_code=303)

    # ---------- створення поста ----------
    def _creator_for(s, user: User):
        """Свіжа інформація про автора. Повертає (creator|None, error|None)."""
        try:
            token = worker.access_token_for(s, user, utcnow())
            return tiktok.creator_info(token), None
        except TikTokError as exc:
            return None, exc.friendly

    def _compose_page(request, s, user, creator, creator_error, prefill=None, error=None, status_code=200):
        return render(request, "compose.html", status_code=status_code, user=user, creator=creator, section="queue",
                      creator_data=asdict(creator) if creator else None,
                      creator_error=creator_error, prefill=prefill or {}, error=error,
                      has_publish="video.publish" in (user.scopes or ""),
                      has_upload="video.upload" in (user.scopes or ""),
                      max_upload_mb=settings.max_upload_mb, max_days=settings.max_schedule_days)

    @app.get("/compose", response_class=HTMLResponse)
    def compose_form(request: Request, s=Depends(get_db)):
        user = require_user(request, s)
        creator, err = _creator_for(s, user)
        return _compose_page(request, s, user, creator, err)

    @app.post("/compose")
    def compose_submit(
        request: Request,
        csrf: str = Form(""),
        video: UploadFile = File(...),
        mode: str = Form("direct"),
        caption: str = Form(""),
        privacy_level: str = Form(""),
        allow_comment: str = Form(""),
        allow_duet: str = Form(""),
        allow_stitch: str = Form(""),
        commercial: str = Form(""),
        brand_organic: str = Form(""),
        brand_content: str = Form(""),
        consent: str = Form(""),
        account_id: str = Form(""),
        when: str = Form("now"),
        scheduled_local: str = Form(""),
        tz: str = Form("UTC"),
        s=Depends(get_db),
    ):
        check_csrf(request, csrf)
        user = require_user(request, s)
        prefill = {"caption": caption, "mode": mode, "when": when, "scheduled_local": scheduled_local,
                   "privacy_level": privacy_level, "allow_comment": bool(allow_comment),
                   "allow_duet": bool(allow_duet), "allow_stitch": bool(allow_stitch),
                   "commercial": bool(commercial), "brand_organic": bool(brand_organic),
                   "brand_content": bool(brand_content)}
        creator, creator_err = _creator_for(s, user)

        def fail(message: str, code: int = 400):
            return _compose_page(request, s, user, creator, creator_err, prefill, message, code)

        if not limiter.allow(f"upload:{user.id}", 10, 3600):
            return fail("You have created too many posts in the last hour. Please try again later.", 429)
        if account_id != str(user.id):
            return fail("The active account changed. Check which account is selected and submit again.")
        if mode not in ("direct", "draft"):
            return fail("Unknown publishing mode.")
        now = utcnow()
        active = s.scalar(select(func.count()).select_from(Post).where(
            Post.user_id == user.id, Post.status.in_(ACTIVE_STATUSES)))
        if active >= settings.max_active_posts:
            return fail(f"You can have at most {settings.max_active_posts} scheduled posts at a time.")
        today = s.scalar(select(func.count()).select_from(Post).where(
            Post.user_id == user.id, Post.created_at >= now - timedelta(hours=24)))
        if today >= settings.max_posts_per_day:
            return fail(f"Daily limit reached: at most {settings.max_posts_per_day} posts per 24 hours.")

        caption = caption.replace("\r\n", "\n").strip()
        if len(caption) > MAX_CAPTION:
            return fail(f"The caption is too long ({len(caption)} characters, the limit is {MAX_CAPTION}).")

        # час публікації
        if when == "later":
            try:
                zone = ZoneInfo(tz)
            except Exception:
                zone = timezone.utc
            try:
                local = datetime.strptime(scheduled_local, "%Y-%m-%dT%H:%M").replace(tzinfo=zone)
            except ValueError:
                return fail("Choose a valid date and time for scheduling.")
            scheduled_at = local.astimezone(timezone.utc)
            if scheduled_at < now + timedelta(minutes=1):
                return fail("The scheduled time must be in the future.")
            if scheduled_at > now + timedelta(days=settings.max_schedule_days):
                return fail(f"You can schedule at most {settings.max_schedule_days} days ahead.")
        else:
            scheduled_at = now

        disable_comment = disable_duet = disable_stitch = False
        organic = branded = False
        privacy = ""
        if mode == "direct":
            if "video.publish" not in (user.scopes or ""):
                return fail("Direct posting permission was not granted. Log in again and allow it, or use drafts.")
            if creator is None:
                return fail(f"Could not load your TikTok posting settings: {creator_err}")
            if privacy_level not in creator.privacy_level_options:
                return fail("Select who can view the video (privacy level).")
            if not settings.tiktok_audited and privacy_level != "SELF_ONLY":
                return fail("While the app is pending TikTok's audit, only the 'Only me' privacy level can be used.")
            organic, branded = bool(brand_organic), bool(brand_content)
            if commercial and not (organic or branded):
                return fail("Select at least one commercial content option, or turn the disclosure off.")
            if not commercial:
                organic = branded = False
            if branded and privacy_level == "SELF_ONLY":
                return fail("Branded content visibility cannot be private.")
            if not consent:
                return fail("Please confirm the declaration before posting.")
            privacy = privacy_level
            disable_comment = creator.comment_disabled or not allow_comment
            disable_duet = creator.duet_disabled or not allow_duet
            disable_stitch = creator.stitch_disabled or not allow_stitch
        else:
            if "video.upload" not in (user.scopes or ""):
                return fail("Draft upload permission was not granted. Please log in again and allow it.")

        # файл
        try:
            path, size = store.save_upload(video.filename or "", video.file, settings.max_upload_mb * 1024 * 1024)
        except UploadError as exc:
            return fail(str(exc))
        try:
            duration = store.duration_seconds(path)
            if mode == "direct" and creator and creator.max_video_post_duration_sec \
                    and duration > creator.max_video_post_duration_sec:
                raise UploadError(f"The video is {int(duration)} s long, but your TikTok account allows at most "
                                  f"{creator.max_video_post_duration_sec} s.")
        except UploadError as exc:
            store.delete(path)
            return fail(str(exc))

        post = Post(user_id=user.id, mode=mode, status="scheduled", caption=caption, privacy_level=privacy,
                    disable_comment=disable_comment, disable_duet=disable_duet, disable_stitch=disable_stitch,
                    brand_organic=organic, brand_content=branded, media_path=path,
                    original_filename=os.path.basename(video.filename or "")[:255], size_bytes=size,
                    duration_sec=int(duration + 0.999), scheduled_at=scheduled_at)
        s.add(post)
        s.commit()
        if when == "later":
            flash(request, "Your video is scheduled. It will be sent to TikTok at the chosen time.", "success")
        else:
            flash(request, "Your video was queued and will be sent to TikTok within a minute. "
                           "It may take a few more minutes for TikTok to process it.", "success")
        return RedirectResponse("/dashboard", status_code=303)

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
