"""七日回看、整批分页和仅用于显示的账号排序。"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cryptography.fernet import Fernet

from backend.core import activity
from backend.core.daily import DailyTasks, MakeupChanged
from backend.core.executor import TaskExecutor
from test_executor import FakeModule
from backend.core.models import AccountProfile, TaskItemResult
from backend.core.storage import BEIJING, SQLitePlatformStore
from backend.core.users import UserStore
from backend.core.settings import PlatformSettings
from backend.core.registry import ModuleRegistry


class ActivityTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = SQLitePlatformStore(Path(tmp.name) / "example.db", Fernet.generate_key())
        UserStore(self.store)
        PlatformSettings(self.store, ModuleRegistry())
        self.store.enforce_limits = False  # 本组仅测试存储层，使用合成的所有者 ID。
        self.one = self.store.for_user("one")
        self.two = self.store.for_user("two")
        self.a = self.one.save_manual_cookie("m", "第一位", "demo=1")
        self.b = self.one.save_manual_cookie("m", "第二位", "demo=2")
        self.other = self.two.save_manual_cookie("m", "第三位", "demo=3")
        self.today = datetime.now(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)

    def run_at(self, hour, status="success", batch="", role="one", binding=None):
        owner = self.two if binding == self.other else self.one
        rid = owner.start_run("m.daily", role, credential_id=binding or self.a, batch_id=batch)
        owner.finish_run(rid, status, "测试", [TaskItemResult(status, "完成", "游戏", "123", "奖励")])
        with owner._connection() as db:
            db.execute("UPDATE runs SET started_at=? WHERE id=?",
                       ((self.today + timedelta(hours=hour)).astimezone(timezone.utc).isoformat(), rid))
        return rid

    def test_batch_pages_include_all_roles_and_respect_filters(self):
        self.run_at(1, batch="a")
        bad = self.run_at(1.1, "failed", "a", "two", self.b)
        self.run_at(2, batch="b")
        self.run_at(1.2, batch="a", binding=self.other)
        first = activity.batches(self.one, limit=1)
        second = activity.batches(self.one, offset=1, limit=1)
        self.assertEqual(first[0]["batch"], "b")
        self.assertEqual(second[0]["total"], 2)
        self.assertEqual(second[0]["errors"], 1)
        self.assertEqual(activity.batches(self.one, failed_only=True), second)
        self.assertFalse(activity.batches(self.one, credential_id=self.a, failed_only=True))
        self.assertFalse(activity.batches(self.one, task_id="different"))
        self.assertFalse(activity.batches(self.one, credential_id=self.other))
        self.assertEqual(len(activity.batch_detail(self.one, bad)), 2)
        self.assertEqual(activity.batch_detail(self.one, bad, self.b)[0]["items"][0]["reward"], "奖励")
        with self.assertRaises(KeyError):
            activity.batch_detail(self.two, bad)
        with self.assertRaises(KeyError):
            activity.batch_detail(self.one, bad, self.a)

    def test_beijing_midnight_and_retention_include_only_seven_days(self):
        previous = self.run_at(-0.01)
        self.run_at(0)
        self.run_at(1)
        self.run_at(-144)
        expired = self.run_at(-145)
        self.assertEqual(len(activity.batches(self.one)), 4)
        self.assertEqual(len(activity.batches(self.one, day=self.today.date())), 2)
        yesterday = (self.today - timedelta(days=1)).date()
        self.assertEqual(activity.batches(self.one, day=yesterday)[0]["run_id"], previous)
        with self.assertRaises(KeyError):
            activity.batch_detail(self.one, expired)
        self.assertEqual(len(activity.week(self.one)), 3)
        self.assertEqual(activity.week(self.two), {})

    def test_makeup_replaces_failure_not_other_roles_or_discovery_failures(self):
        day = self.today.date().isoformat()
        # 本例只模拟一个绑定下的多个角色，未参与本例的账号暂停。
        self.one.update_binding(self.b, "第二位", False)
        self.run_at(1, "failed", "a", "one")
        self.run_at(1.2, "success", "a", "two")
        self.assertEqual(activity.week(self.one)[day], "failed")
        self.run_at(2, "success", "b", "one")
        self.assertEqual(activity.week(self.one)[day], "success")
        self.run_at(3, "failed", "c", "")
        self.run_at(3.1, "success", "c", "two")
        self.assertEqual(activity.week(self.one)[day], "failed")
        self.run_at(4, "success", "d", "two")
        self.assertEqual(activity.week(self.one)[day], "success")

    def test_unrun_binding_is_incomplete_even_without_cached_roles(self):
        self.run_at(1)
        self.assertEqual(activity.week(self.one)[str(self.today.date())], "failed")
        self.run_at(2, binding=self.b)
        self.assertEqual(activity.week(self.one)[str(self.today.date())], "success")

    def test_roster_includes_unrun_bindings_and_manual_makeup_resolves_miss(self):
        ids = []
        for binding in (self.a, self.b):
            account, = self.one.upsert_accounts(binding, [AccountProfile("role-" + binding, "m", "示例", "123", binding)])
            ids.append(account.account_id)
        today = str(self.today.date())
        settings = PlatformSettings(self.store, ModuleRegistry())
        self.store.enforce_limits = False
        self.assertTrue(settings.record_missed("one", "m.daily", self.today, self.today))
        self.run_at(1, role=ids[0])
        self.assertEqual(activity.week(self.one)[today], "failed")
        self.run_at(2, role=ids[1], binding=self.b)
        self.assertEqual(activity.week(self.one)[today], "success")
        self.assertEqual(settings.scheduled_for_day("one", today)["m.daily"]["status"], "missed")
        self.assertEqual(activity.week(self.two), {})

        # 新增但未发现角色的绑定不能被单个成功覆盖。停用后只检查有效目标。
        empty = self.one.save_manual_cookie("m", "待更新", "fixture=pending")
        self.assertEqual(activity.week(self.one)[today], "failed")
        self.one.update_binding(empty, "已暂停", False)
        self.assertEqual(activity.week(self.one)[today], "success")

    def test_legacy_history_and_saved_scope_do_not_expand_when_adding_roles(self):
        yesterday = self.today - timedelta(days=1)
        day = str(yesterday.date())
        ids = []
        for binding in (self.a, self.b):
            account, = self.one.upsert_accounts(binding, [AccountProfile("role-" + binding, "m", "角色", "1", binding)])
            ids.append(account.account_id)
        with self.one._connection() as db:
            for table in ("accounts", "credentials"):
                db.execute(f"UPDATE {table} SET created_at=?", (yesterday.astimezone(timezone.utc).isoformat(),))
        self.run_at(-5, role=ids[0])
        self.assertEqual(activity.week(self.one)[day], "failed")
        self.run_at(-4, role=ids[1], binding=self.b)
        self.assertEqual(activity.week(self.one)[day], "success")
        self.one.upsert_accounts(self.a, [AccountProfile("extra", "m", "后来发现", "2", self.a)], complete=False)
        self.assertEqual(activity.week(self.one)[day], "success")
        with self.one._connection() as db:
            db.execute("UPDATE activity_rosters SET day=? WHERE owner_id='one'", (day,))
        self.assertEqual(activity.week(self.one)[day], "failed")
        self.one.update_binding(self.a, "暂停", False)
        self.assertEqual(activity.week(self.one)[day], "failed")
        self.store.prune_runs(self.today + timedelta(days=7))
        with self.one._connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM activity_rosters").fetchone()[0], 0)

    def test_display_order_is_private_atomic_and_not_execution_order(self):
        def visible():
            return [row["credential_id"] for row in self.one.list_credentials(for_display=True)]
        original = visible()
        order = list(reversed(original))
        self.one.reorder_credentials("m", original, order)
        self.assertEqual(visible(), order)
        self.assertEqual([c["credential_id"] for c in self.one.list_credentials()], original)
        for expected, bad_order in ((original, order), (order, [self.a, self.a]), (order, [self.other, self.b])):
            with self.assertRaises(ValueError):
                self.one.reorder_credentials("m", expected, bad_order)
        self.assertEqual(visible(), order)
        self.assertEqual(self.two.list_credentials(for_display=True)[0]["credential_id"], self.other)
        self.one.update_binding(self.a, "新备注", False)
        with self.assertRaises(ValueError):
            self.one.update_binding(self.a, "旧备注", True, expected_name="第一位", expected_enabled=True)
        self.assertEqual(self.one.list_credentials(include_paused=True, for_display=True)[0]["credential_id"],
                         order[0])

    def test_task_setting_conflict_and_notification_retry_are_scoped(self):
        settings = PlatformSettings(self.store, ModuleRegistry())
        settings.set_personal_task("one", "m.daily", False, expected=True)
        with self.assertRaises(ValueError):
            settings.set_personal_task("one", "m.daily", True, expected=True)
        day = self.today.date().isoformat()
        now = self.today.isoformat()
        with self.store._connection() as db:
            for user, phase in (("one", "retry"), ("two", "failed")):
                db.execute("""INSERT INTO scheduled_runs
                    (user_id,task_id,day,planned_at,started_at,status,notification_status)
                    VALUES(?, 'm.daily', ?, ?, ?, 'success', 'failed')""", (user, day, now, now))
                db.execute("""INSERT INTO delivery_queue
                    (user_id,task_id,day,state,result,created,updated)
                    VALUES(?, 'm.daily', ?, ?, 'success', 1, 1)""", (user, day, phase))
        self.assertEqual(settings.scheduled_for_day("one", day)["m.daily"]["delivery_state"], "retry")
        self.assertEqual(settings.recent_schedule_issues("two")[0]["delivery_state"], "failed")
        self.assertEqual(activity.week(self.one)[day], "success")

    def test_only_confirmed_roles_can_be_retried_for_the_same_day(self):
        class MakeupModule(FakeModule):
            def list_tasks(self):
                return [replace(super().list_tasks()[0], supports_makeup=True)]

        users = UserStore(self.store)
        admin = users.create_admin("local_admin", "only-for-testing")
        registry = ModuleRegistry()
        registry.register(MakeupModule())
        settings = PlatformSettings(self.store, registry)
        daily = DailyTasks(users, settings)
        self.addCleanup(daily.shutdown)
        owner = self.store.for_user(admin.id)
        executor = TaskExecutor(owner, registry)
        ids = [owner.save_manual_cookie("fake", label, "fixture=valid") for label in ("晨", "暮")]
        targets = [executor.sync_credential_accounts(cid)[0].account_id for cid in ids]
        day = self.today.date()
        for roles, date in ((targets[:1], day), (targets, day - timedelta(days=1)),
                            (["another-account"], day), (targets * 2, day)):
            with self.assertRaises(MakeupChanged):
                daily.run(admin, "fake.daily", makeup=True, confirmed_roles=roles, confirmed_day=date)
        self.assertEqual(owner.list_runs(), [])
        report = daily.run(admin, "fake.daily", ids[1], makeup=True, confirmed_roles=targets[1:], confirmed_day=day)
        self.assertEqual(report.status, "success")
        self.assertEqual([r.account_id for r in owner.list_runs()], targets[1:])
        with self.assertRaises(MakeupChanged):
            daily.run(admin, "fake.daily", makeup=True, confirmed_roles=targets, confirmed_day=day)
        self.assertEqual(list(executor.makeup_targets("fake.daily")), targets[:1])
