from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet
from genshin.errors import WrongOTP
from genshin.models.auth.cookie import CNWebLoginResult, MobileLoginResult
from genshin.models.auth.geetest import SessionMMT, SessionMMTv4

from backend.core.storage import SQLitePlatformStore
from backend.modules.mihoyo.web_login import MiHoYoWebLogin, WebLoginError


class MiHoYoWebLoginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "platform.db"
        self.store = SQLitePlatformStore(self.database, Fernet.generate_key())
        self.client = AsyncMock()
        self.login = MiHoYoWebLogin(lambda: self.client)
        self.cookies = {
            "account_id_v2": "10001", "account_mid_v2": "test-mid", "ltmid_v2": "test-mid",
            "ltoken_v2": "test-login-token", "cookie_token_v2": "test-cookie-token",
        }

    async def test_sms_requires_manual_verification_then_accepts_correct_code(self):
        challenge = SessionMMTv4(gt="v4", risk_type="slide", session_id="upstream", new_captcha=1, success=1)
        self.client._send_mobile_otp.side_effect = [challenge, None]
        self.client._login_with_mobile_otp.side_effect = [
            WrongOTP(), MobileLoginResult(**self.cookies),
        ]
        started = await self.login.start(self.store, "sms", "13800000000", "", "测试账号", "")
        self.assertEqual(started["status"], "verification")
        session_id = started["session_id"]
        with self.assertRaises(WebLoginError):
            await self.login.complete(self.store, session_id, "", "123456", None)
        self.client._login_with_mobile_otp.assert_not_called()
        verified = await self.login.complete(self.store, session_id, "", "", {
            "captcha_id": "v4", "lot_number": "lot", "pass_token": "pass",
            "gen_time": "1", "captcha_output": "result",
        })
        self.assertEqual(verified["status"], "code_sent")
        with self.assertRaisesRegex(WebLoginError, "短信验证码有误"):
            await self.login.complete(self.store, session_id, "", "000000", None)
        bound = await self.login.complete(self.store, session_id, "", "123456", None)
        self.assertEqual(bound["status"], "confirmed")
        self.assertNotIn("test-login-token", str(bound))
        self.assertIn("ltuid_v2=10001", self.store.get_credential(bound["credential_id"])["cookie"])
        self.assertNotIn(b"test-login-token", self.database.read_bytes())
        self.assertNotIn(b"13800000000", self.database.read_bytes())

    async def test_password_updates_binding_only_after_success(self):
        credential_id = self.store.save_manual_cookie("mihoyo", "已有账号", "ltoken_v2=old")
        challenge = SessionMMT(gt="v3", challenge="challenge", session_id="upstream", new_captcha=1, success=1)
        self.client._cn_web_login.side_effect = [challenge, CNWebLoginResult(ltuid_v2="10001", **self.cookies)]
        started = await self.login.start(self.store, "password", "test-account", "test-password", "", credential_id)
        self.assertEqual(started["status"], "verification")
        self.assertEqual(self.store.get_credential(credential_id)["cookie"], "ltoken_v2=old")
        bound = await self.login.complete(self.store, started["session_id"], "test-password", "", {
            "geetest_challenge": "challenge", "geetest_validate": "proof", "geetest_seccode": "proof|jordan",
        })
        self.assertEqual(bound["credential_id"], credential_id)
        self.assertIn("ltoken_v2=test-login-token", self.store.get_credential(credential_id)["cookie"])
        self.assertNotIn(b"test-password", self.database.read_bytes())

    async def test_session_is_scoped_and_cannot_send_repeated_sms(self):
        self.client._send_mobile_otp.return_value = None
        started = await self.login.start(self.store, "sms", "13800000000", "", "", "")
        another_owner = self.store.for_user("another-user")
        with self.assertRaisesRegex(WebLoginError, "会话已结束"):
            await self.login.complete(another_owner, started["session_id"], "", "123456", None)
        with self.assertRaisesRegex(WebLoginError, "过于频繁"):
            await self.login.start(another_owner, "sms", "13800000000", "", "", "")
        self.client._send_mobile_otp.assert_awaited_once()
