"""复用管理台与个人记录的只读投影，默认不加载历史明细。"""
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Request
from backend.core.storage import BEIJING, run_history_start
from .auth import admin_user, current_user

router = APIRouter()


def start():
    return run_history_start(datetime.now(BEIJING))


def notifications(store, user_id, offset, failed):
    with store._connection() as db:
        rows = db.execute("""
            SELECT q.task_id,q.day,q.result,q.updated,q.state,q.attempts,u.username,q.user_id,
               CASE WHEN q.state='retry' THEN q.available END AS retry_at
            FROM delivery_queue q JOIN platform_users u ON u.id=q.user_id
            WHERE q.day>=? AND (? IS NULL OR q.user_id=?)
            AND (?=0 OR q.state IN ('failed','retry'))
            ORDER BY q.id DESC LIMIT 21 OFFSET ?
        """, (start().date().isoformat(), user_id, user_id, failed, offset)).fetchall()
    return [dict(r) for r in rows]


@router.get("/api/personal/notifications")
def own_notifications(request: Request, offset: int = Query(0, ge=0), failed: bool = False,
                      user=Depends(current_user)):
    return notifications(request.app.state.users.store, user.id, offset, failed)


@router.get("/api/admin/notifications", dependencies=[Depends(admin_user)])
def all_notifications(request: Request, offset: int = Query(0, ge=0), failed: bool = False,
                      owner: str | None = Query(None, max_length=64)):
    return notifications(request.app.state.users.store, owner, offset, failed)


@router.get("/api/admin/actions", dependencies=[Depends(admin_user)])
def actions(request: Request, offset: int = Query(0, ge=0)):
    with request.app.state.users.store._connection() as db:
        rows = db.execute("""
            SELECT u.username,a.action,a.target,a.created
            FROM admin_actions a LEFT JOIN platform_users u ON u.id=a.actor
            WHERE a.created>=? ORDER BY a.id DESC LIMIT 21 OFFSET ?
        """, (int(start().timestamp()), offset)).fetchall()
    return [dict(r) for r in rows]


@router.get("/api/personal/welcome")
def welcome(request: Request, user=Depends(current_user)):
    with request.app.state.users.store._connection() as db:
        dismissed = db.execute("SELECT 1 FROM onboarding WHERE user_id=?", (user.id,)).fetchone()
        push = db.execute("SELECT 1 FROM personal_notifications WHERE user_id=? AND token IS NOT NULL AND mode!='off'",
                          (user.id,)).fetchone()
    return {"dismissed": bool(dismissed), "push": bool(push)}


@router.post("/api/personal/welcome/dismiss")
def dismiss(request: Request, user=Depends(current_user)):
    with request.app.state.users.store._connection() as db:
        db.execute("INSERT OR REPLACE INTO onboarding VALUES(?,1)", (user.id,))
    return {"dismissed": True}


def overview_details(db, daily, modules):
    now = datetime.now(BEIJING)
    day = now.date().isoformat()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    since = midnight.astimezone(timezone.utc).isoformat()
    plan = {}
    for module in modules:
        for task in module["tasks"]:
            task_id = task["task_id"]
            latest = db.execute("SELECT planned_at,status FROM scheduled_runs WHERE task_id=? "
                                "ORDER BY planned_at DESC LIMIT 1", (task_id,)).fetchone()
            next_at = daily.settings.last_plan(task, now) + timedelta(days=1)
            counts = dict(db.execute("SELECT status,COUNT(*) FROM scheduled_runs WHERE task_id=? AND day=? "
                                     "GROUP BY status", (task_id, day)))
            plan[task_id] = {"last": dict(latest) if latest else None, "today": counts,
                             "next": next_at if task["scheduled"] and module["audience"] != "paused" else None}

    # 工作台只看仍需处理的异常；历史失败保留在原记录中。
    issues = []
    rows = db.execute("""
        SELECT s.user_id,u.username,s.task_id,s.status,s.notification_status,s.started_at,s.planned_at,
               q.state AS delivery_state
        FROM scheduled_runs s JOIN platform_users u ON u.id=s.user_id
        LEFT JOIN delivery_queue q ON (q.user_id,q.task_id,q.day)=(s.user_id,s.task_id,s.day)
        WHERE s.day=? AND (s.status IN ('failed','missed','interrupted','partial') OR s.notification_status='failed')
        ORDER BY s.started_at DESC
    """, (day,)).fetchall()
    for r in rows:
        if r["status"] != "success":
            module = r["task_id"].split(".",1)[0]
            coverage = db.execute("""
                SELECT COUNT(*) AS bound, SUM(CASE WHEN a.id IS NULL OR NOT EXISTS (
                  SELECT 1 FROM runs v WHERE v.account_id=a.id AND v.owner_id=c.owner_id AND v.task_id=?
                    AND v.started_at>=? AND v.status='success') THEN 1 ELSE 0 END) AS missing
                FROM credentials c LEFT JOIN accounts a ON a.credential_id=c.id AND a.status='active'
                WHERE c.owner_id=? AND c.module_id=? AND c.status='active'
            """, (r["task_id"], since, r["user_id"], module)).fetchone()
            if not coverage["bound"] or coverage["missing"]:
                issues.append(dict(r, kind="schedule"))
        if r["notification_status"] == "failed":
            issues.append(dict(r, kind="retry" if r["delivery_state"] in {"retry","sending"} else "notification"))
    for row in db.execute("""
        WITH recent AS (
          SELECT owner_id,task_id,credential_id,summary,status,account_id,batch_id,started_at,
                 ROW_NUMBER() OVER (PARTITION BY owner_id,task_id,credential_id,account_id
                                    ORDER BY started_at DESC,id DESC) AS pos
          FROM runs WHERE started_at>=?
        )
        SELECT DISTINCT u.id AS user_id,u.username,r.task_id,r.credential_id,c.name AS binding,
               CASE WHEN r.summary LIKE '%超时%' THEN '请求超时'
                    WHEN r.status='interrupted' THEN '执行中断'
                    WHEN r.account_id='' THEN '账号查询失败'
                    ELSE '签到失败' END AS reason,
               CASE WHEN json_valid(a.metadata_json) THEN json_extract(a.metadata_json,'$.game_name') END AS game,
               CASE WHEN json_valid(a.metadata_json) THEN json_extract(a.metadata_json,'$.region_name') END AS region,
               r.status,CASE WHEN r.summary LIKE '%登录已失效%' OR r.summary LIKE '%更新登录%'
                             THEN 'login' ELSE 'run' END AS kind
        FROM recent r JOIN platform_users u ON u.id=r.owner_id
        JOIN credentials c ON c.id=r.credential_id AND c.status='active'
        LEFT JOIN accounts a ON a.id=r.account_id AND a.credential_id=r.credential_id
        WHERE r.pos=1 AND r.status IN ('failed','interrupted')
        AND NOT EXISTS (SELECT 1 FROM recent n WHERE n.credential_id=r.credential_id AND n.task_id=r.task_id
            AND n.started_at>r.started_at AND n.batch_id<>r.batch_id AND
            (r.account_id='' OR n.account_id=r.account_id))
    """, (since,)):
        issues = [issue for issue in issues if not (issue["kind"] == "schedule" and
                  issue["user_id"] == row["user_id"] and issue["task_id"] == row["task_id"])]
        issues.append(dict(row))
    store = daily.users.store
    return {
        "issues": issues, "plans": plan, "checked": daily.last_checked, "scheduler_state": daily.scheduler_health(),
        "pruned": store.last_pruned, "db_bytes": store.database_path.stat().st_size,
        "run_count": db.execute("SELECT COUNT(*) FROM runs WHERE started_at>=?",
                                (start().astimezone(timezone.utc).isoformat(),)).fetchone()[0],
        "pending_push": db.execute("SELECT COUNT(*) FROM delivery_queue WHERE state IN ('pending','sending','retry')").fetchone()[0],
    }
