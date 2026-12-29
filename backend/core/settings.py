"""多人模式的平台调度、个人设置和每日执行记录。"""

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import time

from .registry import ModuleRegistry
from .storage import BEIJING, SQLitePlatformStore, run_history_start
from .users import User
from . import delivery, protection as guard


class PlatformSettings:
    def __init__(self, store: SQLitePlatformStore, registry: ModuleRegistry):
        self.store = store
        self.registry = registry
        with store._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS module_audience (
                    module_id TEXT PRIMARY KEY, audience TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS task_schedules (
                    task_id TEXT PRIMARY KEY, time TEXT NOT NULL, enabled INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS personal_tasks (
                    user_id TEXT NOT NULL, task_id TEXT NOT NULL, enabled INTEGER NOT NULL,
                    PRIMARY KEY (user_id, task_id)
                );
                CREATE TABLE IF NOT EXISTS personal_notifications (
                    user_id TEXT PRIMARY KEY, mode TEXT NOT NULL, token BLOB
                );
                CREATE TABLE IF NOT EXISTS scheduled_runs (
                    user_id TEXT NOT NULL, task_id TEXT NOT NULL, day TEXT NOT NULL,
                    planned_at TEXT NOT NULL, started_at TEXT NOT NULL, status TEXT NOT NULL,
                    interrupted_at TEXT,
                    PRIMARY KEY (user_id, task_id, day)
                );
                CREATE TABLE IF NOT EXISTS notification_tests (
                    user_id TEXT PRIMARY KEY, attempted_at INTEGER NOT NULL
                );
            """)

            columns = {row["name"] for row in db.execute("PRAGMA table_info(scheduled_runs)")}
            if "interrupted_at" not in columns:
                db.execute("ALTER TABLE scheduled_runs ADD COLUMN interrupted_at TEXT")
            if "notification_status" not in columns:
                db.execute("ALTER TABLE scheduled_runs ADD COLUMN notification_status TEXT")

            guard.initialize(db)
            delivery.initialize(db)
            db.executemany("INSERT OR IGNORE INTO module_audience VALUES(?,?)",
                           [(m.module_id, m.default_audience) for m in registry.list_manifests()])
            store.enforce_limits = bool(db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='platform_users'"
            ).fetchone())

    def catalog(self, user: User):
        with self.store._connection() as db:
            audiences = dict(db.execute("SELECT module_id, audience FROM module_audience"))
            visible = {mid for mid, mode in audiences.items()
                       if guard.permitted(db, mid, user.id, user.role, mode)}
            schedules = {row["task_id"]: row for row in db.execute("SELECT * FROM task_schedules")}
            preferences = dict(db.execute("SELECT task_id, enabled FROM personal_tasks WHERE user_id = ?", (user.id,)))
        tasks = self.registry.tasks()
        result = []
        for manifest in self.registry.list_manifests():
            audience = audiences.get(manifest.module_id, manifest.default_audience)
            if manifest.module_id not in visible:
                continue
            module = {**asdict(manifest), "audience": audience, "tasks": []}
            for task in tasks.values():
                if task.module_id != manifest.module_id:
                    continue
                saved = schedules.get(task.task_id)
                module["tasks"].append({
                    **asdict(task), "time": saved["time"] if saved else task.daily_time,
                    "scheduled": bool(saved["enabled"]) if saved else task.default_enabled,
                    "enabled": bool(preferences.get(task.task_id, True)),
                })
            result.append(module)
        return result

    def task_for(self, user: User, task_id: str):
        for module in self.catalog(user):
            for task in module["tasks"]:
                if task["task_id"] == task_id and module["audience"] != "paused":
                    return task
        raise KeyError(task_id)

    def module_for(self, user: User, module_id: str):
        for module in self.catalog(user):
            if module["module_id"] == module_id and module["audience"] != "paused":
                return module
        raise KeyError(module_id)

    def set_audience(self, module_id, audience, *, actor=None):
        self.registry.get(module_id)
        with self.store._connection() as db:
            if actor:
                delivery.baseline(db, "module", module_id)
                delivery.audit(db, actor, "调整模块范围", module_id)
            db.execute("INSERT INTO module_audience VALUES (?, ?) ON CONFLICT(module_id) "
                       "DO UPDATE SET audience=excluded.audience", (module_id, audience))

    def set_schedule(self, task_id, clock, enabled, *, expected=None, actor=None):
        if task_id not in self.registry.tasks():
            raise KeyError(task_id)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            task = self.registry.tasks()[task_id]
            previous = db.execute("SELECT time,enabled FROM task_schedules WHERE task_id=?", (task_id,)).fetchone()
            current = tuple(previous) if previous else (task.daily_time, task.default_enabled)
            if expected is not None and current != expected:
                raise ValueError("计划已修改")
            if actor and current != (clock, enabled):
                delivery.baseline(db, "task", task_id)
            if actor:
                delivery.audit(db, actor, "调整调度", task_id + " · " + (clock if enabled else "暂停"))
            db.execute("INSERT INTO task_schedules VALUES (?, ?, ?) ON CONFLICT(task_id) "
                       "DO UPDATE SET time=excluded.time, enabled=excluded.enabled", (task_id, clock, enabled))

    def set_personal_task(self, user_id, task_id, enabled, *, expected=None):
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT enabled FROM personal_tasks WHERE user_id=? AND task_id=?",
                                  (user_id, task_id)).fetchone()
            current = bool(previous[0]) if previous else True
            if expected is not None and current != expected:
                raise ValueError("任务开关已变化，请刷新后重试")
            if enabled != current:
                delivery.baseline(db, "personal", user_id + ":" + task_id)
            db.execute("INSERT INTO personal_tasks VALUES (?, ?, ?) ON CONFLICT(user_id, task_id) "
                       "DO UPDATE SET enabled=excluded.enabled", (user_id, task_id, enabled))

    def notification(self, user_id):
        with self.store._connection() as db:
            row = db.execute("SELECT mode, token FROM personal_notifications WHERE user_id = ?", (user_id,)).fetchone()
        return (row["mode"], row["token"]) if row else ("failure", None)

    def save_notification(self, user_id, mode, token):
        encrypted = None if not token else self.store._cipher.encrypt(token.encode("utf-8"))
        with self.store._connection() as db:
            db.execute("INSERT INTO personal_notifications VALUES (?, ?, ?) ON CONFLICT(user_id) "
                       "DO UPDATE SET mode=excluded.mode, token=COALESCE(excluded.token, personal_notifications.token)",
                       (user_id, mode, encrypted))

    def remove_notification(self, user_id):
        with self.store._connection() as db:
            db.execute("UPDATE personal_notifications SET token=NULL WHERE user_id = ?", (user_id,))

    def notification_token(self, encrypted):
        return self.store._cipher.decrypt(encrypted).decode("utf-8")

    def claim_notification_test(self, user_id):
        now = int(time.time())
        with self.store._connection() as db:
            return db.execute("""
                INSERT INTO notification_tests VALUES (?, ?)
                ON CONFLICT(user_id) DO UPDATE SET attempted_at=excluded.attempted_at
                WHERE notification_tests.attempted_at <= ?
            """, (user_id, now, now - 60)).rowcount == 1

    def scheduled_for_day(self, user_id, day):
        with self.store._connection() as db:
            rows = db.execute("""
                SELECT s.task_id, s.planned_at, s.started_at, s.status, s.interrupted_at, s.notification_status,
                       q.state AS delivery_state
                FROM scheduled_runs s LEFT JOIN delivery_queue q USING(user_id, task_id, day)
                WHERE s.user_id=? AND s.day=?
            """, (user_id, day)).fetchall()
        return {row["task_id"]: dict(row) for row in rows}

    def recent_schedule_issues(self, user_id, limit=10):
        with self.store._connection() as db:
            rows = db.execute("""
                SELECT s.task_id, s.planned_at, s.status, s.notification_status, q.state AS delivery_state
                FROM scheduled_runs s LEFT JOIN delivery_queue q USING(user_id, task_id, day)
                WHERE s.user_id=? AND s.day>=? AND (
                    s.status IN ('missed', 'failed', 'interrupted', 'partial') OR s.notification_status='failed'
                ) ORDER BY s.planned_at DESC LIMIT ?
            """, (user_id, run_history_start(datetime.now(BEIJING)).date().isoformat(), limit)).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def last_plan(task, now):
        hour, minute = map(int, task["time"].split(":"))
        planned = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if planned > now:
            planned -= timedelta(days=1)
        return planned

    @classmethod
    def due_at(cls, task, now):
        planned = cls.last_plan(task, now)
        return planned if now < planned + timedelta(minutes=task["catchup_minutes"]) else None

    def _can_schedule(self, db, user_id):
        # 扫描结果可能早于用户删除；在同一写事务中重新确认，避免回写孤立记录。
        if not self.store.enforce_limits:
            return True
        db.execute("BEGIN IMMEDIATE")
        return db.execute("SELECT 1 FROM platform_users WHERE id=? AND enabled=1",
                          (user_id,)).fetchone() is not None

    def record_missed(self, user_id, task_id, planned, now):
        with self.store._connection() as db:
            if not self._can_schedule(db, user_id):
                return False
            inserted = db.execute(
                "INSERT OR IGNORE INTO scheduled_runs (user_id, task_id, day, planned_at, started_at, status) "
                "VALUES (?, ?, ?, ?, ?, 'missed')",
                (user_id, task_id, planned.date().isoformat(), planned.isoformat(), now.isoformat()),
            ).rowcount == 1

            if inserted:
                delivery.enqueue(db, user_id, task_id, planned.date().isoformat(), "missed")
            return inserted

    def set_notification_status(self, user_id, task_id, day, status):
        with self.store._connection() as db:
            db.execute("UPDATE scheduled_runs SET notification_status = ? WHERE user_id = ? AND task_id = ? AND day = ?",
                       (status, user_id, task_id, day))

    def claim_due(self, user_id, task, now):
        planned = self.due_at(task, now)
        if planned is None:
            return None
        day = planned.date().isoformat()
        with self.store._connection() as db:
            if not self._can_schedule(db, user_id):
                return None
            claimed = db.execute(
                "INSERT OR IGNORE INTO scheduled_runs (user_id, task_id, day, planned_at, started_at, status) "
                "VALUES (?, ?, ?, ?, ?, 'running')",
                (user_id, task["task_id"], day, planned.isoformat(), now.isoformat()),
            ).rowcount == 1
        return day if claimed else None

    def finish_scheduled(self, user_id, task_id, day, status):
        with self.store._connection() as db:
            if db.execute("UPDATE scheduled_runs SET status = ? WHERE user_id = ? AND task_id = ? AND day = ? AND status='running'",
                          (status, user_id, task_id, day)).rowcount:
                delivery.enqueue(db, user_id, task_id, day, status)

    def mark_interrupted(self):
        now = datetime.now(timezone.utc).isoformat()
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            unfinished = db.execute("SELECT user_id, task_id, day FROM scheduled_runs WHERE status='running'").fetchall()
            for row in unfinished:
                delivery.enqueue(db, row["user_id"], row["task_id"], row["day"], "interrupted")
            db.execute("UPDATE scheduled_runs SET status = 'interrupted', interrupted_at = ? WHERE status = 'running'",
                       (now,))
            db.execute("UPDATE runs SET status = 'interrupted', finished_at = ?, summary = '任务运行中断' "
                       "WHERE status = 'running'", (now,))

    def repair_runs(self, now, active):
        # 持续写入失败时，等任务退出并经过宽限期再纠正状态，绝不再次请求第三方。
        cutoff = now - timedelta(minutes=15)
        with self.store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            pending = db.execute("SELECT id,owner_id,task_id FROM runs WHERE status='running' AND started_at<?",
                                 (cutoff.astimezone(timezone.utc).isoformat(),)).fetchall()
            for run in pending:
                if (run["owner_id"], run["task_id"]) not in active:
                    db.execute("UPDATE runs SET status='interrupted',finished_at=?,summary=? WHERE id=? AND status='running'",
                               (now.astimezone(timezone.utc).isoformat(), "结果未确认，请查看站点状态", run["id"]))
            pending = db.execute("SELECT user_id,task_id,day FROM scheduled_runs WHERE status='running' AND started_at<?",
                                 (cutoff.astimezone(BEIJING).isoformat(),)).fetchall()
            for row in pending:
                if (row["user_id"], row["task_id"]) not in active:
                    db.execute("UPDATE scheduled_runs SET status='interrupted',interrupted_at=? "
                               "WHERE user_id=? AND task_id=? AND day=?", (now.isoformat(), *row))
                    delivery.enqueue(db, *row, "interrupted")
