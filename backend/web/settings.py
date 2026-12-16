"""多人模式的任务、开放范围和个人通知接口。"""

from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr

from backend.core.settings import BEIJING, PlatformSettings
from backend.core.users import User
from backend.core import protection as guard
from signers.base import push_message

from .auth import admin_user, current_user


router = APIRouter()


class AudienceInput(BaseModel):
    audience: Literal["all", "admin", "paused"]


class ScheduleInput(BaseModel):
    time: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    enabled: bool


class TaskInput(BaseModel):
    enabled: bool


class NotificationInput(BaseModel):
    mode: Literal["failure", "always", "off"]
    token: Optional[SecretStr] = Field(default=None, max_length=256)


def settings_store(request: Request) -> PlatformSettings:
    return request.app.state.settings


class ModuleLimits(BaseModel):
    audience: Literal["all", "admin", "paused", "existing", "selected"]
    quota: guard.Quota


class Permission(BaseModel):
    access: Literal["default", "allow", "deny"]


@router.get("/api/admin/protection")
def overview(request: Request, admin: User = Depends(admin_user), settings=Depends(settings_store)):
    daily = request.app.state.daily
    with daily.lock:
        active, queued = len(daily.active), len(daily.queued)
    modules = settings.catalog(admin)
    with settings.store._connection() as db:
        stats = dict(db.execute("""SELECT status,COUNT(*) FROM scheduled_runs
            WHERE day=? GROUP BY status""", (datetime.now(BEIJING).date().isoformat(),)))
        issues = db.execute("""
            SELECT s.user_id, u.username, s.task_id, s.status, s.notification_status
            FROM scheduled_runs s JOIN platform_users u ON s.user_id = u.id
            WHERE s.day=? AND (s.status IN ('failed','missed','interrupted','partial')
                               OR s.notification_status='failed')
            ORDER BY s.started_at DESC LIMIT 50
        """, (datetime.now(BEIJING).date().isoformat(),)).fetchall()
        return {
            "issues": [dict(issue) for issue in issues],
            "results": stats,
            "policy": guard.config(db), "users": db.execute("SELECT COUNT(*) FROM platform_users").fetchone()[0],
            "today": guard.count(db, "registrations"), "failures": guard.count(db, "failures"),
            "active": active, "queued": queued, "protected": bool(guard.count(db, "pause")),
            "registration_protected": bool(guard.count(db, "registration_pause")),
            "events": [dict(r) for r in db.execute("SELECT at,message FROM guard_events ORDER BY id DESC LIMIT 10")],
            "modules": [dict(id=m["module_id"], name=m["display_name"], audience=m["audience"],
                             quota=guard.config(db, m["module_id"]), usage=guard.usage(db, m["module_id"]))
                        for m in modules],
        }


@router.put("/api/admin/protection", dependencies=[Depends(admin_user)])
def change_policy(payload: guard.Policy, settings=Depends(settings_store)):
    with settings.store._connection() as db:
        guard.save(db, payload)
    return {"status": "ok"}


@router.put("/api/admin/limits/{module}", dependencies=[Depends(admin_user)])
def limits(module: str, payload: ModuleLimits, settings=Depends(settings_store)):
    with settings.store._connection() as db:
        if not db.execute("UPDATE module_audience SET audience=? WHERE module_id=?",
                          (payload.audience, module)).rowcount:
            raise HTTPException(404, "模块不存在")
        guard.save(db, payload.quota, module)
    return {"status": "ok"}


@router.get("/api/admin/limits/{module}/members", dependencies=[Depends(admin_user)])
def members(module: str, settings=Depends(settings_store)):
    with settings.store._connection() as db:
        return [dict(r) for r in db.execute("""SELECT u.id,u.username,a.allowed,COUNT(c.id) AS bindings
            FROM platform_users u LEFT JOIN module_access a ON a.owner=u.id AND a.module=?
            LEFT JOIN credentials c ON c.owner_id=u.id AND c.module_id=?
            WHERE u.role='user' GROUP BY u.id ORDER BY bindings DESC,u.username""", (module, module))]


@router.put("/api/admin/limits/{module}/members/{owner}", dependencies=[Depends(admin_user)])
def permission(module: str, owner: str, payload: Permission, settings=Depends(settings_store)):
    with settings.store._connection() as db:
        if not db.execute("""SELECT 1 FROM platform_users, module_audience
                WHERE id=? AND role='user' AND module_id=?""", (owner, module)).fetchone():
            raise HTTPException(404, "找不到用户或模块")
        if payload.access == "default":
            db.execute("DELETE FROM module_access WHERE module=? AND owner=?", (module, owner))
        else:
            db.execute("INSERT OR REPLACE INTO module_access VALUES(?,?,?)", (module, owner, payload.access == "allow"))
    return {"status": "ok"}


@router.get("/api/catalog")
def catalog(request: Request, user: User = Depends(current_user), settings: PlatformSettings = Depends(settings_store)):
    return [{**module, "qr_login": module["module_id"] in request.app.state.qr_modules,
             "web_login": module["module_id"] == "mihoyo" and request.app.state.mihoyo_web_login}
            for module in settings.catalog(user)]


@router.get("/api/personal/scheduled-today")
def scheduled_today(user: User = Depends(current_user), settings: PlatformSettings = Depends(settings_store)):
    return settings.scheduled_for_day(user.id, datetime.now(BEIJING).date().isoformat())


@router.get("/api/personal/schedule-issues")
def schedule_issues(user: User = Depends(current_user), settings: PlatformSettings = Depends(settings_store)):
    return settings.recent_schedule_issues(user.id, limit=100)


@router.put("/api/admin/modules/{module_id}", dependencies=[Depends(admin_user)])
def set_module(module_id: str, payload: AudienceInput, settings: PlatformSettings = Depends(settings_store)):
    try:
        settings.set_audience(module_id, payload.audience)
    except KeyError:
        raise HTTPException(404, "找不到这个模块") from None
    return {"status": "ok"}


@router.put("/api/admin/schedules/{task_id}", dependencies=[Depends(admin_user)])
def set_schedule(task_id: str, payload: ScheduleInput, settings: PlatformSettings = Depends(settings_store)):
    try:
        settings.set_schedule(task_id, payload.time, payload.enabled)
    except KeyError:
        raise HTTPException(404, "找不到这个任务") from None
    return {"status": "ok"}


@router.put("/api/personal/tasks/{task_id}")
def set_task(task_id: str, payload: TaskInput, user: User = Depends(current_user),
             settings: PlatformSettings = Depends(settings_store)):
    try:
        settings.task_for(user, task_id)
    except KeyError:
        raise HTTPException(404, "找不到可用的任务") from None
    settings.set_personal_task(user.id, task_id, payload.enabled)
    return {"status": "ok"}


@router.get("/api/personal/notification")
def notification(user: User = Depends(current_user), settings: PlatformSettings = Depends(settings_store)):
    mode, token = settings.notification(user.id)
    return {"mode": mode, "configured": token is not None}


@router.put("/api/personal/notification")
def save_notification(payload: NotificationInput, user: User = Depends(current_user),
                      settings: PlatformSettings = Depends(settings_store)):
    settings.save_notification(user.id, payload.mode, payload.token.get_secret_value().strip() if payload.token else None)
    return notification(user, settings)


@router.delete("/api/personal/notification")
def remove_notification(user: User = Depends(current_user), settings: PlatformSettings = Depends(settings_store)):
    settings.remove_notification(user.id)
    return notification(user, settings)


@router.post("/api/personal/notification/test")
def test_notification(user: User = Depends(current_user), settings: PlatformSettings = Depends(settings_store)):
    _, token = settings.notification(user.id)
    if token is None:
        raise HTTPException(400, "请先保存自己的 PushPlus 推送码")
    if not settings.claim_notification_test(user.id):
        raise HTTPException(429, "请间隔一分钟再发送测试")
    guard.cooldown(settings.store, "push:" + user.id, 3600, 5)
    sent, _ = push_message("收到这条消息即表示微信通知可用。", title="签到台测试",
                           token=settings.notification_token(token))
    if not sent:
        raise HTTPException(502, "PushPlus 未接受请求，请检查推送码和实名状态")
    return {"message": "测试已提交，请到微信确认是否收到"}
