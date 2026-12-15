from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from cryptography.fernet import Fernet

from backend.core.executor import TaskExecutor
from backend.core.scheduler import TaskScheduler
from backend.core.storage import SQLitePlatformStore
from backend.modules.aivalux import CHECKIN_TASK, RED_PACKET_TASK
from backend.modules.registry import build_registry
from backend.notification import notify_run

from signers.aivalux import (
    CHECKIN_URL,
    LOGIN_URL,
    RED_PACKET_URL,
    STATUS_URL,
    AivaluxError,
    AuthTokens,
    _login,
    _refresh_access_token,
    _request,
    _safe_request_error,
    check_in,
)


def response(status: int, payload: dict) -> Mock:
    result = Mock()
    result.status_code = status
    result.json.return_value = payload
    return result


class AivaluxTests(unittest.TestCase):
    def test_sign_timeout_retries_read_and_checks_status_without_reposting(self):
        session = Mock()
        session.request.side_effect = [
            requests.Timeout(),
            response(503, {}),
            response(200, {"ok": True, "data": {"today": {"checked_in": True}}}),
        ]
        message, changed = check_in(session, AuthTokens("fixture", ""), {})
        self.assertIn("今日已签到", message)
        self.assertFalse(changed)
        self.assertEqual([call.args[0] for call in session.request.call_args_list], ["POST", "GET", "GET"])

    @patch("backend.notification.push_message", return_value=(True, "sent"))
    @patch("signers.aivalux.requests.Session")
    def test_platform_runs_daily_and_red_packet_independently(self, session_factory, push) -> None:
        session = session_factory.return_value.__enter__.return_value
        session.post.return_value = response(200, {"code": 0, "data": {"access_token": "fixture-token"}})
        session.request.side_effect = [
            response(200, {"ok": True, "data": {
                "today": {"checked_in": False}, "red_packet": {"can_claim": True},
            }}),
            response(200, {"ok": True, "data": {"reward_choice": {"kind": "points", "quantity": 3}}}),
            response(200, {"ok": True, "data": {
                "today": {"checked_in": False}, "red_packet": {"can_claim": True},
            }}),
            response(200, {"ok": True, "data": {"reward_choice": {"kind": "points", "quantity": 2}}}),
        ]
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "platform.db"
            store = SQLitePlatformStore(database, Fernet.generate_key())
            credential_id = store.save_password("aivalux", "测试账号", "test@example.com", "fixture-password")
            scheduler = TaskScheduler(TaskExecutor(store, build_registry()), notify=notify_run)
            scheduler.add_daily_task(CHECKIN_TASK, 7, 15)
            scheduler.add_daily_task(RED_PACKET_TASK, 9, 30)
            daily = scheduler.scheduler.get_job(CHECKIN_TASK)
            red_packet = scheduler.scheduler.get_job(RED_PACKET_TASK)
            self.assertEqual(str(red_packet.trigger.timezone), "Asia/Shanghai")
            self.assertIn("hour='9', minute='30'", str(red_packet.trigger))
            self.assertEqual(daily.func(*daily.args).status, "success")
            self.assertEqual(red_packet.func(*red_packet.args).status, "success")
            self.assertEqual(len(store.list_runs()), 2)
            self.assertNotIn(b"fixture-password", database.read_bytes())
            store.replace_password(credential_id, "aivalux", "test@example.com", "fixture-updated")
            self.assertEqual(len(store.list_credentials()), 1)
            self.assertEqual(len(store.list_runs()), 2)
        self.assertEqual([call.args[:2] for call in session.request.call_args_list], [
            ("GET", STATUS_URL), ("POST", CHECKIN_URL), ("GET", STATUS_URL), ("POST", RED_PACKET_URL),
        ])
        self.assertEqual(push.call_count, 2)
        self.assertIn("红包领取成功", push.call_args.args[0])
        self.assertNotIn("fixture-password", str(push.call_args_list))

    def test_login_uses_exact_payload_and_stores_tokens(self) -> None:
        session = Mock()
        session.post.return_value = response(200, {
            "code": 0,
            "message": "success",
            "data": {
                "access_token": "new-access-token",
                "refresh_token": "new-refresh-token",
                "expires_in": 86400,
            },
        })
        tokens = AuthTokens("", "", "user@example.com", "password-secret")

        _login(session, tokens)

        self.assertEqual(session.post.call_args.args[0], LOGIN_URL)
        self.assertEqual(session.post.call_args.kwargs["json"], {
            "email": "user@example.com",
            "password": "password-secret",
        })
        self.assertEqual(tokens.access_token, "new-access-token")
        self.assertEqual(tokens.refresh_token, "new-refresh-token")
        self.assertTrue(tokens.logged_in)

    def test_request_logs_in_when_tokens_are_missing(self) -> None:
        session = Mock()
        session.post.return_value = response(200, {
            "code": 0,
            "data": {
                "access_token": "login-access-token",
                "refresh_token": "login-refresh-token",
            },
        })
        session.request.return_value = response(200, {"ok": True, "data": {}})
        tokens = AuthTokens("", "", "user@example.com", "password-secret")

        payload = _request(session, tokens, "GET", STATUS_URL)

        self.assertTrue(payload["ok"])
        self.assertEqual(
            session.request.call_args.kwargs["headers"]["Authorization"],
            "Bearer login-access-token",
        )

    @patch("signers.aivalux._refresh_access_token")
    def test_401_refreshes_once_without_leaking_tokens(self, refresh: Mock) -> None:
        session = Mock()
        tokens = AuthTokens("expired-access", "refresh-secret")
        session.request.side_effect = [
            response(401, {"ok": False, "error": {"message": "unauthorized"}}),
            response(200, {"ok": True, "data": {}}),
        ]
        def set_new_token(_session: Mock, auth: AuthTokens) -> None:
            auth.access_token = "new-access"
            auth.refreshed = True
        refresh.side_effect = set_new_token
        payload = _request(session, tokens, "GET", STATUS_URL)
        self.assertTrue(payload["ok"])
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(
            session.request.call_args_list[1].kwargs["headers"]["Authorization"],
            "Bearer new-access",
        )

    def test_request_exception_does_not_echo_secret(self) -> None:
        detail = _safe_request_error(
            requests.exceptions.InvalidHeader("invalid access-token-secret")
        )
        self.assertNotIn("access-token-secret", detail)


    def test_refresh_token_rotation_is_detected(self) -> None:
        session = Mock()
        session.post.return_value = response(200, {
            "code": 0,
            "data": {
                "access_token": "new-access-token",
                "refresh_token": "rotated-refresh-token",
            },
        })
        tokens = AuthTokens("expired-access-token", "old-refresh-token")

        _refresh_access_token(session, tokens)

        self.assertTrue(tokens.refreshed)
        self.assertTrue(tokens.refresh_token_rotated)
        self.assertEqual(tokens.access_token, "new-access-token")
        self.assertEqual(tokens.refresh_token, "rotated-refresh-token")
        self.assertEqual(session.post.call_args_list[0].kwargs["json"], {
            "refresh_token": "old-refresh-token"
        })

        session.post.return_value = response(200, {
            "code": 0,
            "data": {
                "access_token": "newer-access-token",
                "refresh_token": "rotated-refresh-token",
            },
        })
        _refresh_access_token(session, tokens)

        self.assertTrue(tokens.refresh_token_rotated)
        self.assertEqual(session.post.call_args_list[1].kwargs["json"], {
            "refresh_token": "rotated-refresh-token"
        })

    def test_remote_error_message_redacts_known_credentials(self) -> None:
        session = Mock()
        session.headers = {"Cookie": "cookie-secret"}
        session.request.return_value = response(400, {
            "ok": False,
            "error": {
                "code": "BAD_REQUEST",
                "message": "bad access-secret and cookie-secret",
            },
        })
        tokens = AuthTokens("access-secret", "")

        with self.assertRaises(AivaluxError) as caught:
            _request(session, tokens, "GET", STATUS_URL)

        detail = str(caught.exception)
        self.assertNotIn("access-secret", detail)
        self.assertNotIn("cookie-secret", detail)


if __name__ == "__main__":
    unittest.main()
