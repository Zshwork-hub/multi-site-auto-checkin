"""用临时库验证签到台身份规则和失败限流，不访问第三方站点。"""

from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from backend.core.storage import SQLitePlatformStore
from backend.core.users import (
    AuthenticationBusy, LoginThrottled, User, UserStore, _password_hash,
    _username, _validate_password,
)


class AccountRulesTests(unittest.TestCase):
    def test_new_names_and_separators(self):
        for name in ("晴川7", "X-7", "a.b_c-9", "云"*16, "𠮷野家"):
            with self.subTest(name=name):
                self.assertEqual(_username(" " + name + " "), name)
        for name in ("x2", "字"*17, "...", "_sun", "a_-b", "a..z", "abc.", "a b", "abc@",
                     "0123", "9user", "abc\u200bde", "a😀b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                _username(name)

    def test_password_length_and_local_safety_checks(self):
        name = "AutumnCloudMail"
        for password in ("a long sunlit lane", "春江潮水连海平海上明月共潮生舟", "abc 1234 🌲 xYz!?", "green mountains and blue rivers "*2):
            _validate_password(password, name)
        for password in ("a"*13+"!", "a"*64+"!", " "*15, "\u200b"*15, "a"*15, "ab"*9,
                         "012345678901234", "zyxwvutsrqponml", "Password123456789", name.swapcase(),
                         "full line\nnot a password"):
            with self.subTest(length=len(password)), self.assertRaises(ValueError):
                _validate_password(password, name)


class AccountAccessTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = SQLitePlatformStore(Path(directory.name) / "test.db", Fernet.generate_key())
        self.users = UserStore(self.store)

    def test_rejected_registration_does_not_take_a_slot_or_change_admin(self):
        with self.assertRaises(ValueError):
            self.users.create_admin("...", "summer afternoon clouds")
        self.assertFalse(self.users.initialized())
        with self.assertRaises(ValueError):
            self.users.signup("guest", "x"*17, "sample")
        self.assertFalse(self.users.list_users(""))
        with self.store._connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM guard_counts").fetchone()[0], 0)

    def test_legacy_name_and_password_login_remain_valid(self):
        # 旧管理员名长度可达 40，旧密码可以少于新下限，更新密码时也不强制改名。
        old = User("before", "8"+"_historical"*3, "admin")
        password = "old-sample15"
        salt = bytes(range(16))
        with self.store._connection() as db:
            self.users._insert_user(db, old, salt, _password_hash(password, salt))
        current, session = self.users.login(old.username.upper(), password)
        with self.assertRaises(ValueError):
            self.users.update_profile(current, password, ".bad", None)
        with self.assertRaises(ValueError):
            self.users.update_profile(current, password, None, "x"*18)
        self.assertEqual(self.users.get_session(session), old)
        fresh = "a second test sentence"
        self.users.update_profile(current, password, None, fresh)
        self.assertIsNone(self.users.get_session(session))
        self.assertIsNotNone(self.users.login(old.username, fresh))

    def test_invalid_new_password_preserves_reset_link_and_session(self):
        name = "MemberExample123"
        user, session = self.users.signup(name, "a different sample phrase", "local")
        link = self.users.create_reset(user.id)
        for bad in (name.swapcase(), "a"*24, "simple-phrase"):
            with self.assertRaises(ValueError):
                self.users.reset_password(link, bad)
            self.assertEqual(self.users.get_session(session), user)
        with patch("backend.core.users._password_hash", return_value=bytes(64)):
            self.fail_five(name)
        self.users.reset_password(link, "changed test password")
        self.assertIsNone(self.users.get_session(session))
        self.assertIsNotNone(self.users.login(name, "changed test password"))

    def fail_five(self, name):
        for number in range(5):
            self.assertIsNone(self.users.login(name.upper() if number%2 else name, "test-error"))
        with self.assertRaises(LoginThrottled):
            self.users.login("  "+name+"  ", "test-error")

    def test_per_name_window_expires_and_does_not_block_other_names(self):
        epoch = int(time.time())
        with patch("backend.core.users.time.time",return_value=epoch) as clock, \
                patch("backend.core.users._password_hash", return_value=bytes(64)) as check:
            self.fail_five("UnknownUser")
            self.assertEqual(check.call_count, 5)
            clock.return_value = epoch + 58
            with self.assertRaises(LoginThrottled) as rejected:
                self.users.login("unknownuser", "sample")
            self.assertEqual(rejected.exception.seconds, 2)
            self.assertIsNone(self.users.login("another", "sample"))
            clock.return_value = epoch + 60
            self.assertIsNone(self.users.login("UnknownUser", "sample"))
        self.assertTrue(all(self.users.allow_auth_attempt("sample-network") for _ in range(30)))
        self.assertFalse(self.users.allow_auth_attempt("sample-network"))
        with self.store._connection() as db:
            sources = [r[0] for r in db.execute("SELECT source FROM auth_attempts")]
            self.assertTrue(all("unknownuser" not in k and "sample-network" not in k for k in sources))

    def test_success_resets_count_and_busy_does_not_consume_attempts(self):
        name, password = "Member", "the quick brown fox"
        user, _ = self.users.signup(name, password, "local")
        with patch("backend.core.users._password_hash", side_effect=AuthenticationBusy):
            with self.assertRaises(AuthenticationBusy):
                self.users.login(name, password)
        with patch("backend.core.users._password_hash", return_value=bytes(64)):
            for _ in range(4):
                self.assertIsNone(self.users.login(name, "sample"))
        self.assertEqual(self.users.login(name, password)[0], user)
        with patch("backend.core.users._password_hash", return_value=bytes(64)):
            self.fail_five(name)
