"""签到台只读统计：北京时间自然日、整批分页、按用户隔离。"""
from datetime import datetime, timedelta, timezone
import json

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


def _older_scope(bindings, module, day):
    # 升级前没有当天清单。只核对当日已存在的绑定与角色，后来新增的角色不参与。
    result = {}
    for cid, created, aid, discovered in bindings.get(module, ()):
        if created <= day:
            result.setdefault(cid, [])
            if aid and discovered <= day:
                result[cid].append(aid)
    return result


def _completed_status(rows, plan, targets):
    """区分原计划与最终结果。漏跑可以补齐，通知不改变签到状态。"""
    if plan == "running":
        return "running"
    if not rows:
        return plan
    statuses = {row["status"] for row in rows}
    if "running" in statuses:
        return "running"
    if statuses & {"failed", "partial", "interrupted"}:
        return "failed"
    if "success" not in statuses:
        return "skipped"
    if statuses != {"success"}:
        return "partial"
    completed = {(r["credential_id"], r["account_id"]) for r in rows if r["account_id"]}
    if targets:
        successful_bindings = {cid for cid, _ in completed}
        for cid, accounts in targets.items():
            if cid not in successful_bindings or any((cid, aid) not in completed for aid in accounts):
                return "partial"
    elif plan in {"failed", "interrupted", "missed", "partial"}:
        # 旧库连角色范围都无法还原时，不能仅凭一条手动记录覆盖定时异常。
        return "partial"
    return "success"


def week(store):
    """七天内每个角色只看最后一次执行。整批发现错误不能被同批的单个成功抵消。"""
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
            SELECT day,task_id,credential_id,account_id,status
            FROM ranked WHERE pos=1 AND (account_id<>'' OR last_batch=batch)
        """, args).fetchall()
        plans = {(r[0], r[1]): r[2] for r in db.execute("""
            SELECT day,task_id,status FROM scheduled_runs
            WHERE user_id=:owner AND day>=:first AND day<:last
        """, args)} if store.owner_id else {}
        snapshots = {(day, module): json.loads(payload) for day, module, payload in db.execute("""
            SELECT day,module_id,targets FROM activity_rosters
            WHERE owner_id=:owner AND day>=:first AND day<:last
        """, args)}
        bindings = {}
        modules = {}
        for module, cid, created, aid, discovered in db.execute("""
            SELECT c.module_id,c.id,date(substr(c.created_at,1,19),'+8 hours'),
                   a.id,date(substr(a.created_at,1,19),'+8 hours')
            FROM credentials c LEFT JOIN accounts a ON c.id=a.credential_id AND a.status='active'
            WHERE c.status='active' AND c.owner_id=:owner
        """, args):
            modules[cid] = module
            bindings.setdefault(module, []).append((cid, created, aid, discovered))
    grouped = {}
    for row in rows:
        grouped.setdefault((row["day"], row["task_id"]), []).append(row)
    days = {}
    for day, task in grouped.keys() | plans.keys():
        items = grouped.get((day, task), [])
        module = next((modules[r["credential_id"]] for r in items if r["credential_id"] in modules),
                      task.split(".", 1)[0])
        targets = snapshots.get((day, module))
        if targets is None:
            targets = _older_scope(bindings, module, day)
        final = _completed_status(items, plans.get((day, task)), targets)
        days.setdefault(day, set()).add(final)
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
