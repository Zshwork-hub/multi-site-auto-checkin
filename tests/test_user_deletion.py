"""删除平台用户：所有数据使用隔离的临时数据库，绝不请求第三方。"""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cryptography.fernet import Fernet

from backend.core import delivery, protection
from backend.core.daily import DailyTasks
from backend.core.models import AccountProfile, TaskItemResult
from backend.core.registry import ModuleRegistry
from backend.core.settings import BEIJING, PlatformSettings
from backend.core.storage import SQLitePlatformStore
from backend.core.users import UserStore
from test_executor import FakeModule


class DeleteUserTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = SQLitePlatformStore(Path(directory.name) / "delete.db", Fernet.generate_key())
        self.users = UserStore(self.store)
        self.admin = self.users.create_admin("admin", "fixture-password")
        self.user, self.session = self.users.signup("Member", "fixture-password", "local")
        registry = ModuleRegistry()
        registry.register(FakeModule())
        self.settings = PlatformSettings(self.store, registry)
        self.daily = DailyTasks(self.users, self.settings)
        self.addCleanup(self.daily.shutdown)
        self.scoped = self.store.for_user(self.user.id)
        self.binding = self.scoped.save_manual_cookie("fake", "测试绑定", "fixture=offline")
        self.now = datetime.now(BEIJING).replace(hour=7, minute=20)

    def remove(self):
        self.daily.delete_user(self.user.id, actor=self.admin.id, username=self.user.username, binding_count=1)

    def test_delete_removes_only_this_user_and_releases_capacity(self):
        uid = self.user.id
        other = self.store.for_user(self.admin.id)
        retained = other.save_manual_cookie("fake", "保留", "fixture=other")
        self.scoped.upsert_accounts(self.binding, [AccountProfile("role", "fake", "示例", "123", self.binding)])
        run = self.scoped.start_run("fake.daily", "", credential_id=self.binding)
        self.scoped.finish_run(run, "success", "完成", (TaskItemResult("success", "完成"),))
        code = self.users.create_reset(uid)
        self.settings.set_personal_task(uid, "fake.daily", False)
        self.settings.save_notification(uid, "failure", "fixture")
        self.settings.claim_notification_test(uid)
        self.settings.record_missed(uid, "fake.daily", self.now, self.now)
        with self.store._connection() as db:
            db.execute("INSERT INTO module_access VALUES('fake',?,1)", (uid,))
            db.execute("INSERT INTO onboarding VALUES(?,1)", (uid,))
            for key in ("sender:" + uid, "sync:" + uid + ":" + self.binding, "manual:" + self.binding + ":fake.daily",
                        "manual:" + retained + ":fake.daily"):
                protection.hit(db, key, 1, 60)
            for scope, subject in (("owner", uid), ("permission", uid + ":fake"), ("binding", self.binding),
                                   ("binding", retained)):
                delivery.baseline(db, scope, subject)
            self.assertEqual(protection.usage(db, "fake"), {"people": 2, "total": 2})
            self.assertEqual(db.execute("SELECT COUNT(*) FROM delivery_queue").fetchone()[0], 1)

        self.remove()
        self.assertIsNone(self.users.get_session(self.session))
        with self.assertRaises(ValueError):
            self.users.reset_password(code, "replacement-password")
        with self.assertRaises(KeyError):
            self.remove()
        self.assertEqual(other.get_credential(retained)["cookie"], "fixture=other")
        with self.store._connection() as db:
            self.assertEqual(protection.usage(db, "fake"), {"people": 1, "total": 1})
            self.assertEqual(protection.count(db, "registrations"), 1)
            keys = [row[0] for row in db.execute("SELECT key FROM guard_counts")]
            self.assertIn("manual:" + retained + ":fake.daily", keys)
            self.assertFalse(any(uid in key or self.binding in key for key in keys))
            self.assertEqual([r[0] for r in db.execute("SELECT subject FROM plan_baselines")], [retained])
            for table in ("platform_sessions", "password_resets", "personal_tasks", "personal_notifications",
                          "notification_tests", "scheduled_runs", "delivery_queue", "onboarding", "module_access",
                          "accounts", "activity_rosters", "runs", "run_items"):
                with self.subTest(table=table):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            audit = db.execute("SELECT actor,action,target FROM admin_actions").fetchall()
            self.assertEqual([tuple(r) for r in audit], [(self.admin.id, "删除平台用户", uid[:8])])
        # 同名重新注册不会继承旧资料，旧的确认请求也不能删掉新用户。
        fresh, _ = self.users.signup(self.user.username, "fixture-password", "local")
        self.assertNotEqual(fresh.id, uid)
        with self.assertRaises(KeyError):
            self.remove()
        self.assertTrue(self.users.is_enabled(fresh.id))
        self.assertEqual(self.store.for_user(fresh.id).list_credentials(), [])

    def test_self_removal_requires_current_session_password_and_fresh_confirmation(self):
        digest = self.users.verify_current(self.user, "fixture-password")
        with self.assertRaises(PermissionError):
            self.daily.close_account(self.user, "wrong", self.user.username, 1, self.session)
        with self.assertRaises(PermissionError):
            self.users.erase_self(self.admin, self.admin.username, 0, digest, self.session)
        with self.assertRaises(PermissionError):
            self.users.erase_self(self.user, self.user.username, 1, digest, "expired")
        with self.assertRaises(ValueError):
            self.users.erase_self(self.user, self.user.username, 0, digest, self.session)
        with self.daily.user_write(self.user.id), self.daily.user_write(self.user.id):
            with self.assertRaises(ValueError):
                self.daily.close_account(self.user, "fixture-password", self.user.username, 1, self.session)
        self.assertEqual(self.users.get_session(self.session), self.user)
        _, other_session = self.users.login(self.user.username, "fixture-password")
        with self.daily.user_write(self.user.id):
            self.daily.close_account(self.user, "fixture-password", self.user.username, 1, self.session)
        self.assertIsNone(self.users.get_session(other_session))
        self.assertIsNone(self.users.get_session(self.session))
        self.assertEqual(self.scoped.list_credentials(), [])
        self.assertEqual(self.users.all_users(), [self.admin])
        with self.store._connection() as db:
            entry = db.execute("SELECT actor,target FROM admin_actions WHERE action='用户自行注销'").fetchone()
            self.assertEqual(tuple(entry), ("", ""))

    def test_invalid_actor_self_and_stale_confirmation_cannot_delete(self):
        for target, actor in ((self.user, self.user), (self.admin, self.admin), (self.admin, self.user)):
            with self.assertRaises(PermissionError):
                self.users.delete_user(target.id, actor=actor.id, username=target.username, binding_count=0)
        for name, count in (("member", 1), ("Member", 0)):
            with self.assertRaises(ValueError):
                self.users.delete_user(self.user.id, actor=self.admin.id, username=name, binding_count=count)
        self.assertEqual(self.users.get_session(self.session), self.user)

    def test_rollback_keeps_access_and_bindings_if_audit_fails(self):
        with patch.object(delivery, "audit", side_effect=RuntimeError("模拟写入失败")):
            with self.assertRaises(RuntimeError):
                self.remove()
        self.assertEqual(self.users.get_session(self.session), self.user)
        self.assertEqual(self.scoped.list_credentials()[0]["credential_id"], self.binding)

    def test_busy_owner_is_protected_and_stale_schedules_cannot_write_back(self):
        uid = self.user.id
        task = self.settings.task_for(self.user, "fake.daily")
        with self.daily.user_write(uid):
            with self.assertRaises(ValueError):
                self.remove()
        for queue in (self.daily.active, self.daily.queued):
            queue.add((uid, "fake.daily"))
            with self.assertRaises(ValueError):
                self.remove()
            queue.clear()
        self.settings.save_notification(uid, "failure", "fixture")
        self.settings.record_missed(uid, "fake.daily", self.now, self.now)
        row, = delivery.claim(self.store)
        with self.assertRaises(ValueError):
            self.remove()
        with self.store._connection() as db:
            delivery.settle(db, row, "sent")
        self.users.set_enabled(uid, False, actor=self.admin.id)
        self.remove()
        self.assertFalse(self.settings.record_missed(uid, "fake.daily", self.now, self.now))
        self.assertIsNone(self.settings.claim_due(uid, task, self.now))
        self.assertEqual(self.settings.scheduled_for_day(uid, self.now.date().isoformat()), {})
