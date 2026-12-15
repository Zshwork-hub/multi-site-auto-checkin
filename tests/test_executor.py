from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

from backend.core.executor import TaskExecutor
from backend.core.models import AccountProfile, ModuleManifest, TaskDefinition, TaskItemResult, TaskResult
from backend.core.plugin import CredentialRejected, PartialDiscovery
from backend.core.registry import ModuleRegistry
from backend.core.storage import SQLitePlatformStore


class FakeModule:
    def get_manifest(self) -> ModuleManifest:
        return ModuleManifest("fake", "测试模块")

    def validate_credential(self, credential):
        return bool(credential.get("cookie")), "ok"

    def list_tasks(self):
        return [TaskDefinition("fake.daily", "fake", "测试任务", "测试执行")]

    def discover_accounts(self, credential):
        if credential["cookie"] == "fixture=expired":
            raise CredentialRejected()
        profiles = [
            AccountProfile(
                credential["credential_id"] + ":role",
                "fake",
                "测试账号",
                "uid-1",
                credential.get("credential_id", ""),
                {"game_biz": "fake", "region": "test"},
            )
        ]
        if credential["cookie"] == "fixture=partial":
            raise PartialDiscovery(profiles, "其他游戏查询失败")
        return profiles

    def execute_task(self, task_id, account, credential):
        item = TaskItemResult("success", "执行成功", "测试游戏", account.external_uid)
        return TaskResult("success", "执行成功", (item,))


class ExecutorTests(unittest.TestCase):
    def test_unbinding_during_discovery_does_not_abort_other_bindings(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key()).for_user("test-user")
            removed = store.save_manual_cookie("fake", "移除账号", "fixture=one")
            kept = store.save_manual_cookie("fake", "保留账号", "fixture=two")
            registry = ModuleRegistry()
            module = FakeModule()
            registry.register(module)

            def discover(credential):
                if credential["credential_id"] == removed:
                    store.remove_credential(removed)
                return FakeModule.discover_accounts(module, credential)

            with patch.object(module, "discover_accounts", side_effect=discover):
                report = TaskExecutor(store, registry).execute_task("fake.daily")
            self.assertEqual(report.status, "success")
            self.assertEqual([run.credential_id for run in store.list_runs()], [kept])

    def test_execute_task_syncs_accounts_and_records_run(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key())
            credential_id = store.save_manual_cookie("fake", "测试凭据", "cookie")
            registry = ModuleRegistry()
            registry.register(FakeModule())

            report = TaskExecutor(store, registry).execute_task("fake.daily")

            self.assertEqual(report.status, "success")
            self.assertEqual(len(report.run_ids), 1)
            self.assertEqual(len(report.items), 1)
            account = store.list_accounts("fake")[0]
            self.assertEqual(account.credential_id, credential_id)
            self.assertEqual(store.get_run(report.run_ids[0]).status, "success")

    def test_update_cookie_keeps_history_and_runs_only_selected_credential(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key())
            first = store.save_manual_cookie("fake", "主账号", "fixture=first")
            second = store.save_manual_cookie("fake", "第二个账号", "fixture=second")
            registry = ModuleRegistry()
            registry.register(FakeModule())
            executor = TaskExecutor(store, registry)
            first_report = executor.execute_task("fake.daily", credential_id=first)
            self.assertEqual(len(first_report.run_ids), 1)
            original_run = store.get_run(first_report.run_ids[0])

            store.replace_cookie(first, "fake", "fixture=expired")
            failed_report = executor.execute_task("fake.daily", credential_id=first)
            self.assertEqual(failed_report.status, "failed")
            self.assertIn("登录已失效", failed_report.message)
            self.assertEqual(store.get_run(failed_report.run_ids[0]).status, "failed")
            self.assertEqual(store.list_accounts(), [])

            store.replace_cookie(first, "fake", "fixture=partial")
            partial_report = executor.execute_task("fake.daily", credential_id=first)
            self.assertEqual(partial_report.status, "failed")
            self.assertEqual(len(partial_report.items), 1)
            self.assertEqual(partial_report.items[0].status, "success")
            self.assertEqual(store.get_run(first_report.run_ids[0]), original_run)
            self.assertEqual(store.list_accounts()[0].account_id, original_run.account_id)
            self.assertEqual(store.get_credential(second)["cookie"], "fixture=second")

    def test_discovery_in_progress_cannot_restore_old_roles_after_login_update(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SQLitePlatformStore(Path(directory) / "platform.db", Fernet.generate_key())
            credential_id = store.save_manual_cookie("fake", "主账号", "fixture=old")
            registry = ModuleRegistry()
            module = FakeModule()
            registry.register(module)
            executor = TaskExecutor(store, registry)

            def discover_with_update(credential):
                store.replace_cookie(credential_id, "fake", "fixture=new")
                return FakeModule.discover_accounts(module, credential)

            with patch.object(module, "discover_accounts", side_effect=discover_with_update):
                report = executor.execute_task("fake.daily")

            self.assertEqual(report.status, "failed")
            self.assertIn("登录已更新", report.message)
            self.assertEqual(store.list_accounts(), [])
            self.assertEqual(report.items, ())


if __name__ == "__main__":
    unittest.main()
