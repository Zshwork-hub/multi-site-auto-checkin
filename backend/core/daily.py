"""运行数据库配置的多人任务，每位用户独立记录与通知。"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import logging
import time
from pathlib import Path
from . import delivery, protection as guard
from .storage import run_history_start
from threading import Lock

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers.base import STATE_RUNNING

from .executor import ExecutionReport, TaskExecutor
from .settings import BEIJING, PlatformSettings
from .users import User, UserStore

LOGGER = logging.getLogger("checkin.daily")


class TaskBusy(RuntimeError):
    pass


class MakeupChanged(RuntimeError):
    """确认后日期或待补签角色发生变化。"""


class ScheduleUnavailable(KeyError):
    pass


class DailyTasks:
    def __init__(self, users: UserStore, settings: PlatformSettings):
        self.users = users
        self.settings = settings
        self.active: set[tuple[str, str]] = set()
        self.queued: set[tuple[str, str]] = set()
        self.writing = Counter()
        self.lock = Lock()
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.manual = set()
        self.pressure_since = None
        self.last_checked = None
        self._started_at = self._heartbeat = None
        self._check_failed = False
        self._checking = self._restoring = False
        self.last_scan = None
        self.last_repair = None
        self.delivery_worker = None
        self.notifier = ThreadPoolExecutor(max_workers=2)
        self.scheduler = BackgroundScheduler(timezone=BEIJING)
        self.scheduler.add_job(self.tick, "interval", seconds=5, max_instances=1, coalesce=True)

    def start(self):
        self._started_at = time.monotonic()
        self.scheduler.start()

    def scheduler_health(self):
        """用单调时钟判断心跳，避免墙上时钟校正时误报。"""
        if self.scheduler.state != STATE_RUNNING:
            return "stopped"
        since = self._heartbeat if self._heartbeat is not None else self._started_at
        if since is not None and time.monotonic() - since > 60:
            return "stale"
        if self._check_failed:
            return "error"
        return "healthy" if self._heartbeat is not None else "starting"

    @contextmanager
    def user_write(self, user_id):
        # 只在登记时持锁，短信、绑定和测试推送等网络请求不阻塞其他用户。
        with self.lock:
            self.writing[user_id] += 1
        try:
            yield
        finally:
            with self.lock:
                self.writing[user_id] -= 1
                if not self.writing[user_id]:
                    del self.writing[user_id]

    def delete_user(self, user_id, *, actor, username, binding_count):
        with self.lock:
            if self.writing[user_id] or any(owner == user_id for owner, _ in self.active | self.queued):
                raise ValueError("该用户有操作或任务正在处理，请稍后再删除")
            self.users.delete_user(user_id, actor=actor, username=username, binding_count=binding_count)

    def close_account(self, user, password, username, binding_count, token):
        digest = self.users.verify_current(user, password)
        with self.lock:
            # 当前 DELETE 自身也经过 user_write 登记。
            if self.writing[user.id] > 1 or any(owner == user.id for owner, _ in self.active | self.queued):
                raise ValueError("当前账号有操作或任务正在进行，请稍后再试")
            self.users.erase_self(user, username, binding_count, digest, token)

    @contextmanager
    def recovery_window(self):
        with self.lock:
            if (self._restoring or self._checking or self.active or self.queued or self.writing
                    or (self.delivery_worker and not self.delivery_worker.done())):
                raise ValueError("当前有操作、任务或通知进行中，请稍后再试")
            self._restoring = True
        try:
            yield
        finally:
            with self.lock:
                self._restoring = False

    def shutdown(self):
        if self.scheduler.running:
            self.scheduler.shutdown(wait=True)
        self.pool.shutdown(wait=True)
        self.notifier.shutdown(wait=True)

    def run(self, user: User, task_id: str, credential_id: str | None = None, *, scheduled_at=None,
            makeup=False, confirmed_roles: list[str] | None = None, confirmed_day: date | None = None) -> ExecutionReport:
        try:
            task = self.settings.task_for(user, task_id)
        except KeyError as exc:
            raise ScheduleUnavailable(task_id) from exc
        if not task["enabled"]:
            raise ScheduleUnavailable(task_id)
        key = (user.id, task_id)
        with self.users.store._connection() as db:
            policy = guard.config(db)
            if policy.maintenance and user.role != "admin":
                raise ScheduleUnavailable(task_id)
            if scheduled_at is None and guard.count(db, "pause"):
                raise guard.Limited("暂缓手动执行，定时任务正常运行")
        with self.lock:
            if self._restoring or not self.users.is_enabled(user.id):
                raise ScheduleUnavailable(task_id)
            if key in self.active or len(self.active) >= policy.workers:
                raise TaskBusy
            if scheduled_at is None:
                if key in self.queued or len(self.manual) >= max(1, policy.workers - 1) or (policy.workers == 1 and self.queued):
                    raise guard.Limited("任务繁忙，请稍后重试")
                self.manual.add(key)
            self.active.add(key)
        try:
            runner = TaskExecutor(self.users.store.for_user(user.id), self.settings.registry)
            makeup_ids = None
            scheduled_day = None
            if scheduled_at is None:
                store = self.users.store.for_user(user.id)
                valid = [c["credential_id"] for c in store.list_credentials(task["module_id"])]
                if credential_id is not None and credential_id not in valid:
                    raise KeyError(credential_id)
                if makeup:
                    eligible = runner.makeup_targets(task_id, credential_id)
                    # 确认框只是用户看到的快照。服务端重新判断归属和资格，不扩大补签范围。
                    if confirmed_roles is not None and (confirmed_day != datetime.now(BEIJING).date()
                            or sorted(confirmed_roles) != sorted(eligible)):
                        raise MakeupChanged
                    if not eligible:
                        return ExecutionReport(task_id, "skipped", "没有待补签角色")
                    makeup_ids = set(eligible)
                    valid = sorted(set(eligible.values()))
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
            status = "failed"
            try:
                report = runner.execute_task(task_id, credential_id=credential_id, makeup_ids=makeup_ids)
                status = "partial" if report.status == "failed" and any(
                    item.status == "success" for item in report.items) else report.status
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
        with self.lock:
            if self._restoring:
                return
            self._checking = True
        try:
            self._dispatch(now)
            if not self.last_repair or now - self.last_repair >= timedelta(minutes=5):
                with self.lock:
                    self.settings.repair_runs(now, self.active | self.queued)
                self.last_repair = now
            self.last_checked = now
            self._heartbeat = time.monotonic()
            self._check_failed = False
        except Exception:
            self._check_failed = True
            raise
        finally:
            with self.lock:
                self._checking = False
            self.request_delivery()

    def request_delivery(self):
        with self.lock:
            if not self._restoring and (self.delivery_worker is None or self.delivery_worker.done()):
                self.delivery_worker = self.notifier.submit(self._deliver)

    def _deliver(self):
        try:
            delivery.drain(self.users, self.settings)
        except Exception as exc:
            LOGGER.warning("通知队列稍后恢复：%s", type(exc).__name__)

    def _dispatch(self, now):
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
            self.last_scan = None
            return
        candidates.sort(key=lambda pair: pair[1]["catchup_minutes"])
        # 全量检查仅在首次、跨日或间隔较长时进行；常规扫描一次批量读，不按用户重复查库。
        recover = (not self.last_scan or now.date() != self.last_scan.date()
                   or now - self.last_scan > timedelta(minutes=10))
        start = run_history_start(now)
        with self.users.store._connection() as db:
            history = {tuple(row) for row in db.execute(
                "SELECT user_id,task_id,day FROM scheduled_runs WHERE day>=?", (start.date().isoformat(),))}
            bases = {(r[0],r[1]): r[2] for r in db.execute("SELECT scope,subject,since FROM plan_baselines")}
            bindings = {}
            for row in db.execute("SELECT id,owner_id,module_id,created_at FROM credentials WHERE status='active'"):
                key = (row["owner_id"], row["module_id"])
                ready = max(row["created_at"], bases.get(("binding", row["id"]), ""))
                bindings[key] = min(bindings.get(key, ready), ready)
            paused = {tuple(r) for r in db.execute("SELECT user_id,task_id FROM personal_tasks WHERE enabled=0")}
        if recover:
            for module, task, planned in tuple(candidates):
                prior = planned - timedelta(days=1)
                while prior >= start:
                    candidates.append((module, task, prior))
                    prior -= timedelta(days=1)
        # 先登记历史缺口，避免当天入队的同名任务挡住之前的日期。
        candidates.sort(key=lambda entry: now < entry[2] + timedelta(minutes=entry[1]["catchup_minutes"]))
        for module, task, planned in candidates:
            day = planned.date().isoformat()
            expired = now >= planned + timedelta(minutes=task["catchup_minutes"])
            task_id = task["task_id"]
            for user in users:
                if user.role != "admin" and (policy.maintenance or module["audience"] == "admin"):
                    continue
                key = (user.id, task_id)
                mid = task["module_id"]
                ready = bindings.get((user.id, mid))
                if (user.id, task_id, day) in history or not ready or key in paused:
                    continue
                floor = max(ready, bases.get(("task", task_id), ""), bases.get(("module", mid), ""),
                            bases.get(("personal", user.id + ":" + task_id), ""),
                            bases.get(("owner", user.id), ""), bases.get(("permission", user.id + ":" + mid), ""),
                            bases.get(("maintenance", "all"), "") if user.role != "admin" else "")
                if planned.astimezone(timezone.utc).isoformat() < floor:  # 跳过最近绑定或启用前的计划
                    continue
                try:
                    current = self.settings.task_for(user, task_id)
                except KeyError:
                    continue
                if not current["enabled"] or not current["scheduled"] or current["time"] != task["time"]:
                    continue
                with self.lock:
                    if (key in self.queued or key in self.active) and planned == self.settings.last_plan(current, now):
                        continue
                    if not expired:
                        if len(self.queued) >= policy.queue:
                            continue
                        self.queued.add(key)
                if expired:
                    self.settings.record_missed(user.id, task_id, planned, now)
                else:
                    self.pool.submit(self._run_scheduled, user, task, day)
        self.last_scan = now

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
            self.run(user, task_id, scheduled_at=now)
        except (ScheduleUnavailable, TaskBusy):
            return
        except Exception as exc:
            LOGGER.error("调度执行失败 %s", type(exc).__name__)
            self.settings.finish_scheduled(user.id, task_id, day, "failed")
        finally:
            with self.lock:
                self.queued.discard((user.id, task_id))
        self.request_delivery()
