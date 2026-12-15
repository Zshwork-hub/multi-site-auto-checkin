"""基于 APScheduler 的平台任务调度器。"""

from __future__ import annotations

import logging
from collections.abc import Callable
from threading import Event
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler

from .executor import ExecutionReport, TaskExecutor


LOGGER = logging.getLogger("checkin.platform.scheduler")


class TaskScheduler:
    def __init__(
        self,
        executor: TaskExecutor,
        timezone_name: str = "Asia/Shanghai",
        *,
        notify: Callable[[ExecutionReport], None] | None = None,
    ):
        self.executor = executor
        self.notify = notify
        self.scheduler = BackgroundScheduler(timezone=ZoneInfo(timezone_name))

    def add_daily_task(self, task_id: str, hour: int, minute: int) -> None:
        self.scheduler.add_job(
            self._run_scheduled,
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
        self.executor.store.prune_runs()
        return self.executor.execute_task(task_id)

    def _run_scheduled(self, task_id: str) -> ExecutionReport:
        report = self.run_now(task_id)
        if self.notify is not None:
            try:
                self.notify(report)
            except Exception as exc:
                LOGGER.warning("签到结果通知失败：%s", type(exc).__name__)
        return report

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
