"""米游社网页授权，安全验证及验证码由用户本人完成。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Literal

import genshin
from genshin import errors
from genshin.models.auth.geetest import (
    SessionMMT,
    SessionMMTResult,
    SessionMMTv4,
    SessionMMTv4Result,
)
from pydantic import ValidationError

from backend.core.storage import SQLitePlatformStore
from backend.core.protection import Limited


LOGGER = logging.getLogger("checkin.platform.mihoyo.web_login")


class WebLoginError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


@dataclass
class LoginSession:
    id: str
    method: Literal["sms", "password"]
    account: str = field(repr=False)
    name: str
    credential_id: str
    expires: float
    challenge: SessionMMT | SessionMMTv4 | None = field(default=None, repr=False)
    attempts: int = 0


class MiHoYoWebLogin:
    def __init__(self, client_factory=None, clock=time.monotonic):
        self.client_factory = client_factory or (lambda: genshin.Client(region=genshin.Region.CHINESE))
        self.clock = clock
        self.sessions: dict[str | None, LoginSession] = {}
        self.active: set[str | None] = set()
        self.requests: deque[tuple[float, str | None, bytes]] = deque()
        self.rate_key = secrets.token_bytes(32)

    async def start(self, store, method, account, password, name, credential_id):
        owner = store.owner_id
        self._check_idle(owner)
        now = self.clock()
        while self.requests and self.requests[0][0] <= now - 60:
            self.requests.popleft()
        target = hashlib.blake2s(account.lower().encode(), key=self.rate_key).digest()
        recent = [timestamp for timestamp, user, _ in self.requests if user == owner]
        same_target = [timestamp for timestamp, _, key in self.requests if key == target]
        if len(self.requests) >= 50 or len(recent) >= 5 or (method == "sms" and recent and now - recent[-1] < 30):
            raise WebLoginError(429, "操作过于频繁，请稍后重试")
        if len(same_target) >= 5 or (method == "sms" and same_target and now - same_target[-1] < 30):
            raise WebLoginError(429, "该账号的登录请求过于频繁，请稍后重试")
        self.requests.append((now, owner, target))
        self.sessions.pop(owner, None)
        session = LoginSession(secrets.token_urlsafe(24), method, account, name, credential_id, now + 300)
        asyncio.get_running_loop().call_later(300, self.cancel, owner, session.id)
        try:
            return await self._advance(store, session, password=password)
        except BaseException:
            self.cancel(owner, session.id)
            raise

    async def complete(self, store, session_id, password, code, verification):
        owner = store.owner_id
        self._check_idle(owner)
        session = self.sessions.get(owner)
        if session is None or session.id != session_id:
            raise WebLoginError(404, "登录会话已结束，请重新开始")
        if session.expires <= self.clock():
            self.sessions.pop(owner, None)
            raise WebLoginError(410, "登录会话已过期，请重新开始")
        if session.challenge is not None and verification is None:
            raise WebLoginError(422, "请先完成米游社安全验证")
        if session.method == "password" and not password:
            raise WebLoginError(422, "请输入米游社账号密码")
        if session.method == "sms" and session.challenge is None and not code:
            raise WebLoginError(422, "请输入短信验证码")
        session.attempts += 1
        if session.attempts > 5:
            self.sessions.pop(owner, None)
            raise WebLoginError(429, "已达到本次登录的尝试上限，请重新开始")
        return await self._advance(
            store, session, password=password, code=code if session.challenge is None else "", verification=verification,
        )

    def cancel(self, owner, session_id):
        session = self.sessions.get(owner)
        if session and session.id == session_id:
            self.sessions.pop(owner, None)

    def cancel_owner(self, owner_id: str) -> None:
        self.sessions.pop(owner_id, None)

    def _check_idle(self, owner):
        if owner in self.active:
            raise WebLoginError(409, "正在处理登录，请稍候")
        if len(self.active) >= 10:
            raise WebLoginError(503, "登录服务繁忙，请稍后重试")

    async def _advance(self, store: SQLitePlatformStore, session, *, password="", code="", verification=None):
        owner = store.owner_id
        self.sessions[owner] = session
        self.active.add(owner)
        try:
            result = await asyncio.wait_for(self._request(session, password, code, verification), timeout=15)
            if self.sessions.get(owner) is not session:
                raise WebLoginError(409, "登录会话已取消")
            if isinstance(result, (SessionMMT, SessionMMTv4)):
                session.challenge = result
                data = {"gt": result.gt, "challenge": result.challenge, "new_captcha": result.new_captcha} if isinstance(result, SessionMMT) else {
                    "captcha_id": result.captcha_id, "risk_type": result.risk_type, "session_id": result.session_id,
                }
                return {"session_id": session.id, "status": "verification", "challenge": data}
            if result is None:
                session.challenge = None
                return {"session_id": session.id, "status": "code_sent"}
            cookie = self._cookie(result)
            credential_id = session.credential_id
            if credential_id:
                store.replace_cookie(credential_id, "mihoyo", cookie)
            else:
                credential_id = store.save_manual_cookie("mihoyo", session.name or "米游社账号", cookie)
            self.sessions.pop(owner, None)
            return {"status": "confirmed", "credential_id": credential_id}
        except errors.WrongOTP:
            raise WebLoginError(400, "短信验证码有误或已过期，请核对后重试") from None
        except (errors.AccountLoginFail, errors.AccountDoesNotExist):
            raise WebLoginError(400, "米游社拒绝登录，请确认账号和密码") from None
        except (errors.OTPRateLimited, errors.VerificationCodeRateLimited):
            raise WebLoginError(429, "米游社限制了验证码发送，请稍后重试") from None
        except errors.GeetestFailed:
            raise WebLoginError(400, "米游社未接受图形验证结果，请重新完成验证") from None
        except errors.ActionInCooldown:
            raise WebLoginError(429, "米游社暂时限制了此登录操作，请稍后重试") from None
        except errors.AccountHasLocked:
            raise WebLoginError(423, "米游社账号因登录尝试过多暂时锁定，请等待后重试") from None
        except errors.AccountMuted:
            raise WebLoginError(403, "米游社账号暂时无法登录，请稍后重试或使用扫码登录") from None
        except errors.GenshinException as exc:
            retcode = exc.retcode if type(exc.retcode) is int else 0
            LOGGER.warning("米游社网页登录失败，SDK错误类型=%s，错误码=%s", type(exc).__name__, retcode)
            code = f"，错误码 {retcode}" if retcode else ""
            raise WebLoginError(502, f"米游社暂时无法完成登录{code}，请重试或使用扫码登录") from None
        except ValidationError:
            raise WebLoginError(502, "米游社返回了无法识别的登录凭据或验证数据") from None
        except KeyError:
            raise WebLoginError(409, "登录流程已变化，或要更新的绑定已不可用，请重新开始") from None
        except (WebLoginError, Limited):
            raise
        except Exception as exc:
            LOGGER.warning("米游社网页登录发生未分类异常，类型=%s", type(exc).__name__)
            raise WebLoginError(502, "米游社暂时无法完成登录，请重试或使用扫码登录") from None
        finally:
            self.active.remove(owner)

    async def _request(self, session, password, code, verification):
        # 固定版本 SDK 的分步接口适用于网页会话，无需启动 SDK 自带的本地交互服务。
        client = self.client_factory()
        challenge = session.challenge
        fields = dict(verification or {})
        fields.pop("session_id", None)
        if session.method == "password":
            result = SessionMMTResult(session_id=challenge.session_id, **fields) if challenge else None
            return await client._cn_web_login(session.account, password, mmt_result=result)
        if code:
            return await client._login_with_mobile_otp(session.account, code)
        if challenge and "captcha_id" not in fields:
            fields["captcha_id"] = challenge.captcha_id
        result = SessionMMTv4Result(session_id=challenge.session_id, **fields) if challenge else None
        return await client._send_mobile_otp(session.account, mmt_result=result)

    @staticmethod
    def _cookie(result):
        fields = result.to_dict()
        if not all(fields.get(key) for key in ("account_id_v2", "ltoken_v2", "cookie_token_v2")):
            raise WebLoginError(502, "米游社登录完成，但没有返回完整签到凭据")
        # 短信返回模型只有 account_id_v2，两种字段都指向同一个通行证账号。
        fields.setdefault("ltuid_v2", fields["account_id_v2"])
        pairs = []
        for key, value in fields.items():
            if value:
                if any(not 33 <= ord(char) <= 126 or char in ";," for char in value):
                    raise WebLoginError(502, "米游社返回的签到凭据格式不正确")
                pairs.append(f"{key}={value}")
        return "; ".join(pairs)
