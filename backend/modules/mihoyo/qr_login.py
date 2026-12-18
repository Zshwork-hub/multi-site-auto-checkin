"""米游社网页二维码登录。

登录会话只保存在当前进程内。确认登录后，Cookie 立即交给加密凭据存储。
日志和返回值不会包含 Cookie、ticket 或设备 ID。
"""

from __future__ import annotations

import base64
import io
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Callable
from urllib.parse import urlparse

import requests

from backend.core.storage import SQLitePlatformStore


CREATE_URL = "https://passport-api.miyoushe.com/account/ma-cn-passport/web/createQRLogin"
STATUS_URL = "https://passport-api.miyoushe.com/account/ma-cn-passport/web/queryQRLoginStatus"
APP_ID = "bll8iq97cem8"
DEFAULT_TTL_SECONDS = 180


class QRLoginError(RuntimeError):
    pass


@dataclass
class QRLoginSession:
    session_id: str
    ticket: str
    login_url: str
    device_id: str
    created_at: float
    expires_at: float
    http: requests.Session
    status: str = "Created"
    account_name: str = ""
    replace_id: str = ""
    owner_id: str | None = None


@dataclass(frozen=True)
class QRLoginStatus:
    session_id: str
    status: str
    message: str
    credential_id: str = ""
    qr_png_base64: str = ""


class MiHoYoQRLoginService:
    def __init__(
        self,
        store: SQLitePlatformStore,
        session_factory: Callable[[], requests.Session] = requests.Session,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ):
        if ttl_seconds < 30:
            raise ValueError("二维码有效期不能少于 30 秒")
        self.store = store
        self.session_factory = session_factory
        self.ttl_seconds = ttl_seconds
        self._sessions: dict[str, QRLoginSession] = {}

    @staticmethod
    def _headers(device_id: str) -> dict[str, str]:
        return {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "Origin": "https://www.miyoushe.com",
            "Referer": "https://www.miyoushe.com/",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "x-rpc-app_id": APP_ID,
            "x-rpc-device_id": device_id,
        }

    @staticmethod
    def _json(response: requests.Response) -> dict:
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise QRLoginError("二维码接口返回格式错误")
        return payload

    @staticmethod
    def _qr_png_base64(login_url: str) -> str:
        import qrcode

        image = qrcode.make(login_url)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("ascii")

    def start(self, account_name: str = "", replace_id: str = "", *, owner_id: str | None = None) -> QRLoginStatus:
        self._cleanup_expired()
        if len(self._sessions) >= 20:
            raise QRLoginError("二维码登录会话过多，请稍后重试")
        device_id = str(uuid.uuid4())
        http = self.session_factory()
        try:
            response = http.post(
                CREATE_URL,
                headers=self._headers(device_id),
                json={},
                timeout=15,
            )
            payload = self._json(response)
            if payload.get("retcode") != 0 or not isinstance(payload.get("data"), dict):
                raise QRLoginError("米游社暂时无法创建二维码，请稍后重试")
            data = payload["data"]
            login_url = data.get("url")
            ticket = data.get("ticket")
            parsed_url = urlparse(login_url) if isinstance(login_url, str) else None
            if (
                not isinstance(login_url, str)
                or not login_url.strip()
                or not isinstance(ticket, str)
                or not ticket.strip()
                or parsed_url.scheme != "https"
                or parsed_url.hostname != "user.mihoyo.com"
            ):
                raise QRLoginError("二维码接口缺少 URL 或 ticket")

            now = time.time()
            session_id = secrets.token_urlsafe(24)
            qr_png = self._qr_png_base64(login_url)
            self._sessions[session_id] = QRLoginSession(
                session_id=session_id,
                ticket=ticket,
                login_url=login_url,
                device_id=device_id,
                created_at=now,
                expires_at=now + self.ttl_seconds,
                http=http,
                account_name=account_name,
                replace_id=replace_id,
                owner_id=owner_id,
            )
            return QRLoginStatus(
                session_id=session_id,
                status="Created",
                message="二维码已生成，请使用米游社 App 扫码并确认",
                qr_png_base64=qr_png,
            )
        except requests.RequestException as exc:
            http.close()
            raise QRLoginError(f"创建二维码失败：{exc.__class__.__name__}") from exc
        except Exception:
            http.close()
            raise

    def poll(self, session_id: str, account_name: str = "二维码账号", *, owner_id: str | None = None) -> QRLoginStatus:
        session = self._sessions.get(session_id)
        if session is None or session.owner_id != owner_id:
            raise QRLoginError("二维码会话不存在或已结束")
        self._cleanup_expired(exclude={session_id})
        if time.time() >= session.expires_at:
            self._close(session_id)
            return QRLoginStatus(session_id, "Expired", "二维码已过期，请重新生成")

        try:
            response = session.http.post(
                STATUS_URL,
                headers=self._headers(session.device_id),
                json={"ticket": session.ticket},
                timeout=15,
            )
            payload = self._json(response)
        except requests.RequestException as exc:
            raise QRLoginError(f"查询二维码状态失败：{exc.__class__.__name__}") from exc
        except QRLoginError:
            self._close(session_id)
            raise

        retcode = payload.get("retcode")
        if retcode == -3501:
            self._close(session_id)
            return QRLoginStatus(session_id, "Expired", "二维码已过期，请重新生成")
        if retcode == -3505:
            self._close(session_id)
            return QRLoginStatus(session_id, "Cancelled", "用户取消了二维码登录")
        if retcode != 0:
            self._close(session_id)
            raise QRLoginError("米游社无法确认二维码状态，请重新生成")

        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        status = str(data.get("status") or "Created")
        session.status = status
        if status != "Confirmed":
            if status not in {"Created", "Scanned"}:
                self._close(session_id)
                raise QRLoginError("米游社返回未知二维码状态，请重新生成")
            message = "已扫码，请在米游社 App 确认登录" if status == "Scanned" else "等待扫码"
            return QRLoginStatus(session_id, status, message)

        cookie = self._cookie_header(session.http, response)
        if not cookie:
            self._close(session_id)
            raise QRLoginError("登录已确认，但未获取到登录 Cookie")
        try:
            credential_id = session.replace_id
            store = self.store.for_user(owner_id) if owner_id is not None else self.store
            if credential_id:
                store.replace_cookie(credential_id, "mihoyo", cookie)
            else:
                credential_id = store.save_manual_cookie(
                    "mihoyo", session.account_name or account_name, cookie
                )
        finally:
            self._close(session_id)
        return QRLoginStatus(session_id, "Confirmed", "二维码登录成功，凭据已加密保存", credential_id)

    def _cookie_header(
        self,
        http: requests.Session,
        response: requests.Response | None = None,
    ) -> str:
        if response is not None:
            http.cookies.update(response.cookies)
        cookies = requests.utils.dict_from_cookiejar(http.cookies)
        return "; ".join(f"{key}={value}" for key, value in cookies.items())

    def cancel(self, session_id: str, *, owner_id: str | None = None) -> None:
        session = self._sessions.get(session_id)
        if session is not None and session.owner_id == owner_id:
            self._close(session_id)

    def cancel_owner(self, owner_id: str) -> None:
        for session_id, session in list(self._sessions.items()):
            if session.owner_id == owner_id:
                self._close(session_id)

    def _cleanup_expired(self, exclude: set[str] | None = None) -> None:
        now = time.time()
        excluded = exclude or set()
        for session_id, session in list(self._sessions.items()):
            if session_id not in excluded and now >= session.expires_at:
                self._close(session_id)

    def _close_http_only(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session:
            session.http.close()

    def _close(self, session_id: str) -> None:
        self._close_http_only(session_id)
        self._sessions.pop(session_id, None)
