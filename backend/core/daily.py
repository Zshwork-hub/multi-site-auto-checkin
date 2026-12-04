"""运行数据库配置的多人任务，每位用户独立记录与通知。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import logging
from threading import Lock

from apscheduler.schedulers.background import BackgroundScheduler

from .executor import ExecutionReport, TaskExecutor
from .settings import BEIJING, PlatformSettings
from .users import User, UserStore

LOGGER = logging.getLogger("checkin.daily")


class TaskBusy(RuntimeError):
    pass


class DailyTasks:
    def __init__(self, users: UserStore, settings: PlatformSettings):
        self.users = users
        self.settings = settings
        self.active: set[tuple[str, str]] = set()
        self.queued: set[tuple[str, str]] = set()
        self.lock = Lock()
        self.pool = ThreadPoolExecutor(max_workers=4)
        self.notifier = ThreadPoolExecutor(max_workers=2)
        self.scheduler = BackgroundScheduler(timezone=BEIJING)
        self.scheduler.add_job(self.tick, "interval", seconds=5, max_instances=1, coalesce=True)

    def start(self):
        self.scheduler.start()

    def shutdown(self):
        if self.scheduler.running:
            self.scheduler.shutdown(wait=True)
        self.pool.shutdown(wait=True)
        self.notifier.shutdown(wait=True)

    def run(self, user: User, task_id: str, credential_id: str | None = None, *, scheduled_at=None) -> ExecutionReport:
        task = self.settings.task_for(user, task_id)
        if not task["enabled"] or not self.users.is_enabled(user.id):
            raise KeyError(task_id)
        key = (user.id, task_id)
        with self.lock:
            if key in self.active:
                raise TaskBusy
            self.active.add(key)
        try:
            scheduled_day = None
            if scheduled_at is not None:
                scheduled_day = self.settings.claim_due(user.id, task, scheduled_at) if task["scheduled"] else None
                if scheduled_day is None:
                    raise KeyError(task_id)
            runner = TaskExecutor(self.users.store.for_user(user.id), self.settings.registry)
            status = "failed"
            try:
                report = runner.execute_task(task_id, credential_id=credential_id)
                status = report.status
                return report
            finally:
                if scheduled_day is not None:
                    self.settings.finish_scheduled(user.id, task_id, scheduled_day, status)
        finally:
            with self.lock:
                self.active.remove(key)

    def tick(self, now=None):
        now = now or datetime.now(BEIJING)
        users = self.users.all_users()
        if not users:
            return
        admin = next(user for user in users if user.role == "admin")
        candidates = []
        for module in self.settings.catalog(admin):
            for task in module["tasks"]:
                planned = self.settings.due_at(task, now)
                if module["audience"] != "paused" and task["scheduled"] and planned is not None:
                    candidates.append((module, task, planned.date().isoformat()))
        if not candidates:
            return
        candidates.sort(key=lambda pair: pair[1]["catchup_minutes"])
        history = {(user.id, day): self.settings.scheduled_for_day(user.id, day)
                   for day in {candidate[2] for candidate in candidates} for user in users}
        for module, task, day in candidates:
            for user in users:
                if user.role != "admin" and module["audience"] != "all":
                    continue
                if task["task_id"] in history[user.id, day]:
                    continue
                if not self.users.store.for_user(user.id).list_credentials(task["module_id"]):
                    continue
                key = (user.id, task["task_id"])
                with self.lock:
                    if key in self.queued or key in self.active:
                        continue
                    self.queued.add(key)
                self.pool.submit(self._run_scheduled, user, task, day)

    def _run_scheduled(self, user, task, day):
        task_id = task["task_id"]
        now = datetime.now(BEIJING)
        try:
            current = self.settings.task_for(user, task_id)
            planned = self.settings.due_at(current, now)
            if (not current["scheduled"] or not current["enabled"] or current["time"] != task["time"]
                    or planned is None or planned.date().isoformat() != day):
                return
            if not self.users.store.for_user(user.id).list_credentials(task["module_id"]):
                return
            report = self.run(user, task_id, scheduled_at=now)
        except (KeyError, TaskBusy):
            return
        except Exception as exc:
            LOGGER.error("调度执行失败 %s", type(exc).__name__)
            report = ExecutionReport(task_id, "failed", "任务运行异常")
        finally:
            with self.lock:
                self.queued.discard((user.id, task_id))
        self.notifier.submit(self._notify, user.id, task["name"], report)

    def _notify(self, user_id, name, report):
        from backend.notification import notify_personal

        try:
            if self.users.is_enabled(user_id):
                notify_personal(self.settings, user_id, name, report)
        except Exception as exc:
            LOGGER.warning("个人推送失败 %s", type(exc).__name__)
