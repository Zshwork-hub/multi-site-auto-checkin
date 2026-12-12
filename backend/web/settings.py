"""多人模式的任务、开放范围和个人通知接口。"""

from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr

from backend.core.settings import BEIJING, PlatformSettings
from backend.core.users import User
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
    sent, _ = push_message("收到这条消息即表示微信通知可用。", title="签到台测试",
                           token=settings.notification_token(token))
    if not sent:
        raise HTTPException(502, "PushPlus 未接受请求，请检查推送码和实名状态")
    return {"message": "测试已提交，请到微信确认是否收到"}
