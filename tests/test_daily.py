"""覆盖补跑日期、进程重启和队列资格变更。"""

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

from backend.core.daily import DailyTasks
from backend.core.registry import ModuleRegistry
from backend.core.settings import BEIJING, PlatformSettings
from backend.core.storage import SQLitePlatformStore
from backend.core.users import UserStore
from test_executor import FakeModule


class DailyTaskTests(unittest.TestCase):
    task_id = "fake.daily"
    after_midnight = datetime(2026, 1, 2, 0, 10, tzinfo=BEIJING)
    prior_day = "2026-01-01"

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = SQLitePlatformStore(Path(directory.name) / "platform.db", Fernet.generate_key())
        self.users = UserStore(store)
        self.users.create_admin("fixture-admin", "fixture-password")
        self.user, _ = self.users.signup("fixture-user", "fixture-password", "local")
        self.store = store.for_user(self.user.id)
        self.binding = self.store.save_manual_cookie("fake", "测试账号", "fixture=valid")
        registry = ModuleRegistry()
        registry.register(FakeModule())
        self.settings = PlatformSettings(store, registry)
        self.settings.set_schedule(self.task_id, "23:30", True)
        self.daily = DailyTasks(self.users, self.settings)
        self.addCleanup(self.daily.shutdown)

    def test_heartbeat_requires_success_and_expires_even_if_scheduler_thread_is_running(self):
        service = self.daily
        self.assertEqual(service.scheduler_health(), "stopped")
        with patch.object(service.scheduler, "state", 1), patch.object(service, "request_delivery"), \
                patch("backend.core.daily.time.monotonic", return_value=100) as clock:
            service._started_at = 100
            self.assertEqual(service.scheduler_health(), "starting")
            with patch.object(service, "_dispatch", side_effect=ValueError):
                with self.assertRaises(ValueError):
                    service.tick()
                self.assertEqual(service.scheduler_health(), "error")
                self.assertIsNone(service.last_checked)
            with patch.object(service, "_dispatch") as dispatch:
                service.tick()
                self.assertEqual(service.scheduler_health(), "healthy")
                clock.return_value = 161
                self.assertEqual(service.scheduler_health(), "stale")
                with service.recovery_window():
                    service.tick()
                    dispatch.assert_called_once()
                service.tick()
                self.assertEqual(service.scheduler_health(), "healthy")
                with service.user_write(self.user.id), self.assertRaises(ValueError):
                    with service.recovery_window():
                        self.fail("操作期间不应进入恢复状态")

    def test_catchup_completes_original_day_and_keeps_next_day_available(self):
        report = self.daily.run(self.user, self.task_id, scheduled_at=self.after_midnight)
        self.assertEqual(report.status, "success")
        self.assertEqual(self.settings.scheduled_for_day(self.user.id, self.prior_day)[self.task_id]["status"], "success")
        self.assertEqual(self.settings.scheduled_for_day(self.user.id, "2026-01-02"), {})
        self.settings.mark_interrupted()
        with self.assertRaises(KeyError):
            self.daily.run(self.user, self.task_id, scheduled_at=self.after_midnight)
        self.assertEqual(len(self.store.list_runs()), 1)

    def test_interrupted_claim_stays_deduplicated_and_manual_retry_is_allowed(self):
        task = self.settings.task_for(self.user, self.task_id)
        self.settings.claim_due(self.user.id, task, self.after_midnight)
        old_run = self.store.start_run(self.task_id, "", credential_id=self.binding)
        self.settings.mark_interrupted()
        self.assertEqual(self.store.get_run(old_run).status, "interrupted")
        scheduled = self.settings.scheduled_for_day(self.user.id, self.prior_day)[self.task_id]
        self.assertEqual(scheduled["status"], "interrupted")
        self.assertIsNotNone(scheduled["interrupted_at"])
        with self.assertRaises(KeyError):
            self.daily.run(self.user, self.task_id, scheduled_at=self.after_midnight)
        self.assertEqual(self.daily.run(self.user, self.task_id).status, "success")

    def test_queued_task_rechecks_access_and_schedule_before_running(self):
        task = self.settings.task_for(self.user, self.task_id)
        with patch("backend.core.daily.datetime") as clock:
            clock.now.return_value = self.after_midnight
            self.users.set_enabled(self.user.id, False)
            self.daily._run_scheduled(self.user, task, self.prior_day)
            self.users.set_enabled(self.user.id, True)
            self.settings.set_schedule(self.task_id, "19:00", True)
            self.daily._run_scheduled(self.user, task, self.prior_day)
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(self.settings.scheduled_for_day(self.user.id, self.prior_day), {})

    def test_expired_window_across_midnight_records_one_missed_run_and_push_failure(self):
        now = datetime(2026, 1, 2, 2, 0, tzinfo=BEIJING)
        with self.store._connection() as db:
            db.execute("UPDATE credentials SET created_at = ? WHERE id = ?",
                       (datetime(2026, 1, 1, tzinfo=timezone.utc).isoformat(), self.binding))
        self.settings.save_notification(self.user.id, "failure", "fixture-token")
        with patch("backend.notification.push_message", return_value=(False, "测试拒绝")) as send:
            self.daily.tick(now)
            self.daily.tick(now)
            self.daily.notifier.shutdown(wait=True)
        schedule = self.settings.scheduled_for_day(self.user.id, self.prior_day)[self.task_id]
        self.assertEqual(schedule["status"], "missed")
        self.assertEqual(schedule["notification_status"], "failed")
        send.assert_called_once()
