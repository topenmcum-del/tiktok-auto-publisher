"""Фоновий воркер: публікує заплановані відео, опитує статуси, чистить файли."""
import logging
import os
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update

from .db import FINAL_STATUSES, Account, Post, Upload
from .tiktok import FRIENDLY, TikTokError

log = logging.getLogger("worker")

MAX_ATTEMPTS = 3
PROCESSING_TIMEOUT = timedelta(minutes=60)
POLL_EVERY = timedelta(seconds=15)
LOOP_SECONDS = 20


class Worker:
    def __init__(self, settings, db, crypto, signer, tiktok, store):
        self.settings, self.db, self.crypto = settings, db, crypto
        self.signer, self.tiktok, self.store = signer, tiktok, store
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------- життєвий цикл ----------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="publisher-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        log.info("Воркер запущено")
        while not self._stop.wait(LOOP_SECONDS):
            try:
                self.run_once()
            except Exception:
                log.exception("Помилка циклу воркера")

    def run_once(self, now: datetime | None = None) -> None:
        now = now or datetime.now(timezone.utc)
        self.publish_due(now)
        self.poll_processing(now)
        self.cleanup(now)

    # ---------- токени ----------
    def access_token_for(self, s, account: Account, now: datetime) -> str:
        access = self.crypto.decrypt(account.access_token_enc)
        if access and account.access_expires_at and account.access_expires_at - timedelta(minutes=5) > now:
            return access
        refresh = self.crypto.decrypt(account.refresh_token_enc)
        if not refresh or (account.refresh_expires_at and account.refresh_expires_at <= now):
            raise TikTokError("access_token_invalid")
        ts = self.tiktok.refresh(refresh)
        account.access_token_enc = self.crypto.encrypt(ts.access_token)
        if ts.refresh_token:
            account.refresh_token_enc = self.crypto.encrypt(ts.refresh_token)
        account.access_expires_at = now + timedelta(seconds=ts.expires_in)
        account.refresh_expires_at = now + timedelta(seconds=ts.refresh_expires_in)
        if ts.scope:
            account.scopes = ts.scope
        s.commit()
        return ts.access_token

    def media_url(self, post_id: str) -> str:
        return f"{self.settings.public_base_url}/media/{self.signer.sign(post_id)}.mp4"

    # ---------- публікація ----------
    def publish_due(self, now: datetime) -> None:
        with self.db.session() as s:
            ids = list(s.scalars(
                select(Post.id).where(Post.status == "scheduled", Post.scheduled_at <= now)
                .order_by(Post.scheduled_at).limit(10)
            ))
        for pid in ids:
            try:
                self._publish_one(pid, now)
            except Exception:
                log.exception("Непередбачена помилка публікації %s", pid)

    def _publish_one(self, post_id: str, now: datetime) -> None:
        with self.db.session() as s:
            claimed = s.execute(
                update(Post).where(Post.id == post_id, Post.status == "scheduled")
                .values(status="publishing", updated_at=now, attempts=Post.attempts + 1)
            ).rowcount
            s.commit()
            if claimed != 1:
                return
            post = s.get(Post, post_id)
            try:
                if post.user.suspended:
                    raise TikTokError("account_suspended", "This workspace is suspended. Contact support.")
                if post.media_deleted or not os.path.exists(post.media_path):
                    raise TikTokError("media_missing", "The video file is no longer available. Please upload it again.")
                token = self.access_token_for(s, post.account, now)
                url = self.media_url(post.id)
                if post.mode == "direct":
                    info = self.tiktok.creator_info(token)
                    self._validate_against_creator(post, info)
                    post.publish_id = self.tiktok.init_direct_post(
                        token, title=post.caption, privacy_level=post.privacy_level,
                        disable_comment=post.disable_comment, disable_duet=post.disable_duet,
                        disable_stitch=post.disable_stitch, brand_content_toggle=post.brand_content,
                        brand_organic_toggle=post.brand_organic, video_url=url,
                    )
                else:
                    post.publish_id = self.tiktok.init_draft(token, url)
                post.status, post.updated_at, post.last_polled_at, post.fail_reason = "processing", now, None, ""
            except TikTokError as exc:
                self._handle_error(post, exc, now)
            except Exception:
                log.exception("Помилка публікації %s", post.id)
                self._handle_error(post, TikTokError("internal_error", "Unexpected error while publishing."), now)
            s.commit()

    @staticmethod
    def _validate_against_creator(post: Post, info) -> None:
        if post.privacy_level not in info.privacy_level_options:
            raise TikTokError("privacy_level_option_mismatch")
        limit = info.max_video_post_duration_sec
        if limit and post.duration_sec > limit:
            raise TikTokError("duration_check_failed",
                              f"The video is longer than the {limit} seconds allowed for this TikTok account.")
        # Налаштування, вимкнені автором у TikTok, змінити не можна
        post.disable_comment = post.disable_comment or info.comment_disabled
        post.disable_duet = post.disable_duet or info.duet_disabled
        post.disable_stitch = post.disable_stitch or info.stitch_disabled

    def _handle_error(self, post: Post, exc: TikTokError, now: datetime) -> None:
        if exc.retryable and post.attempts < MAX_ATTEMPTS:
            post.status = "scheduled"
            post.scheduled_at = now + timedelta(minutes=2 * post.attempts)
            post.updated_at = now
            log.warning("Повтор публікації %s через помилку %s", post.id, exc.code)
            return
        self._fail(post, exc.friendly, now)
        log.warning("Публікацію %s провалено: %s (%s)", post.id, exc.code, exc.log_id)

    def _fail(self, post: Post, reason: str, now: datetime) -> None:
        post.status, post.fail_reason, post.finished_at, post.updated_at = "failed", reason[:500], now, now

    # ---------- статуси ----------
    def poll_processing(self, now: datetime) -> None:
        with self.db.session() as s:
            ids = list(s.scalars(
                select(Post.id).where(
                    Post.status == "processing",
                    or_(Post.last_polled_at.is_(None), Post.last_polled_at <= now - POLL_EVERY),
                ).limit(50)
            ))
        for pid in ids:
            try:
                self._poll_one(pid, now)
            except Exception:
                log.exception("Помилка опитування статусу %s", pid)

    def _poll_one(self, post_id: str, now: datetime) -> None:
        with self.db.session() as s:
            post = s.get(Post, post_id)
            if post is None or post.status != "processing":
                return
            post.last_polled_at = now
            try:
                token = self.access_token_for(s, post.account, now)
                st = self.tiktok.fetch_status(token, post.publish_id)
            except TikTokError as exc:
                if exc.needs_relogin:
                    self._fail(post, exc.friendly, now)
                elif now - post.updated_at > PROCESSING_TIMEOUT:
                    self._fail(post, "TikTok did not finish processing the video in time.", now)
                s.commit()
                return
            if st.status == "PUBLISH_COMPLETE":
                post.status, post.finished_at, post.updated_at = "published", now, now
            elif st.status == "SEND_TO_USER_INBOX":
                post.status, post.finished_at, post.updated_at = "drafted", now, now
            elif st.status == "FAILED":
                self._fail(post, FRIENDLY.get(st.fail_reason) or f"TikTok could not publish the video ({st.fail_reason or 'unknown reason'}).", now)
            elif now - post.updated_at > PROCESSING_TIMEOUT:
                self._fail(post, "TikTok did not finish processing the video in time.", now)
            s.commit()

    # ---------- чистка ----------
    def cleanup(self, now: datetime) -> None:
        failed_cutoff = now - timedelta(hours=self.settings.failed_retention_hours)
        record_cutoff = now - timedelta(days=self.settings.record_retention_days)
        upload_cutoff = now - timedelta(hours=6)
        with self.db.session() as s:
            # 0) завантаження, які так і не стали постом
            for up in s.scalars(select(Upload).where(Upload.created_at < upload_cutoff)):
                if self.store.is_inside(up.path):
                    self.store.delete(up.path)
                s.delete(up)
            s.commit()
            # 1) файли завершених постів
            for post in s.scalars(select(Post).where(Post.status.in_(FINAL_STATUSES), Post.media_deleted.is_(False))):
                if post.status == "failed" and (post.finished_at or now) > failed_cutoff:
                    continue
                if post.media_path and self.store.is_inside(post.media_path):
                    self.store.delete(post.media_path)
                post.media_deleted = True
            s.commit()
            # 2) файли-сироти (без запису в базі), старші за добу
            referenced = {p for p in s.scalars(select(Post.media_path).where(Post.media_deleted.is_(False)))}
            referenced |= {p for p in s.scalars(select(Upload.path))}
            for f in self.store.list_files():
                age = now.timestamp() - f.stat().st_mtime
                if str(f) not in referenced and age > 24 * 3600:
                    self.store.delete(str(f))
            # 3) старі записи без відео
            for post in s.scalars(select(Post).where(Post.status.in_(FINAL_STATUSES), Post.finished_at < record_cutoff)):
                s.delete(post)
            s.commit()
