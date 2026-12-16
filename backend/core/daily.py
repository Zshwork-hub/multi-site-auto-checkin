"""运行数据库配置的多人任务，每位用户独立记录与通知。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import logging
import time
from pathlib import Path
from . import protection as guard
from threading import Lock

from apscheduler.schedulers.background import BackgroundScheduler

from .executor import ExecutionReport, TaskExecutor
from .settings import BEIJING, PlatformSettings
from .users import User, UserStore

LOGGER = logging.getLogger("checkin.daily")


class TaskBusy(RuntimeError):
    pass


class ScheduleUnavailable(KeyError):
    pass


class DailyTasks:
    def __init__(self, users: UserStore, settings: PlatformSettings):
        self.users = users
        self.settings = settings
        self.active: set[tuple[str, str]] = set()
        self.queued: set[tuple[str, str]] = set()
        self.lock = Lock()
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.manual = set()
        self.pressure_since = None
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
        try:
            task = self.settings.task_for(user, task_id)
        except KeyError as exc:
            raise ScheduleUnavailable(task_id) from exc
        if not task["enabled"] or not self.users.is_enabled(user.id):
            raise ScheduleUnavailable(task_id)
        key = (user.id, task_id)
        with self.users.store._connection() as db:
            policy = guard.config(db)
            if policy.maintenance and user.role != "admin":
                raise ScheduleUnavailable(task_id)
            if scheduled_at is None and guard.count(db, "pause"):
                raise guard.Limited("暂缓手动执行，定时任务正常运行")
        with self.lock:
            if key in self.active or len(self.active) >= policy.workers:
                raise TaskBusy
            if scheduled_at is None:
                if key in self.queued or len(self.manual) >= max(1, policy.workers - 1) or (policy.workers == 1 and self.queued):
                    raise guard.Limited("任务繁忙，请稍后重试")
                self.manual.add(key)
            self.active.add(key)
        try:
            scheduled_day = None
            if scheduled_at is None:
                store = self.users.store.for_user(user.id)
                valid = [c["credential_id"] for c in store.list_credentials(task["module_id"])]
                if credential_id is not None and credential_id not in valid:
                    raise KeyError(credential_id)
                with store._connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    if not credential_id and not guard.hit(db, "batch:" + user.id, 1, policy.batch):
                        raise guard.Limited(f"批量执行需间隔 {policy.batch} 秒")
                    for cid in ([credential_id] if credential_id else valid):
                        if not guard.hit(db, f"manual:{cid}:{task_id}", 1, policy.manual):
                            raise guard.Limited(f"同一账号执行需间隔 {policy.manual} 秒")
            if scheduled_at is not None:
                scheduled_day = self.settings.claim_due(user.id, task, scheduled_at) if task["scheduled"] else None
                if scheduled_day is None:
                    raise ScheduleUnavailable(task_id)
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
                self.manual.discard(key)

    def protect(self, admin):
        with self.lock:
            queued = len(self.queued)
        with self.users.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            policy = guard.config(db)
            low_memory = False
            try:
                for line in Path("/proc/meminfo").read_text().splitlines():
                    if line.startswith("MemAvailable:"):
                        low_memory = int(line.split()[1]) < 150 * 1024
                        break
            except OSError:
                pass
            if low_memory or queued >= policy.queue:
                self.pressure_since = self.pressure_since or time.monotonic()
                if time.monotonic() - self.pressure_since >= 60:
                    guard.pause(db, "可用内存不足" if low_memory else "定时队列持续满载")
            else:
                self.pressure_since = None
            for key in guard.PAUSES:
                if guard.count(db, key):
                    event = db.execute("SELECT id,message FROM guard_events WHERE id = "
                                       "(SELECT value FROM guard_config WHERE key=?)", ("event:" + key,)).fetchone()
                    if event and guard.hit(db, f"alert:{event[0]}", 1, 3600):
                        self.notifier.submit(self.alert, admin.id, event[1])
        return policy

    def alert(self, owner, reason):
        from signers.base import push_message
        try:
            mode, token = self.settings.notification(owner)
            if token and mode != "off":
                push_message(reason, title="签到台安全提醒",
                             token=self.settings.notification_token(token))
        except Exception:
            LOGGER.warning("管理员保护提醒发送失败")

    def tick(self, now=None):
        now = now or datetime.now(BEIJING)
        users = self.users.all_users()
        if not users:
            return
        admin = next(user for user in users if user.role == "admin")
        policy = self.protect(admin)
        candidates = []
        for module in self.settings.catalog(admin):
            for task in module["tasks"]:
                if module["audience"] != "paused" and task["scheduled"]:
                    planned = self.settings.last_plan(task, now)
                    candidates.append((module, task, planned))
        if not candidates:
            return
        candidates.sort(key=lambda pair: pair[1]["catchup_minutes"])
        days = {planned.date().isoformat() for _, _, planned in candidates}
        history = {(user.id, day): self.settings.scheduled_for_day(user.id, day) for day in days for user in users}
        for module, task, planned in candidates:
            day = planned.date().isoformat()
            expired = self.settings.due_at(task, now) is None
            task_id = task["task_id"]
            for user in users:
                if user.role != "admin" and (policy.maintenance or module["audience"] == "admin"):
                    continue
                if task_id in history[user.id, day]:
                    continue
                store = self.users.store.for_user(user.id)
                if not store.list_credentials(task["module_id"]):
                    continue
                try:
                    self.settings.task_for(user, task_id)
                except KeyError:
                    continue
                key = (user.id, task_id)
                with self.lock:
                    if key in self.queued or key in self.active:
                        continue
                    if not expired:
                        if len(self.queued) >= policy.queue:
                            continue
                        self.queued.add(key)
                if expired:
                    try:
                        current = self.settings.task_for(user, task_id)
                    except KeyError:
                        continue
                    if (current["enabled"] and current["scheduled"] and self.settings.last_plan(current, now) == planned
                            and store.list_credentials(task["module_id"], created_before=planned.astimezone(timezone.utc).isoformat())
                            and self.settings.record_missed(user.id, task_id, planned, now)):
                        report = ExecutionReport(task_id, "missed", "已错过定时执行")
                        self.notifier.submit(self._notify, user.id, task["name"], day, report)
                else:
                    self.pool.submit(self._run_scheduled, user, task, day)

    def _run_scheduled(self, user, task, day):
        task_id = task["task_id"]
        now = datetime.now(BEIJING)
        try:
            try:
                current = self.settings.task_for(user, task_id)
            except KeyError:
                return
            planned = self.settings.due_at(current, now)
            if (not current["scheduled"] or not current["enabled"] or current["time"] != task["time"]
                    or planned is None or planned.date().isoformat() != day):
                return
            if not self.users.store.for_user(user.id).list_credentials(task["module_id"]):
                return
            report = self.run(user, task_id, scheduled_at=now)
        except (ScheduleUnavailable, TaskBusy):
            return
        except Exception as exc:
            LOGGER.error("调度执行失败 %s", type(exc).__name__)
            report = ExecutionReport(task_id, "failed", "任务运行异常")
        finally:
            with self.lock:
                self.queued.discard((user.id, task_id))
        self.notifier.submit(self._notify, user.id, task["name"], day, report)

    def _notify(self, user_id, name, day, report):
        from backend.notification import notify_personal

        try:
            if self.users.is_enabled(user_id):
                status = notify_personal(self.settings, user_id, name, report)
                if status:
                    self.settings.set_notification_status(user_id, report.task_id, day, status)
        except Exception as exc:
            LOGGER.warning("个人推送失败 %s", type(exc).__name__)
            self.settings.set_notification_status(user_id, report.task_id, day, "failed")
