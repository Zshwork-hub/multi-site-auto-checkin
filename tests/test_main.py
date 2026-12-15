from __future__ import annotations

import os
import types
import unittest
from unittest.mock import Mock, patch

import requests

from signers.base import push_message
from signers.mihoyo import (
    GENSHIN,
    HONKAI_STAR_RAIL,
    ZENLESS_ZONE_ZERO,
    PETIT_PLANET,
    _headers,
    _planet_activity_id,
    _request_error,
    _sign_role,
)


class PushTests(unittest.TestCase):
    @patch.dict(os.environ, {"PUSHPLUS_TOKEN": "test-token"}, clear=True)
    @patch("signers.base.requests.post")
    def test_non_object_json_is_controlled_failure(self, post: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = []
        post.return_value = response
        self.assertEqual(push_message("test"), (False, "PushPlus 返回了非对象 JSON"))


class MihoyoIsolationTests(unittest.TestCase):
    @patch("signers.mihoyo._json")
    def test_already_signed_is_success(self, parse_json: Mock) -> None:
        parse_json.return_value = {
            "retcode": 0,
            "data": {"is_sign": True, "total_sign_day": 10},
        }
        session = Mock()
        account = types.SimpleNamespace(name="测试账号", value="fake-cookie")
        role = {"game_uid": "123456789", "region": "cn_gf01", "nickname": "旅行者"}

        result = _sign_role(session, account, role, GENSHIN)

        self.assertTrue(result[0])
        self.assertIn("原神", result[1])
        self.assertIn("今日已签到", result[1])
        session.post.assert_not_called()

    @patch("signers.mihoyo._json")
    def test_captcha_response_is_failure(self, parse_json: Mock) -> None:
        parse_json.side_effect = [
            {"retcode": 0, "data": {"is_sign": False, "total_sign_day": 0}},
            {"retcode": 0, "data": {"success": 1, "gt": "masked"}},
        ]
        session = Mock()
        account = types.SimpleNamespace(name="测试账号", value="fake-cookie")
        role = {"game_uid": "123456789", "region": "cn_gf01", "nickname": "旅行者"}

        with patch("signers.mihoyo._pause"):
            result = _sign_role(session, account, role, GENSHIN)

        self.assertFalse(result[0])
        self.assertIn("验证码", result[1])

    def test_sign_timeout_checks_status_before_reporting_result(self):
        account = types.SimpleNamespace(name="测试账号", value="fixture")
        role = {"game_uid": "123456789", "region": "cn_gf01"}
        for signed in (True, False):
            with self.subTest(signed=signed), patch("signers.mihoyo._pause"):
                session = Mock()
                session.get.return_value.json.side_effect = [
                    {"retcode": 0, "data": {"is_sign": False}},
                    {"retcode": 0, "data": {"is_sign": signed}},
                ]
                session.post.side_effect = requests.Timeout
                ok, message = _sign_role(session, account, role, GENSHIN)
                self.assertEqual(ok, signed)
                self.assertIn("今日已签到" if signed else "提交未确认", message)
                self.assertEqual(session.get.call_count, 2)
                session.post.assert_called_once()

    @patch("signers.mihoyo.requests.get")
    def test_planet_activity_is_read_from_public_config(self, get: Mock) -> None:
        response = get.return_value.__enter__.return_value
        response.status_code = 200
        response.iter_content.return_value = [
            b'<script>window.__SIGNIN_CONFIG_CACHE__ = {"e202611241658231":{"biz":"hyg"},',
            b'"e202311201442471":{"biz":"hk4e"}};</script>',
        ]
        self.assertEqual(_planet_activity_id(), "e202611241658231")
        self.assertNotIn("headers", get.call_args.kwargs)
        self.assertNotIn("cookies", get.call_args.kwargs)

        response.iter_content.return_value = [
            b'<script>window.__SIGNIN_CONFIG_CACHE__ = {"e202311201442471":{"biz":"hk4e"}};</script>',
        ]
        with self.assertRaises(ValueError):
            _planet_activity_id()

    @patch("signers.mihoyo._planet_activity_id", return_value="e202611241658231")
    @patch("signers.mihoyo._pause")
    @patch("signers.mihoyo._json")
    def test_planet_checks_status_after_signing(self, parse_json: Mock, pause: Mock, activity: Mock) -> None:
        account = types.SimpleNamespace(name="测试账号", value="fake-cookie")
        role = {"game_uid": "123456789", "region": "prod_gf_cn", "nickname": "种星人"}
        unsigned = {"retcode": 0, "data": {"is_sign": False, "total_sign_day": 0}}
        accepted = {"retcode": 0, "data": {}}
        for receipt, confirmation, expected, message in (
            (accepted, {"retcode": 0, "data": {"is_sign": True}}, True, "获得 露芽×10"),
            (accepted, unsigned, False, "尚未确认签到"),
            ({"retcode": 0, "data": {"gt_result": {"is_risk": True}}}, None, False, "验证码"),
        ):
            with self.subTest(message=message):
                session = Mock()
                parse_json.side_effect = [unsigned, receipt, confirmation, {
                    "retcode": 0, "data": {"awards": [{"name": "露芽", "cnt": 10}]},
                }]
                ok, detail = _sign_role(session, account, role, PETIT_PLANET)

                self.assertEqual(ok, expected)
                self.assertIn(message, detail)
                self.assertEqual(session.post.call_args.args, (f"{PETIT_PLANET.sign_url}?lang=zh-cn",))
                params = {"act_id": "e202611241658231", "uid": "123456789", "region": "prod_gf_cn"}
                self.assertEqual(session.post.call_args.kwargs["json"], params)
                self.assertEqual(session.post.call_args.kwargs["headers"]["x-rpc-signgame"], "hyg")
                if confirmation is not None:
                    self.assertEqual(session.get.call_args_list[1].kwargs["params"], params)
                else:
                    session.get.assert_called_once()


class MihoyoContractTests(unittest.TestCase):
    def test_current_game_api_contracts(self) -> None:
        self.assertEqual(
            (
                GENSHIN.game_biz,
                GENSHIN.act_id,
                GENSHIN.info_url,
                GENSHIN.sign_url,
                GENSHIN.signgame,
            ),
            (
                "hk4e_cn",
                "e202311201442471",
                "https://api-takumi.mihoyo.com/event/luna/info?lang=zh-cn",
                "https://api-takumi.mihoyo.com/event/luna/sign",
                "hk4e",
            ),
        )
        self.assertEqual(
            (
                HONKAI_STAR_RAIL.game_biz,
                HONKAI_STAR_RAIL.act_id,
                HONKAI_STAR_RAIL.info_url,
            ),
            (
                "hkrpg_cn",
                "e202304121516551",
                "https://api-takumi.mihoyo.com/event/luna/info?lang=zh-cn",
            ),
        )
        self.assertEqual(
            (
                ZENLESS_ZONE_ZERO.game_biz,
                ZENLESS_ZONE_ZERO.act_id,
                ZENLESS_ZONE_ZERO.info_url,
                ZENLESS_ZONE_ZERO.sign_url,
                ZENLESS_ZONE_ZERO.signgame,
            ),
            (
                "nap_cn",
                "e202406242138391",
                "https://act-nap-api.mihoyo.com/event/luna/zzz/info?lang=zh-cn",
                "https://act-nap-api.mihoyo.com/event/luna/zzz/sign",
                "zzz",
            ),
        )

    @patch("signers.mihoyo._make_ds", side_effect=["ds-one", "ds-two"])
    def test_headers_use_fresh_ds_and_stable_device(self, make_ds: Mock) -> None:
        first = _headers("fake-cookie", GENSHIN)
        second = _headers("fake-cookie", GENSHIN)

        self.assertEqual(first["DS"], "ds-one")
        self.assertEqual(second["DS"], "ds-two")
        self.assertEqual(first["x-rpc-device_id"], second["x-rpc-device_id"])
        self.assertEqual(first["x-rpc-signgame"], "hk4e")
        self.assertEqual(make_ds.call_count, 2)

    def test_request_error_never_echoes_cookie(self) -> None:
        detail = _request_error(requests.exceptions.InvalidHeader("invalid secret-cookie-value"))
        self.assertNotIn("secret-cookie-value", detail)
        self.assertIn("InvalidHeader", detail)

if __name__ == "__main__":
    unittest.main()
