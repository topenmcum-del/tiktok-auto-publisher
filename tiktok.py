"""Клієнт TikTok: Login Kit (OAuth) і Content Posting API."""
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com"

# Коди помилок TikTok -> зрозумілі користувачу повідомлення
FRIENDLY = {
    "unaudited_client_can_only_post_to_private_accounts": (
        "This app has not passed TikTok's audit yet, so posts can only be published with the "
        "'Only me' privacy setting on a private TikTok account."
    ),
    "url_ownership_unverified": "The video link's domain is not verified in the TikTok developer portal.",
    "spam_risk_too_many_posts": "TikTok's daily posting limit for this account has been reached.",
    "spam_risk_user_banned_from_posting": "TikTok has temporarily blocked this account from posting.",
    "reached_active_user_cap": "The app's daily active-creator limit has been reached. Try again tomorrow.",
    "privacy_level_option_mismatch": "The selected privacy setting is not available for this TikTok account.",
    "access_token_invalid": "Your TikTok authorization expired. Please log in again.",
    "invalid_grant": "Your TikTok authorization expired. Please log in again.",
    "scope_not_authorized": "The required TikTok permission was not granted. Please log in again and allow it.",
    "scope_permission_missed": "The required TikTok permission was not granted. Please log in again and allow it.",
    "file_format_check_failed": "TikTok rejected the video format. Use MP4 (H.264) or MOV.",
    "duration_check_failed": "TikTok rejected the video duration.",
    "frame_rate_check_failed": "TikTok rejected the video frame rate.",
    "picture_size_check_failed": "TikTok rejected the video resolution.",
    "rate_limit_exceeded": "TikTok is rate-limiting requests. Will retry shortly.",
    "internal_error": "TikTok had an internal error. Will retry shortly.",
}
RETRYABLE = {"rate_limit_exceeded", "internal_error", "service_unavailable", "timeout"}


class TikTokError(Exception):
    def __init__(self, code: str, message: str = "", http_status: int | None = None, log_id: str = ""):
        self.code = code or "unknown_error"
        self.raw_message = message
        self.http_status = http_status
        self.log_id = log_id
        super().__init__(self.friendly)

    @property
    def friendly(self) -> str:
        return FRIENDLY.get(self.code) or self.raw_message or f"TikTok error: {self.code}"

    @property
    def retryable(self) -> bool:
        return self.code in RETRYABLE or (self.http_status or 0) >= 500

    @property
    def needs_relogin(self) -> bool:
        return self.code in {"access_token_invalid", "invalid_grant", "scope_not_authorized", "scope_permission_missed"}


@dataclass
class TokenSet:
    access_token: str
    refresh_token: str
    open_id: str
    expires_in: int
    refresh_expires_in: int
    scope: str = ""


@dataclass
class CreatorInfo:
    nickname: str = ""
    username: str = ""
    avatar_url: str = ""
    privacy_level_options: list[str] = field(default_factory=list)
    comment_disabled: bool = False
    duet_disabled: bool = False
    stitch_disabled: bool = False
    max_video_post_duration_sec: int = 0


@dataclass
class PublishStatus:
    status: str  # PROCESSING_UPLOAD | PROCESSING_DOWNLOAD | SEND_TO_USER_INBOX | PUBLISH_COMPLETE | FAILED
    fail_reason: str = ""


class TikTokClient:
    def __init__(self, client_key: str, client_secret: str, redirect_uri: str, scopes: str,
                 http: httpx.Client | None = None):
        self.client_key = client_key
        self.client_secret = client_secret
        self.redirect_uri = redirect_uri
        self.scopes = scopes
        self.http = http or httpx.Client(timeout=httpx.Timeout(30.0))

    # ---------- OAuth ----------
    def authorize_url(self, state: str, force_screen: bool = False) -> str:
        params = {
            "client_key": self.client_key,
            "scope": self.scopes,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "state": state,
        }
        if force_screen:
            params["disable_auto_auth"] = 1
        return f"{AUTH_URL}?{urlencode(params)}"

    def _token_request(self, data: dict) -> TokenSet:
        resp = self._send("POST", f"{API}/v2/oauth/token/", data=data,
                          headers={"Content-Type": "application/x-www-form-urlencoded"})
        body = self._json(resp)
        if resp.status_code >= 400 or body.get("error"):
            err = body.get("error")
            if isinstance(err, dict):
                code, msg = err.get("code", "oauth_error"), err.get("message", "")
            else:
                code, msg = err or f"http_{resp.status_code}", body.get("error_description", "")
            raise TikTokError(code, msg, resp.status_code, body.get("log_id", ""))
        return TokenSet(
            access_token=body["access_token"],
            refresh_token=body.get("refresh_token", ""),
            open_id=body.get("open_id", ""),
            expires_in=int(body.get("expires_in", 86400)),
            refresh_expires_in=int(body.get("refresh_expires_in", 31536000)),
            scope=body.get("scope", ""),
        )

    def exchange_code(self, code: str) -> TokenSet:
        return self._token_request({
            "client_key": self.client_key, "client_secret": self.client_secret,
            "code": code, "grant_type": "authorization_code", "redirect_uri": self.redirect_uri,
        })

    def refresh(self, refresh_token: str) -> TokenSet:
        return self._token_request({
            "client_key": self.client_key, "client_secret": self.client_secret,
            "grant_type": "refresh_token", "refresh_token": refresh_token,
        })

    def revoke(self, token: str) -> None:
        self._send("POST", f"{API}/v2/oauth/revoke/",
                   data={"client_key": self.client_key, "client_secret": self.client_secret, "token": token},
                   headers={"Content-Type": "application/x-www-form-urlencoded"})

    # ---------- Дані користувача й автора ----------
    def user_info(self, access_token: str) -> dict:
        data = self._api("GET", "/v2/user/info/", access_token,
                         params={"fields": "open_id,avatar_url,display_name"})
        return data.get("user", {})

    def creator_info(self, access_token: str) -> CreatorInfo:
        d = self._api("POST", "/v2/post/publish/creator_info/query/", access_token, json={})
        return CreatorInfo(
            nickname=d.get("creator_nickname", ""),
            username=d.get("creator_username", ""),
            avatar_url=d.get("creator_avatar_url", ""),
            privacy_level_options=list(d.get("privacy_level_options", [])),
            comment_disabled=bool(d.get("comment_disabled", False)),
            duet_disabled=bool(d.get("duet_disabled", False)),
            stitch_disabled=bool(d.get("stitch_disabled", False)),
            max_video_post_duration_sec=int(d.get("max_video_post_duration_sec", 0)),
        )

    # ---------- Публікація ----------
    def init_direct_post(self, access_token: str, *, title: str, privacy_level: str,
                         disable_comment: bool, disable_duet: bool, disable_stitch: bool,
                         brand_content_toggle: bool, brand_organic_toggle: bool, video_url: str) -> str:
        body = {
            "post_info": {
                "title": title,
                "privacy_level": privacy_level,
                "disable_comment": disable_comment,
                "disable_duet": disable_duet,
                "disable_stitch": disable_stitch,
                "brand_content_toggle": brand_content_toggle,
                "brand_organic_toggle": brand_organic_toggle,
            },
            "source_info": {"source": "PULL_FROM_URL", "video_url": video_url},
        }
        d = self._api("POST", "/v2/post/publish/video/init/", access_token, json=body)
        return d["publish_id"]

    def init_draft(self, access_token: str, video_url: str) -> str:
        body = {"source_info": {"source": "PULL_FROM_URL", "video_url": video_url}}
        d = self._api("POST", "/v2/post/publish/inbox/video/init/", access_token, json=body)
        return d["publish_id"]

    def fetch_status(self, access_token: str, publish_id: str) -> PublishStatus:
        d = self._api("POST", "/v2/post/publish/status/fetch/", access_token, json={"publish_id": publish_id})
        return PublishStatus(status=d.get("status", ""), fail_reason=d.get("fail_reason", ""))

    # ---------- Внутрішнє ----------
    def _send(self, method: str, url: str, **kwargs) -> httpx.Response:
        try:
            return self.http.request(method, url, **kwargs)
        except httpx.TimeoutException as exc:
            raise TikTokError("timeout", "TikTok did not respond in time.") from exc
        except httpx.HTTPError as exc:
            raise TikTokError("service_unavailable", "Could not reach TikTok.") from exc

    @staticmethod
    def _json(resp: httpx.Response) -> dict:
        try:
            body = resp.json()
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}

    def _api(self, method: str, path: str, access_token: str, **kwargs) -> dict:
        headers = {"Authorization": f"Bearer {access_token}"}
        if method == "POST":
            headers["Content-Type"] = "application/json; charset=UTF-8"
        resp = self._send(method, f"{API}{path}", headers=headers, **kwargs)
        body = self._json(resp)
        err = body.get("error") or {}
        code = err.get("code", "")
        if resp.status_code >= 400 or (code and code != "ok"):
            raise TikTokError(code or f"http_{resp.status_code}", err.get("message", ""),
                              resp.status_code, err.get("log_id", ""))
        return body.get("data") or {}
