"""定时任务和通知在同一事务中保存。队列只存任务索引，不复制推送码或消息正文。"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
import time
from uuid import uuid4

LOGGER = logging.getLogger("checkin.delivery")
MAX_ATTEMPTS = 3
LEASE_SECONDS = 120


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS delivery_queue (
            id INTEGER PRIMARY KEY, user_id TEXT NOT NULL, task_id TEXT NOT NULL,
            day TEXT NOT NULL, result TEXT NOT NULL, state TEXT NOT NULL,
            created INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            available INTEGER NOT NULL DEFAULT 0, lease TEXT, updated INTEGER NOT NULL,
            UNIQUE(user_id, task_id, day)
        );
        CREATE INDEX IF NOT EXISTS delivery_due ON delivery_queue(state,available);
        CREATE INDEX IF NOT EXISTS delivery_owner ON delivery_queue(user_id,id);
        CREATE TABLE IF NOT EXISTS plan_baselines (
            scope TEXT NOT NULL, subject TEXT NOT NULL, since TEXT NOT NULL,
            PRIMARY KEY(scope,subject)
        );
        CREATE TABLE IF NOT EXISTS admin_actions (
            id INTEGER PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
            target TEXT NOT NULL, created INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS onboarding (
            user_id TEXT PRIMARY KEY, dismissed INTEGER NOT NULL
        );
    """)


def baseline(db, scope, subject):
    db.execute("INSERT OR REPLACE INTO plan_baselines VALUES (?,?,?)",
               (scope, subject, datetime.now(timezone.utc).isoformat()))


def audit(db, admin, action, target=""):
    db.execute("INSERT INTO admin_actions(actor,action,target,created) VALUES(?,?,?,?)",
               (admin, action, target, int(time.time())))


def enqueue(db, user_id, task_id, day, result):
    pref = db.execute("SELECT mode FROM personal_notifications WHERE user_id=? AND token IS NOT NULL",
                      (user_id,)).fetchone()
    if not pref or pref[0] == "off" or (pref[0] == "failure" and result not in {"failed","partial","missed","interrupted"}):
        return
    now = int(time.time())
    if db.execute("""INSERT OR IGNORE INTO delivery_queue
                    (user_id, task_id, day, result, state, created, updated)
                    VALUES(?,?,?,?,'pending',?,?)""", (user_id, task_id, day, result, now, now)).rowcount:
        db.execute("UPDATE scheduled_runs SET notification_status='pending' WHERE user_id=? AND task_id=? AND day=?",
                   (user_id, task_id, day))


def settle(db, row, state, delay=0):
    now = int(time.time())
    changed = db.execute("""UPDATE delivery_queue SET state=?,available=?,lease=NULL,updated=?
                          WHERE id=? AND lease=? AND state='sending'""",
                         (state, now + delay, now, row["id"], row["lease"]))
    if changed.rowcount:
        db.execute("UPDATE scheduled_runs SET notification_status=? WHERE user_id=? AND task_id=? AND day=?",
                   ("failed" if state == "retry" else state, row["user_id"], row["task_id"], row["day"]))


def claim(store):
    # 先领取再提交，网络调用期间不持有数据库写锁。过期租约在重启后恢复。
    now = int(time.time())
    with store._connection() as db:
        if not db.execute("SELECT 1 FROM delivery_queue WHERE state IN ('retry','pending','sending') "
                          "AND available<=? LIMIT 1", (now,)).fetchone():
            return []
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("SELECT * FROM delivery_queue WHERE state IN ('retry','pending','sending') "
                          "AND available<=? ORDER BY id LIMIT 100", (now,)).fetchall()
        selected = []
        for row in rows:
            if row["attempts"] >= MAX_ATTEMPTS:
                settle(db, row, "failed")
                continue
            if selected and (row["user_id"] != selected[0]["user_id"] or
                             row["result"] != "missed" or selected[0]["result"] != "missed"):
                continue
            lease = uuid4().hex
            db.execute("UPDATE delivery_queue SET state='sending',lease=?,available=?,attempts=attempts+1,"
                       "updated=? WHERE id=?", (lease, now + LEASE_SECONDS, now, row["id"]))
            selected.append({**dict(row), "lease":lease, "attempts":row["attempts"] + 1})
        return selected


def drain(users, settings):
    from backend.notification import notify_personal
    from .executor import ExecutionReport

    for _ in range(20):
        rows = claim(settings.store)
        if not rows:
            return
        first = rows[0]
        state = "cancelled"
        try:
            if users.is_enabled(first["user_id"]):
                task = settings.registry.tasks().get(first["task_id"])
                label = task.name if task else "签到任务"
                if len(rows) > 1:
                    label = f"{len(rows)} 项定时任务"
                report = ExecutionReport(first["task_id"], first["result"], "")
                state = notify_personal(settings, first["user_id"], label, report) or "cancelled"
        except Exception as exc:
            LOGGER.warning("推送暂未成功：%s", type(exc).__name__)
            state = "failed"
        with settings.store._connection() as db:
            for row in rows:
                retry = state == "failed" and row["attempts"] < MAX_ATTEMPTS
                settle(db, row, "retry" if retry else state, 60 * row["attempts"] if retry else 0)
