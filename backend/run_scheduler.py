"""启动平台调度器。"""

from __future__ import annotations

import argparse
import os

from backend.core.executor import TaskExecutor
from backend.core.scheduler import TaskScheduler
from backend.core.storage import SQLitePlatformStore
from backend.modules.registry import build_registry


def main() -> int:
    parser = argparse.ArgumentParser(description="启动平台任务调度器")
    parser.add_argument("--database", default="data/platform.db")
    parser.add_argument("--task-id", default="mihoyo.game_checkin")
    parser.add_argument("--hour", type=int, default=7)
    parser.add_argument("--minute", type=int, default=15)
    args = parser.parse_args()

    master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
    if not master_key:
        raise SystemExit("请先设置 PLATFORM_MASTER_KEY")
    store = SQLitePlatformStore(args.database, master_key)
    scheduler = TaskScheduler(TaskExecutor(store, build_registry()))
    scheduler.add_daily_task(args.task_id, args.hour, args.minute)
    scheduler.start(blocking=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
