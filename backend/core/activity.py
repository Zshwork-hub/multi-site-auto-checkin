"""签到台只读统计：北京时间自然日、整批分页、按用户隔离。"""
from datetime import datetime, timedelta, timezone

from .storage import BEIJING, RUN_HISTORY_DAYS, run_history_start


def _window(store, day=None):
    now = datetime.now(BEIJING)
    first = run_history_start(now)
    last = first + timedelta(days=RUN_HISTORY_DAYS)
    if day is not None:
        first = max(first, datetime.combine(day, datetime.min.time(), tzinfo=BEIJING))
        last = min(last, datetime.combine(day, datetime.min.time(), tzinfo=BEIJING) + timedelta(days=1))
    return dict(owner=store.owner_id or "", start=first.astimezone(timezone.utc).isoformat(),
                stop=last.astimezone(timezone.utc).isoformat(), first=first.date().isoformat(),
                last=last.date().isoformat())


# 历史记录可能没有批次号，按独立运行处理，不能把同一天的旧任务合并。
# started_at 统一以 UTC 写入，截去微秒，避免 SQLite 把午夜前最后一毫秒进位。
_RUNS = """
    SELECT r.*,date(substr(r.started_at,1,19),'+8 hours') AS day,
           COALESCE(NULLIF(r.batch_id,''), r.id) AS batch
    FROM runs r WHERE r.owner_id=:owner AND r.started_at>=:start AND r.started_at<:stop
"""


def week(store):
    """只统计有证据的日期。通知失败不改变签到结果，最近的补签覆盖同角色的旧结果。"""
    args = _window(store)
    with store._connection() as db:
        db.execute("BEGIN")
        rows = db.execute(f"""
            WITH scoped AS ({_RUNS}), ranked AS (
                SELECT *, row_number() OVER (
                  PARTITION BY day,task_id,credential_id,account_id ORDER BY started_at DESC,id DESC
                ) AS pos, first_value(batch) OVER (
                  PARTITION BY day,task_id,credential_id ORDER BY started_at DESC,id DESC
                ) AS last_batch FROM scoped
            )
            SELECT day,task_id,status,count(*) AS n
            FROM ranked WHERE pos=1 AND (account_id<>'' OR last_batch=batch)
            GROUP BY day,task_id,status
        """, args).fetchall()
        plans = db.execute("""
            SELECT day,task_id,status FROM scheduled_runs
            WHERE user_id=:owner AND day>=:first AND day<:last
        """, args).fetchall() if store.owner_id else []
    groups = {}
    for day, task, status, n in rows:
        groups.setdefault((day, task), set()).add(status)
    for day, task, status in plans:
        states = groups.setdefault((day, task), set())
        # 漏跑和中断是定时记录，不能仅凭一条手动成功就判定整项自动任务成功。
        if not states or status in {"running", "missed", "interrupted"}:
            states.add(status)
    days = {}
    for (day, _), states in groups.items():
        days.setdefault(day, set()).update(states)
    return {day: ("running" if "running" in states else
                  "failed" if states & {"failed", "partial", "missed", "interrupted"} else
                  "success" if states == {"success"} else "skipped") for day, states in days.items()}


def batches(store, *, day=None, credential_id=None, task_id=None, failed_only=False, offset=0, limit=20):
    args = dict(_window(store, day), credential=credential_id, task=task_id,
                failed=failed_only, offset=offset, limit=limit)
    with store._connection() as db:
        rows = db.execute(f"""
            WITH scoped AS ({_RUNS} AND (:credential IS NULL OR r.credential_id=:credential)
                               AND (:task IS NULL OR r.task_id=:task)),
            ordered AS (
                SELECT *,row_number() OVER (PARTITION BY day,task_id,batch
                  ORDER BY (status IN ('failed','interrupted')) DESC, started_at DESC, id DESC) AS pos
                FROM scoped
            )
            SELECT day,task_id,batch,MIN(started_at) AS started_at,
                MAX(CASE WHEN pos=1 THEN id END) AS run_id,
                MAX(CASE WHEN pos=1 THEN credential_id END) AS credential_id,
                MAX(CASE WHEN pos=1 THEN credential_name END) AS credential_name,
                MAX(CASE WHEN pos=1 AND status IN ('failed','interrupted') THEN summary END) AS problem,
                MAX(CASE WHEN pos=1 THEN account_id END) AS account_id,
                COUNT(*) AS total, SUM(status='success') AS done, SUM(status='running') AS running,
                SUM(status IN ('failed','interrupted')) AS errors, SUM(status='skipped') AS skipped
            FROM ordered GROUP BY day,task_id,batch
            HAVING NOT :failed OR errors>0
            ORDER BY started_at DESC,run_id DESC LIMIT :limit OFFSET :offset
        """, args).fetchall()
    return [dict(row) for row in rows]


def batch_detail(store, run_id, credential_id=None):
    """用当前用户拥有的一条运行定位整批；明细仅在点击后读取。"""
    args = dict(_window(store), run=run_id, credential=credential_id)
    with store._connection() as db:
        rows = db.execute(f"""
            WITH scoped AS ({_RUNS} AND (:credential IS NULL OR r.credential_id=:credential)),
                 anchor AS (SELECT day,task_id,batch FROM scoped WHERE id=:run)
            SELECT s.id AS run_id,s.task_id,s.started_at,s.account_id,s.credential_id,
                   COALESCE(c.name,s.credential_name) AS credential_name,s.status,s.summary,
                   i.id AS item_id,i.game,i.role_uid,i.reward,i.message,i.status AS item_status
            FROM scoped s JOIN anchor a ON a.day=s.day AND a.task_id=s.task_id AND a.batch=s.batch
            LEFT JOIN credentials c ON c.id=s.credential_id AND c.owner_id=s.owner_id
            LEFT JOIN run_items i ON i.run_id=s.id
            ORDER BY (s.status IN ('failed','interrupted')) DESC,s.started_at,s.id,i.id
        """, args).fetchall()
    runs = {}
    for row in rows:
        if row["run_id"] not in runs:
            run = {key: row[key] for key in ("run_id", "task_id", "started_at", "account_id",
                                             "credential_id", "credential_name", "status", "summary")}
            runs[row["run_id"]] = dict(run, items=[])
        if row["item_id"] is not None:
            runs[row["run_id"]]["items"].append(dict(
                status=row["item_status"], game=row["game"], role_uid=row["role_uid"],
                message=row["message"], reward=row["reward"]))
    if not runs:
        raise KeyError(run_id)
    return list(runs.values())
