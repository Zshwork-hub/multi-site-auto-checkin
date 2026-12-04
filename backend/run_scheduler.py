"""启动平台调度器。"""

from __future__ import annotations

import argparse
import os

from backend.core.executor import TaskExecutor
from backend.core.scheduler import TaskScheduler
from backend.core.storage import SQLitePlatformStore
from backend.core.users import UserStore
from backend.modules.registry import build_registry
from backend.notification import notify_run


def parse_daily(value: str) -> tuple[str, int, int]:
    try:
        task_id, clock = value.split("=", 1)
        hour, minute = map(int, clock.split(":"))
        if not task_id or not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("请使用 任务ID=HH:MM 格式") from None
    return task_id, hour, minute


def main() -> int:
    parser = argparse.ArgumentParser(description="启动平台任务调度器")
    parser.add_argument("--database", default="data/platform.db")
    parser.add_argument("--task-id", default="mihoyo.game_checkin")
    parser.add_argument("--hour", type=int, default=7)
    parser.add_argument("--minute", type=int, default=15)
    parser.add_argument("--daily", action="append", type=parse_daily, metavar="任务ID=HH:MM",
                        help="添加一个每日任务，可重复使用。填写后使用这组任务")
    parser.add_argument("--notify", action="store_true", help="通过 PushPlus 推送定时任务结果")
    args = parser.parse_args()

    master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
    if not master_key:
        raise SystemExit("请先设置 PLATFORM_MASTER_KEY")
    if args.notify and not os.getenv("PUSHPLUS_TOKEN", "").strip():
        raise SystemExit("启用微信推送时请设置 PUSHPLUS_TOKEN")
    store = SQLitePlatformStore(args.database, master_key)
    if UserStore(store).initialized():
        parser.error("该数据库使用多人模式，请使用按用户分发结果的调度器")
    registry = build_registry()
    scheduler = TaskScheduler(TaskExecutor(store, registry), notify=notify_run if args.notify else None)
    tasks = args.daily or [(args.task_id, args.hour, args.minute)]
    known = {task.task_id for manifest in registry.list_manifests()
             for task in registry.get(manifest.module_id).list_tasks()}
    seen = set()
    for task_id, hour, minute in tasks:
        if task_id not in known:
            parser.error(f"找不到签到任务 {task_id}")
        if task_id in seen:
            parser.error(f"每天只配置一次任务 {task_id}")
        seen.add(task_id)
        scheduler.add_daily_task(task_id, hour, minute)
    scheduler.start(blocking=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
