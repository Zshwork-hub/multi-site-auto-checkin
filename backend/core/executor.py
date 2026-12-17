"""统一任务执行器。"""

from __future__ import annotations

import logging
import sqlite3
import time
from uuid import uuid4
from dataclasses import dataclass
from datetime import datetime, timezone

from .models import AccountProfile, TaskItemResult, TaskResult
from .plugin import CheckinModule, CredentialRejected, PartialDiscovery
from .registry import ModuleRegistry
from .storage import BEIJING, CredentialChanged, SQLitePlatformStore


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
        credential = self._load_credential(credential_id)
        return self._sync_accounts(module, credential_id, credential)

    def _load_credential(self, credential_id: str) -> dict[str, str]:
        return {**self.store.get_credential(credential_id), "credential_id": credential_id}

    def _sync_accounts(
        self, module: CheckinModule, credential_id: str, credential: dict[str, str]
    ) -> list[AccountProfile]:
        expected = {key: value for key, value in credential.items() if key not in {"credential_id", "module_id"}}
        valid, message = module.validate_credential(credential)
        if not valid:
            raise CredentialRejected(message)
        try:
            accounts = module.discover_accounts(credential)
        except PartialDiscovery as exc:
            stored = self.store.upsert_accounts(
                credential_id, exc.accounts, complete=False, expected_credential=expected
            )
            raise PartialDiscovery(stored, str(exc)) from exc
        return self.store.upsert_accounts(credential_id, accounts, expected_credential=expected)

    def _save_result(self, run_id, status, message, items=()):
        # 外部签到和结果落库必须分离，数据库繁忙时只重试本地写入。
        for attempt in range(3):
            try:
                self.store.finish_run(run_id, status, message, items)
                return
            except sqlite3.OperationalError:
                if attempt < 2:
                    time.sleep(0.1 * (attempt + 1))
                    continue
                break
            except sqlite3.DatabaseError:
                break
        with self.store._connection() as db:
            db.execute("UPDATE runs SET status='interrupted',finished_at=?,summary=? "
                       "WHERE id=? AND status='running' AND (? IS NULL OR owner_id=?)",
                       (datetime.now(timezone.utc).isoformat(), "结果未能保存，请先核对签到状态", run_id,
                        self.store.owner_id, self.store.owner_id))
        raise RuntimeError("运行结果未确认")

    def execute_account(
        self, task_id: str, account: AccountProfile, credential: dict[str, str] | None = None,
        *, batch_id: str = "",
    ) -> tuple[str, TaskResult]:
        module = self._module_for_task(task_id)
        if credential is None:
            credential = self._load_credential(account.credential_id)
        run_id = self.store.start_run(task_id, account.account_id, batch_id=batch_id)
        try:
            result = module.execute_task(task_id, account, credential)
        except Exception as exc:
            LOGGER.error("角色签到失败：%s", type(exc).__name__)
            message = "执行签到时发生异常"
            item = TaskItemResult("failed", message, str(account.metadata.get("game_name", "")), account.external_uid)
            result = TaskResult("failed", message, (item,))
        self._save_result(run_id, result.status, result.message, result.items)
        return run_id, result

    def makeup_targets(self, task_id, credential_id=None):
        task = self.registry.tasks().get(task_id)
        if not task or not task.supports_makeup:
            raise ValueError("此任务不支持补签")
        start = datetime.now(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
        rows = self.store.list_runs(task_id=task_id, since=start.astimezone(timezone.utc).isoformat())
        # 当日成功、运行中、未确认和主动跳过的角色不参与补签。仅处理已绑定的当前角色。
        blocked = {r.account_id for r in rows if r.status != "failed"}
        enabled = {c["credential_id"] for c in self.store.list_credentials(task.module_id)}
        return {role.account_id: role.credential_id for role in self.store.list_accounts(task.module_id)
                if role.credential_id in enabled and (not credential_id or role.credential_id == credential_id)
                and role.account_id not in blocked}

    def execute_task(self, task_id: str, credential_id: str | None = None, *,
                     makeup_ids: set[str] | None = None) -> ExecutionReport:
        module = self._module_for_task(task_id)
        module_id = module.get_manifest().module_id
        failures: list[str] = []
        run_ids: list[str] = []
        batch_id = uuid4().hex
        credentials = self.store.list_credentials(module_id)
        if credential_id is not None:
            credentials = [item for item in credentials if item["credential_id"] == credential_id]
            if not credentials:
                raise KeyError("找不到该任务的账号")
        targets: list[tuple[AccountProfile, dict[str, str]]] = []
        if makeup_ids is not None:
            allowed = self.makeup_targets(task_id, credential_id)
            makeup_ids = makeup_ids.intersection(allowed)
            owners = {allowed[aid] for aid in makeup_ids}
            credentials = [c for c in credentials if c["credential_id"] in owners]
        for info in credentials:
            current_id = info["credential_id"]
            try:
                credential = self._load_credential(current_id)
                found = self._sync_accounts(module, current_id, credential)
            except CredentialRejected:
                status, message = "failed", "登录已失效，请更新登录"
            except CredentialChanged as exc:
                status, message = "failed", str(exc)
            except PartialDiscovery as exc:
                targets.extend((account, credential) for account in exc.accounts)
                status, message = "failed", str(exc)
            except Exception as exc:
                LOGGER.error("账号同步失败：%s", type(exc).__name__)
                status, message = "failed", "角色查询失败，请稍后重试"
            else:
                if found:
                    targets.extend((account, credential) for account in found)
                    continue
                status, message = "skipped", "没有找到绑定的游戏角色"
            detail = f"{info['name']}：{message}"
            try:
                run_id = self.store.start_run(task_id, "", credential_id=current_id, batch_id=batch_id)
            except KeyError:
                LOGGER.info("绑定在角色查询期间已被移除")
                continue
            self._save_result(run_id, status, detail)
            run_ids.append(run_id)
            if status == "failed":
                failures.append(detail)

        if makeup_ids is not None:
            remaining = self.makeup_targets(task_id, credential_id)
            targets = [(a, c) for a, c in targets if a.account_id in makeup_ids and a.account_id in remaining]
        items: list[TaskItemResult] = []
        for account, credential in targets:
            try:
                run_id, result = self.execute_account(task_id, account, credential, batch_id=batch_id)
                run_ids.append(run_id)
                items.extend(result.items)
                if result.status == "failed":
                    failures.append(f"{account.name}：{result.message}")
            except Exception as exc:
                failures.append(f"{account.name}：执行签到时发生异常")
                LOGGER.error("任务执行失败：%s", type(exc).__name__)

        if failures:
            return ExecutionReport(task_id, "failed", "；".join(failures), tuple(run_ids), tuple(items))
        if not targets:
            return ExecutionReport(task_id, "skipped", "没有待补签角色" if makeup_ids is not None else "没有发现可执行账号",
                                   tuple(run_ids), tuple(items))
        if items and all(item.status == "skipped" for item in items):
            return ExecutionReport(task_id, "skipped", "本次未执行签到或领取", tuple(run_ids), tuple(items))
        account_unit = module.get_manifest().account_unit
        return ExecutionReport(task_id, "success", f"已处理 {len(targets)} 个{account_unit}", tuple(run_ids), tuple(items))
