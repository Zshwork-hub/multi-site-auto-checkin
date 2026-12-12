"""手动运行平台任务。"""

from __future__ import annotations

import argparse
import os

from backend.core.executor import TaskExecutor
from backend.core.storage import SQLitePlatformStore
from backend.core.users import UserStore
from backend.modules.registry import build_registry


def main() -> int:
    parser = argparse.ArgumentParser(description="手动运行平台签到任务")
    parser.add_argument("task_id", help="任务 ID，例如 mihoyo.game_checkin")
    parser.add_argument("--database", default="data/platform.db")
    parser.add_argument("--user", help="多人模式的平台用户名")
    args = parser.parse_args()

    master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
    if not master_key:
        raise SystemExit("请先设置 PLATFORM_MASTER_KEY")
    try:
        store = UserStore(SQLitePlatformStore(args.database, master_key)).command_store(args.user)
    except ValueError as exc:
        parser.error(str(exc))
    store.prune_runs()
    report = TaskExecutor(store, build_registry()).execute_task(args.task_id)
    print(f"{report.task_id} {report.status} {report.message}")
    for item in report.items:
        print(f"[{item.status}] {item.game} {item.role_uid} {item.message}")
    return 0 if report.status in {"success", "skipped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
