from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from cryptography.fernet import Fernet

from backend.core.executor import TaskExecutor
from backend.core.models import AccountProfile, ModuleManifest, TaskDefinition, TaskItemResult, TaskResult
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
        return [
            AccountProfile(
                "fake-account",
                "fake",
                "测试账号",
                "uid-1",
                credential.get("credential_id", ""),
                {"game_biz": "fake", "region": "test"},
            )
        ]

    def execute_task(self, task_id, account, credential):
        item = TaskItemResult("success", "执行成功", "测试游戏", account.external_uid)
        return TaskResult("success", "执行成功", (item,))


class ExecutorTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
