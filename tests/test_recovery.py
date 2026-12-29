"""用临时数据库演练备份、恢复和版本查询，不接触真实账号或外部服务。"""
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from backend.core import delivery, protection
from backend.core.maintenance import Maintenance, VERSION, release_number
from backend.core.models import TaskItemResult
from backend.core.recovery import BackupVault, RecoveryError, recover_new
from backend.core.registry import ModuleRegistry
from backend.core.settings import PlatformSettings
from backend.core.storage import BEIJING, SQLitePlatformStore
from backend.core.users import UserStore
from test_executor import FakeModule


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.key = Fernet.generate_key()
        self.store = SQLitePlatformStore(self.root / "test.db", self.key)
        self.users = UserStore(self.store)
        self.admin = self.users.create_admin("local_admin", "fixture-password")
        registry = ModuleRegistry()
        registry.register(FakeModule())
        self.settings = PlatformSettings(self.store, registry)
        self.services = Maintenance(self.store)
        self.vault = self.services.vault

    def member(self):
        user, session = self.users.signup("member", "fixture-password", "local")
        view = self.store.for_user(user.id)
        cid = view.save_manual_cookie("fake", "测试", "fixture=offline")
        self.settings.save_notification(user.id, "failure", "sample-notification")
        return user, session, view, cid

    def test_backup_day_retention_throttling_and_status(self):
        start = datetime.now(BEIJING).replace(hour=23, minute=58) - timedelta(days=8)
        for i in range(9):
            when = start + timedelta(days=i)
            self.assertIsNotNone(self.vault.take(now=when))
            self.assertIsNone(self.vault.take(now=when))
        now = datetime.now(BEIJING)
        for kind in ("manual", "safety"):
            for i in range(4):
                self.vault.take(kind, now - timedelta(minutes=6-i))
        with self.assertRaises(RecoveryError):
            self.vault.take("manual", now - timedelta(minutes=3))
        info = self.services.status_info()
        self.assertIsNone(info["error"])
        self.assertEqual(len(info["backups"]), 12)
        self.assertEqual(set(info["backups"][0]), {"id", "kind", "created", "size"})
        self.assertTrue(all(datetime.fromtimestamp(r["created"], BEIJING).date() >=
                            now.date() - timedelta(days=6) for r in info["backups"]))

    def test_wrong_key_never_displaces_backups_and_damage_is_rejected(self):
        self.member()
        alternate = BackupVault(SQLitePlatformStore(self.store.database_path, Fernet.generate_key()))
        with self.assertRaises(RecoveryError):
            alternate.take()
        sid = self.services.backup()
        self.assertEqual(self.vault.verify(sid)["bindings"], 1)
        with self.assertRaises(RecoveryError):
            alternate.take(now=datetime.now(BEIJING) + timedelta(days=10))
        self.assertEqual(self.vault.verify(sid)["users"], 2)
        with closing(sqlite3.connect(self.vault.file)) as db, db:
            db.execute("UPDATE snapshots SET payload=zeroblob(32)")
        with self.assertRaises(RecoveryError):
            self.vault.verify(sid)
        self.assertEqual(len(self.users.all_users()), 2)

    def test_deletion_marker_rolls_back_and_prevents_resurrection(self):
        user, token, view, cid = self.member()
        self.users.create_reset(user.id)
        rid = view.start_run("fake.daily", "role", credential_id=cid)
        view.finish_run(rid, "success", "完成", [TaskItemResult("success", "完成")])
        sid = self.services.backup()
        digest = self.users.verify_current(user, "fixture-password")
        with patch.object(delivery, "audit", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.users.erase_self(user, user.username, 1, digest, token)
        self.assertEqual(self.vault.verify(sid), {"users": 2, "bindings": 1, "runs": 1})
        self.users.erase_self(user, user.username, 1, digest, token)
        self.assertEqual(self.vault.verify(sid), {"users": 1, "bindings": 0, "runs": 0})
        recovered = self.root / "new.db"
        recover_new(self.vault.file, recovered, self.key, sid)
        with self.assertRaises(FileExistsError):
            recover_new(self.vault.file, recovered, self.key, sid)
        rebuilt = SQLitePlatformStore(recovered, self.key)
        self.assertEqual(UserStore(rebuilt).all_users(), [self.admin])
        with rebuilt._connection() as db:
            self.assertTrue(protection.config(db).maintenance)
            for table in ("credentials", "runs", "run_items", "platform_sessions", "password_resets",
                          "personal_notifications", "activity_rosters"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_restore_fills_missing_history_and_preserves_identity_and_access(self):
        user, session, view, cid = self.member()
        self.settings.set_schedule("fake.daily", "10:27", True)
        first = view.start_run("fake.daily", "a", credential_id=cid, batch_id="demo")
        view.finish_run(first, "success", "完成", [TaskItemResult("success", "已签")])
        later = view.start_run("fake.daily", "b", credential_id=cid)
        view.finish_run(later, "failed", "旧值")
        now = datetime.now(BEIJING)
        self.settings.record_missed(user.id, "fake.daily", now, now)
        sid = self.services.backup()
        self.settings.set_schedule("fake.daily", "12:00", False)
        self.settings.set_audience("fake", "admin")
        view.replace_cookie(cid, "fake", "fixture=updated")
        self.settings.remove_notification(user.id)
        with self.store._connection() as db:
            protection.save(db, protection.Policy(users=90, registration=False))
            protection.save(db, protection.Quota(people=20), "fake")
            db.execute("DELETE FROM runs WHERE id=?", (first,))
            db.execute("DELETE FROM scheduled_runs")
            db.execute("UPDATE runs SET summary='最新' WHERE id=?", (later,))
        digest = self.users.verify_current(self.admin, "fixture-password")
        _, current = self.users.login(self.admin.username, "fixture-password")
        with self.assertRaises(RecoveryError):
            self.vault.restore_settings(sid, self.admin, digest, current)
        with self.store._connection() as db:
            protection.save(db, protection.Policy(users=90, maintenance=True, registration=False))
        with self.assertRaises(PermissionError):
            self.vault.restore_settings(sid, self.admin, digest, session)
        self.assertEqual(self.vault.restore_settings(sid, self.admin, digest, current), 1)
        self.assertEqual(self.vault.inventory()[0]["kind"], "safety")
        self.assertEqual(self.users.get_session(session), user)
        self.assertEqual(self.settings.task_for(self.admin, "fake.daily")["time"], "10:27")
        self.assertEqual(self.settings.catalog(user), [])
        self.assertEqual(view.get_credential(cid)["cookie"], "fixture=updated")
        self.assertEqual(view.get_run_items(first)[0]["message"], "已签")
        self.assertEqual(view.get_run(later).summary, "最新")
        self.assertEqual(self.settings.scheduled_for_day(user.id, str(now.date()))["fake.daily"]["status"], "missed")
        with self.store._connection() as db:
            self.assertIsNone(db.execute("SELECT token FROM personal_notifications").fetchone()[0])
            policy = protection.config(db)
            self.assertEqual((policy.maintenance, policy.registration, policy.users), (True, False, 50))
            self.assertEqual(protection.config(db, "fake").people, 30)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM delivery_queue").fetchone()[0], 1)
        with self.store._connection() as db:
            db.execute("DELETE FROM scheduled_runs")
            db.execute("DELETE FROM delivery_queue")
        self.assertEqual(self.vault.restore_settings(sid, self.admin, digest, current), 0)
        history = self.settings.scheduled_for_day(user.id, str(now.date()))["fake.daily"]
        self.assertEqual(history["notification_status"], "cancelled")
        self.assertIsNone(history["delivery_state"])

    def test_restore_never_replays_active_tasks_notifications_or_old_sessions(self):
        user, token, view, cid = self.member()
        self.users.create_reset(user.id)
        rid = view.start_run("fake.daily", "role", credential_id=cid)
        now = datetime.now(BEIJING)
        self.settings.record_missed(user.id, "fake.daily", now, now)
        with self.store._connection() as db:
            db.execute("UPDATE scheduled_runs SET status='running'")
        sid = self.services.backup()
        destination = self.root / "offline.db"
        recover_new(self.vault.file, destination, self.key, sid)
        restored = SQLitePlatformStore(destination, self.key)
        self.assertIsNone(UserStore(restored).get_session(token))
        self.assertEqual(restored.for_user(user.id).get_run(rid).status, "interrupted")
        self.assertEqual(restored.for_user(user.id).get_credential(cid)["cookie"], "fixture=offline")
        with restored._connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM password_resets").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT state FROM delivery_queue").fetchone()[0], "cancelled")
            self.assertEqual(tuple(db.execute("SELECT status,notification_status FROM scheduled_runs").fetchone()),
                             ("interrupted", "cancelled"))

    def test_concurrent_writes_cannot_enter_restore(self):
        service = self.services
        service.writers = 2
        with self.assertRaises(RecoveryError), service.recovery_window():
            self.fail()
        service.writers = 1
        with service.recovery_window():
            with self.assertRaises(RecoveryError):
                service.backup()
        self.assertFalse(service.recovering)

    def test_version_survives_restart_and_reports_cached_failures(self):
        old = self.services.installed
        with patch("backend.core.maintenance.time.time", return_value=old+120):
            self.assertEqual(Maintenance(self.store).installed, old)
        self.assertGreater(release_number("checkin-v0.10.0"), release_number("checkin-v0.9.1"))
        with patch("backend.core.maintenance.requests.get") as call:
            call.return_value.status_code = 200
            call.return_value.json.return_value = dict(tag_name=VERSION)
            self.assertEqual(self.services.check_release()["status"], "current")
            self.services.check_release()
            call.assert_called_once()
            for tag, status in (("checkin-v10.0.0", "available"), ("checkin-v0.0.1", "ahead"),
                                ("wrong", "unavailable")):
                self.services.last_check = None
                call.return_value.json.return_value = dict(tag_name=tag)
                self.assertEqual(self.services.check_release()["status"], status)
            self.assertIsNone(self.services.version()["latest"])
