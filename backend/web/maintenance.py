"""管理员专用的维护入口。仅传回状态和必要的计数，不提供文件下载。"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr

from backend.core.recovery import RecoveryError
from .auth import COOKIE_NAME, admin_user, limit_auth

router = APIRouter(prefix="/api/admin/maintenance", dependencies=[Depends(admin_user)])


class RestoreForm(BaseModel, extra="forbid"):
    snapshot: str = Field(pattern="^[0-9a-f]{32}$")
    confirmation: str = Field(max_length=40)
    current_password: SecretStr = Field(min_length=1, max_length=128)


@router.get("")
def status(request: Request):
    return request.app.state.maintenance.status_info()


@router.post("/version")
def check(request: Request):
    return request.app.state.maintenance.check_release()


@router.post("/backups")
def take(request: Request, admin=Depends(admin_user)):
    maintenance = request.app.state.maintenance
    maintenance.backup(admin.id)
    return maintenance.status_info()


@router.post("/backups/{sid}/verify")
def verify(sid: str, request: Request):
    if len(sid) != 32:
        raise HTTPException(404, "找不到备份")
    try:
        return request.app.state.maintenance.vault.verify(sid)
    except (OSError, sqlite3.Error):
        raise RecoveryError("备份不可用，请检查完整性和磁盘空间") from None


@router.post("/restore", dependencies=[Depends(limit_auth)])
def restore(form: RestoreForm, request: Request, admin=Depends(admin_user)):
    if form.confirmation != "恢复配置和记录":
        raise HTTPException(400, "请核对恢复范围并输入确认文字")
    state = request.app.state
    try:
        digest = state.users.verify_current(admin, form.current_password.get_secret_value())
        with state.maintenance.recovery_window(), state.daily.recovery_window():
            added = state.maintenance.vault.restore_settings(
                form.snapshot, admin, digest, request.cookies.get(COOKIE_NAME, ""))
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except (ValueError, OSError, sqlite3.Error):
        raise RecoveryError("未恢复。请确认备份版本兼容、没有进行中的任务，再重试。") from None
    return {"restored_runs": added}
