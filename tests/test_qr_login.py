from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests
from cryptography.fernet import Fernet

from backend.core.storage import SQLitePlatformStore
from backend.modules.mihoyo.qr_login import MiHoYoQRLoginService, QRLoginError


class FakeResponse:
    def __init__(self, payload: dict):
        self.payload = payload
        self.cookies = requests.cookies.RequestsCookieJar()

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self.payload


class FakeSession:
    def __init__(self):
        self.cookies = requests.cookies.RequestsCookieJar()
        self.calls = 0
        self.closed = False

    def post(self, url, **kwargs):
        self.calls += 1
        if self.calls == 1:
            return FakeResponse({"retcode": 0, "data": {"url": "https://user.mihoyo.com/qr", "ticket": "ticket"}})
        self.cookies.set("ltoken_v2", "secret-token", domain="passport-api.miyoushe.com")
        return FakeResponse({"retcode": 0, "data": {"status": "Confirmed"}})

    def close(self):
        self.closed = True


class QRLoginTests(unittest.TestCase):
    @patch.object(MiHoYoQRLoginService, "_qr_png_base64", return_value="cG5n")
    def test_confirmed_qr_login_saves_cookie_encrypted(self, _qr_png) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key())
            session = FakeSession()
            service = MiHoYoQRLoginService(store, session_factory=lambda: session)

            started = service.start()
            self.assertEqual(started.status, "Created")
            scanned = service.poll(started.session_id)
            self.assertEqual(scanned.status, "Confirmed")
            self.assertTrue(scanned.credential_id)
            credential = store.get_credential(scanned.credential_id)
            self.assertEqual(credential["cookie"], "ltoken_v2=secret-token")
            self.assertTrue(session.closed)

    @patch.object(MiHoYoQRLoginService, "_qr_png_base64", return_value="cG5n")
    def test_expired_session_returns_expired_status(self, _qr_png) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key())
            session = FakeSession()
            service = MiHoYoQRLoginService(store, session_factory=lambda: session, ttl_seconds=30)
            started = service.start()
            service._sessions[started.session_id].expires_at = 0
            status = service.poll(started.session_id)
            self.assertEqual(status.status, "Expired")
            self.assertTrue(session.closed)

    @patch.object(MiHoYoQRLoginService, "_qr_png_base64", return_value="cG5n")
    def test_qr_confirmation_replaces_login_without_duplicate(self, _qr_png) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key())
            credential_id = store.save_manual_cookie("mihoyo", "主账号", "ltoken_v2=old-fixture")
            service = MiHoYoQRLoginService(store, session_factory=FakeSession)
            started = service.start(replace_id=credential_id)
            result = service.poll(started.session_id)
            self.assertEqual(result.credential_id, credential_id)
            self.assertEqual(store.get_credential(credential_id)["cookie"], "ltoken_v2=secret-token")
            self.assertEqual(len(store.list_credentials()), 1)

    @patch.object(MiHoYoQRLoginService, "_qr_png_base64", return_value="cG5n")
    def test_qr_error_does_not_echo_upstream_message(self, _qr_png) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key())
            session = FakeSession()
            service = MiHoYoQRLoginService(store, session_factory=lambda: session)
            started = service.start()
            with patch.object(session, "post", return_value=FakeResponse({"retcode": -1, "message": "fixture-secret"})):
                with self.assertRaisesRegex(QRLoginError, "无法确认二维码状态") as error:
                    service.poll(started.session_id)
            self.assertNotIn("fixture-secret", str(error.exception))
            self.assertTrue(session.closed)


if __name__ == "__main__":
    unittest.main()
