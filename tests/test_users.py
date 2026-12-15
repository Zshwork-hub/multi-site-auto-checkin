from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cryptography.fernet import Fernet

from backend.core.models import AccountProfile, TaskItemResult
from backend.core.storage import SQLitePlatformStore
from backend.core.users import UserStore


class PlatformUserTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = SQLitePlatformStore(Path(directory.name) / "platform.db", Fernet.generate_key())
        self.users = UserStore(self.store)

    def test_invite_redeems_once_and_session_can_be_revoked(self):
        code = self.users.create_invite()["code"]

        def register(name):
            try:
                return self.users.register(code, name, "fixture-password")
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(register, ("fixture-first", "fixture-second")))
        self.assertEqual(sum(result is not None for result in results), 1)
        user, token = next(result for result in results if result)
        self.assertEqual(self.users.get_session(token), user)
        self.assertEqual(self.users.list_invites()[0]["status"], "used")
        self.users.logout(token)
        self.assertIsNone(self.users.get_session(token))

    def test_existing_data_moves_to_admin_and_commands_require_an_owner(self):
        binding = self.store.save_manual_cookie("mihoyo", "旧账号", "cookie=fixture")
        run = self.store.start_run("mihoyo.game_checkin", "", credential_id=binding)
        self.store.finish_run(run, "failed", "登录已过期")
        admin = self.users.create_admin("fixture-admin", "fixture-password")
        with self.assertRaisesRegex(ValueError, "--user"):
            self.users.command_store(None)
        scoped = self.users.command_store(admin.username)
        self.assertEqual(scoped.get_run(run).summary, "登录已过期")
        self.assertEqual(scoped.list_credentials()[0]["credential_id"], binding)
        scoped.save_manual_cookie("mihoyo", "新账号", "cookie=new-fixture")
        self.assertEqual(len(scoped.list_credentials()), 2)

    def test_binding_roles_and_failed_discovery_runs_are_private(self):
        first = self.store.for_user("fixture-owner-1")
        other = self.store.for_user("fixture-owner-2")
        binding = first.save_manual_cookie("mihoyo", "账号", "cookie=fixture")
        role = AccountProfile("fixture-role", "mihoyo", "示例角色", "10001", binding)
        first.upsert_accounts(binding, [role])
        run = first.start_run("mihoyo.game_checkin", "", credential_id=binding)
        first.finish_run(run, "failed", "查询失败", (TaskItemResult("failed", "请重试"),))
        self.assertEqual(other.list_credentials(), [])
        self.assertEqual(other.list_accounts(), [])
        self.assertEqual(other.list_runs(), [])
        self.assertEqual(other.get_run_items(run), [])
        with self.assertRaises(KeyError):
            other.get_run(run)
        with self.assertRaises(KeyError):
            other.replace_cookie(binding, "mihoyo", "cookie=other")
        self.assertEqual(first.get_credential(binding)["cookie"], "cookie=fixture")


    def test_reset_revokes_sessions_and_consumes_code_once(self):
        user, session = self.users.register(self.users.create_invite()["code"], "fixture-user", "fixture-password")
        code = self.users.create_reset(user.id)
        self.users.reset_password(code, "fixture-password-new")
        self.assertIsNone(self.users.get_session(session))
        self.assertIsNone(self.users.login(user.username, "fixture-password"))
        self.assertIsNotNone(self.users.login(user.username, "fixture-password-new"))
        with self.assertRaises(ValueError):
            self.users.reset_password(code, "fixture-password-other")

    def test_suspension_revokes_sessions_and_restore_requires_login(self):
        user, session = self.users.register(self.users.create_invite()["code"], "fixture-user", "fixture-password")
        self.users.set_enabled(user.id, False)
        self.assertIsNone(self.users.get_session(session))
        self.assertIsNone(self.users.login(user.username, "fixture-password"))
        self.assertEqual(self.users.all_users(), [])
        self.users.set_enabled(user.id, True)
        self.assertIsNone(self.users.get_session(session))
        self.assertIsNotNone(self.users.login(user.username, "fixture-password"))
