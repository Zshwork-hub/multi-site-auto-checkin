"""统一任务执行器。"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from .models import AccountProfile, TaskItemResult, TaskResult
from .plugin import Credential
from .registry import ModuleRegistry
from .storage import SQLitePlatformStore


LOGGER = logging.getLogger("checkin.platform.executor")


@dataclass(frozen=True)
class ExecutionReport:
    task_id: str
    status: str
    message: str
    run_ids: tuple[str, ...] = ()
    items: tuple[TaskItemResult, ...] = ()


class TaskExecutor:
    def __init__(self, store: SQLitePlatformStore, registry: ModuleRegistry):
        self.store = store
        self.registry = registry

    def _module_for_task(self, task_id: str):
        module_id = task_id.split(".", 1)[0]
        module = self.registry.get(module_id)
        if task_id not in {task.task_id for task in module.list_tasks()}:
            raise ValueError(f"模块不支持任务：{task_id}")
        return module

    def sync_credential_accounts(self, credential_id: str) -> list[AccountProfile]:
        credential_info = next(
            (
                item
                for item in self.store.list_credentials()
                if item["credential_id"] == credential_id
            ),
            None,
        )
        if credential_info is None:
            raise KeyError(f"凭据不存在：{credential_id}")
        module = self.registry.get(credential_info["module_id"])
        credential = dict(self.store.get_credential(credential_id))
        credential["credential_id"] = credential_id
        valid, message = module.validate_credential(credential)
        if not valid:
            raise ValueError(message)
        accounts = module.discover_accounts(credential)
        self.store.upsert_accounts(credential_id, accounts)
        return accounts

    def execute_account(self, task_id: str, account: AccountProfile) -> tuple[str, TaskResult]:
        module = self._module_for_task(task_id)
        credential = self.store.get_credential(account.credential_id)
        credential["credential_id"] = account.credential_id
        run_id = self.store.start_run(task_id, account.account_id)
        try:
            result = module.execute_task(task_id, account, credential)
            self.store.finish_run(run_id, result.status, result.message, result.items)
            return run_id, result
        except Exception as exc:
            self.store.finish_run(run_id, "failed", str(exc))
            raise

    def execute_task(self, task_id: str) -> ExecutionReport:
        module = self._module_for_task(task_id)
        module_id = module.get_manifest().module_id
        discovery_errors: list[str] = []
        synced_credentials: set[str] = set()
        for credential in self.store.list_credentials(module_id):
            try:
                self.sync_credential_accounts(credential["credential_id"])
                synced_credentials.add(credential["credential_id"])
            except Exception as exc:
                detail = f"{credential['name']}：{exc}"
                discovery_errors.append(detail)
                LOGGER.exception("账号同步失败：%s", detail)

        accounts = [
            account
            for account in self.store.list_accounts(module_id)
            if account.credential_id in synced_credentials
        ]
        run_ids: list[str] = []
        items: list[TaskItemResult] = []
        failures = list(discovery_errors)
        for account in accounts:
            try:
                run_id, result = self.execute_account(task_id, account)
                run_ids.append(run_id)
                items.extend(result.items)
                if result.status != "success":
                    failures.append(f"{account.name}：{result.message}")
            except Exception as exc:
                failures.append(f"{account.name}：{exc}")
                LOGGER.exception("任务执行失败：%s", account.name)

        if failures:
            return ExecutionReport(task_id, "failed", "；".join(failures), tuple(run_ids), tuple(items))
        if not accounts:
            return ExecutionReport(task_id, "skipped", "没有发现可执行账号", tuple(run_ids), tuple(items))
        return ExecutionReport(task_id, "success", f"完成 {len(accounts)} 个账号", tuple(run_ids), tuple(items))
