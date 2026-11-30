"""基于 APScheduler 的平台任务调度器。"""

from __future__ import annotations

from threading import Event
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

from .executor import ExecutionReport, TaskExecutor


class TaskScheduler:
    def __init__(self, executor: TaskExecutor, timezone_name: str = "Asia/Shanghai"):
        self.executor = executor
        self.scheduler = BackgroundScheduler(timezone=ZoneInfo(timezone_name))

    def add_daily_task(self, task_id: str, hour: int, minute: int) -> None:
        self.scheduler.add_job(
            self.executor.execute_task,
            trigger="cron",
            hour=hour,
            minute=minute,
            args=[task_id],
            id=task_id,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    def run_now(self, task_id: str) -> ExecutionReport:
        return self.executor.execute_task(task_id)

    def start(self, blocking: bool = False) -> None:
        self.scheduler.start()
        if blocking:
            self.scheduler.print_jobs()
            try:
                Event().wait()
            except KeyboardInterrupt:
                self.shutdown()

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=True)
