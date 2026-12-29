"""提供本地签到管理台和 HTTP API。"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from contextlib import asynccontextmanager, suppress
from datetime import date, datetime, timezone
from html import escape
from pathlib import Path
from threading import Lock
from typing import Any, Literal, Optional, Union

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr

from backend.core.executor import TaskExecutor
from backend.core.plugin import CredentialRejected, PartialDiscovery
from backend.core.storage import CredentialChanged, SQLitePlatformStore
from backend.core.users import AuthenticationBusy, UserStore
from backend.core.daily import DailyTasks, MakeupChanged, TaskBusy
from backend.core import activity, protection as guard
from backend.core.maintenance import Maintenance, VERSION
from backend.core.recovery import RecoveryError
from .maintenance import router as maintenance_router
from backend.core.settings import BEIJING, PlatformSettings
from backend.modules.registry import build_registry
from backend.modules.mihoyo.qr_login import MiHoYoQRLoginService, QRLoginError
from backend.modules.mihoyo.web_login import MiHoYoWebLogin, WebLoginError
from .auth import current_user, owned_store, router as auth_router
from .settings import router as settings_router
from .operations import router as operations_router


STATIC_DIR = Path(__file__).with_name("static")
LOGGER = logging.getLogger(__name__)


async def maintain_history(store):
    while True:
        await asyncio.sleep(3600)
        try:
            await asyncio.to_thread(store.prune_runs)
        except (OSError, sqlite3.Error):
            LOGGER.exception("定期清理签到记录失败")


class BindingInput(BaseModel):
    name: str = Field(default="", max_length=80)
    cookie: Optional[SecretStr] = Field(default=None, max_length=16400)
    email: str = Field(default="", max_length=254)
    password: Optional[SecretStr] = Field(default=None, max_length=256)


class QRLoginInput(BaseModel):
    name: str = Field(default="", max_length=80)
    credential_id: str = Field(default="", max_length=64)


class MiHoYoLoginInput(QRLoginInput):
    method: Literal["sms", "password"]
    account: str = Field(min_length=1, max_length=254)
    password: SecretStr = Field(default=SecretStr(""), max_length=256)


class MiHoYoLoginCompletion(BaseModel):
    password: SecretStr = Field(default=SecretStr(""), max_length=256)
    code: SecretStr = Field(default=SecretStr(""), max_length=8)
    verification: Any = None


class BindingSettings(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    enabled: bool
    expected_name: str | None = None
    expected_enabled: bool | None = None


class MakeupSelection(BaseModel, extra="forbid"):
    day: date
    roles: list[str] = Field(min_length=1, max_length=1000)


class BindingOrder(BaseModel, extra="forbid"):
    module_id: str = Field(min_length=1, max_length=80)
    expected: list[str] = Field(min_length=1, max_length=500)
    order: list[str] = Field(min_length=1, max_length=500)


def create_app(
    qr_services: dict[str, Any] | None = None,
    store: SQLitePlatformStore | None = None,
    executor: TaskExecutor | None = None,
    *,
    multiuser: bool | None = None,
    mihoyo_login: MiHoYoWebLogin | None = None,
) -> FastAPI:
    services = dict(qr_services or {})
    if store is None and executor is not None:
        store = executor.store
    if qr_services is None and store is None:
        master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
        if not master_key:
            raise RuntimeError("请设置 PLATFORM_MASTER_KEY")
        database = os.getenv("PLATFORM_DATABASE", "data/platform.db")
        store = SQLitePlatformStore(database, master_key)
    if qr_services is None and store is not None:
        services["mihoyo"] = MiHoYoQRLoginService(store)
    if executor is None and store is not None:
        executor = TaskExecutor(store, build_registry())
    if mihoyo_login is None and store is not None:
        mihoyo_login = MiHoYoWebLogin()
    if multiuser is None:
        multiuser = os.getenv("PLATFORM_MULTIUSER") == "1"
    users = UserStore(store) if store is not None else None
    if multiuser and (users is None or not users.initialized()):
        raise RuntimeError("请先运行 python -m backend.init_admin 初始化平台管理员")
    if not multiuser and users is not None and users.initialized():
        raise RuntimeError("此数据库已启用用户登录，请设置 PLATFORM_MULTIUSER=1")
    public_host = os.getenv("PLATFORM_PUBLIC_HOST", "").strip()
    local_hosts = ["localhost", "127.0.0.1"]
    allowed_hosts = [public_host] if public_host else local_hosts
    if public_host and os.getenv("PLATFORM_LOCAL_TUNNEL") == "1":
        allowed_hosts += local_hosts
    if public_host and not multiuser:
        raise RuntimeError("公网部署需要多人模式")
    settings = PlatformSettings(store, executor.registry) if multiuser and executor else None
    daily = DailyTasks(users, settings) if settings is not None else None
    operations = Maintenance(store) if daily else None
    scheduled = bool(daily and os.getenv("PLATFORM_SCHEDULER") == "1")

    @asynccontextmanager
    async def lifespan(_app):
        if daily:
            settings.mark_interrupted()
        if store:
            store.prune_runs()
        maintenance = asyncio.create_task(maintain_history(store)) if store else None
        backups = asyncio.create_task(operations.auto_backup()) if operations else None
        if scheduled:
            daily.start()
        try:
            yield
        finally:
            for worker in (maintenance, backups):
                if worker:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
            if daily:
                daily.shutdown()

    app = FastAPI(title="个人签到平台", version=VERSION.removeprefix("checkin-v"), lifespan=lifespan,
                  docs_url=None if public_host else "/docs", redoc_url=None if public_host else "/redoc",
                  openapi_url=None if public_host else "/openapi.json")
    app.state.users = users
    app.state.settings = settings
    app.state.daily = daily
    app.state.maintenance = operations
    app.state.qr_modules = frozenset(services)
    app.state.mihoyo_web_login = mihoyo_login is not None
    if multiuser:
        app.include_router(auth_router)
        app.include_router(settings_router)
        app.include_router(operations_router)
        app.include_router(maintenance_router)
    qr_lock = Lock()
    execution_lock = Lock()

    def clear_pending_logins(user_id: str):
        # 已提交的删除不因第三方登录服务清理失败而被报告成失败。
        with qr_lock:
            for service in (*services.values(), mihoyo_login):
                cancel = getattr(service, "cancel_owner", None)
                if cancel:
                    try:
                        cancel(user_id)
                    except Exception as exc:
                        logging.getLogger(__name__).warning("清理待确认登录失败：%s", type(exc).__name__)

    app.state.clear_pending_logins = clear_pending_logins

    app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")

    @app.middleware("http")
    async def protect_local_api(request: Request, call_next):
        is_api = request.url.path.startswith("/api/")
        if is_api and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            length = request.headers.get("content-length", "")
            if request.headers.get("transfer-encoding") or (length and (
                    len(length) > 6 or not length.isdecimal() or int(length) > 65536)):
                return JSONResponse({"detail": "请检查请求大小"}, status_code=413)
        if (public_host and request.url.hostname not in local_hosts
                and request.url.scheme != "https" and request.url.path != "/health"):
            return JSONResponse({"detail": "请使用 HTTPS 地址"}, status_code=400)
        if is_api:
            origin = request.headers.get("origin")
            expected_origin = f"{request.url.scheme}://{request.url.netloc}"
            if (origin and origin != expected_origin) or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "请在管理台页面内操作"}, status_code=403)
            if multiuser and request.method not in {"GET", "HEAD", "OPTIONS"} and origin != expected_origin:
                return JSONResponse({"detail": "请在签到台页面内操作"}, status_code=403)
        writing = operations and is_api and request.method not in {"GET", "HEAD", "OPTIONS"}
        if writing:
            with operations.lock:
                if operations.recovering:
                    return JSONResponse({"detail": "正在恢复数据，请稍后重试"}, status_code=409)
                operations.writers += 1
        try:
            response = await call_next(request)
        finally:
            if writing:
                with operations.lock:
                    operations.writers -= 1
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        html = response.headers.get("content-type", "").startswith("text/html")
        if is_api or html:
            response.headers["Cache-Control"] = "no-store"
        if html:
            response.headers.setdefault("Content-Security-Policy", (
                "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                "base-uri 'none'; object-src 'none'; form-action 'self'"
            ))
            response.headers["X-Frame-Options"] = (
                "SAMEORIGIN" if request.url.path == "/mihoyo-verification" else "DENY"
            )
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return JSONResponse({"detail": "输入格式不正确"}, status_code=422)

    @app.exception_handler(AuthenticationBusy)
    async def authentication_busy(_request: Request, _error: AuthenticationBusy):
        return JSONResponse({"detail": "登录服务繁忙，请稍后重试"}, status_code=503)

    @app.exception_handler(RecoveryError)
    async def recovery_error(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(guard.Limited)
    async def limit_error(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=429)

    def check_new(module_id, current, replace_id=None):
        if multiuser and not replace_id:
            with store._connection() as db:
                guard.check_binding(db, module_id, current.owner_id)

    icp = os.getenv("PLATFORM_ICP_NUMBER", "").strip()
    footer = (
        '<footer class="frame filing"><a href="https://beian.miit.gov.cn/" '
        f'target="_blank" rel="noopener noreferrer">{escape(icp)}</a></footer>'
    ) if icp else ""
    dashboard_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8").replace("<!-- ICP -->", footer)

    @app.get("/", include_in_schema=False)
    def dashboard() -> HTMLResponse:
        return HTMLResponse(dashboard_html)

    @app.get("/mihoyo-verification", include_in_schema=False)
    def verification_frame() -> FileResponse:
        geetest = "https://*.geetest.com https://*.geetest.cn https://*.geevisit.com https://*.geecdn.com"
        return FileResponse(STATIC_DIR / "mihoyo-verification.html", headers={
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'self' {geetest}; connect-src {geetest}; frame-src {geetest}; "
                f"img-src data: {geetest}; style-src 'unsafe-inline' {geetest}; "
                "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
            ),
            "Referrer-Policy": "no-referrer",
        })

    def local_store() -> SQLitePlatformStore:
        if store is None:
            raise HTTPException(status_code=503, detail="存储未初始化")
        return store

    storage_dependency = Depends(owned_store if multiuser else local_store)
    viewer_dependency = Depends(current_user if multiuser else lambda: None)

    def scoped_executor(current: SQLitePlatformStore) -> TaskExecutor:
        if executor is None:
            raise HTTPException(status_code=503, detail="执行器未初始化")
        return executor if current is store else TaskExecutor(current, executor.registry)

    def validated_cookie(payload: BindingInput) -> str:
        cookie = payload.cookie.get_secret_value().strip().removeprefix("Cookie:").strip() if payload.cookie else ""
        if (
            not cookie or "=" not in cookie or len(cookie) > 16384
            or any(not 32 <= ord(character) <= 126 for character in cookie)
        ):
            raise HTTPException(status_code=422, detail="请粘贴完整的单行 Cookie")
        return cookie

    def available_module(module_id, user):
        if executor is None:
            raise HTTPException(503, "执行器未初始化")
        try:
            if settings:
                return settings.module_for(user, module_id)
            manifest = executor.registry.get(module_id).get_manifest()
            return {"credential_types": manifest.credential_types, "display_name": manifest.display_name}
        except KeyError:
            raise HTTPException(404, "该签到模块暂未开放") from None

    def save_binding(current, module_id, payload, user, credential_id=None):
        module = available_module(module_id, user)
        if multiuser:
            guard.cooldown(store, "binding:" + user.id, 60, 10)
        name = payload.name.strip() or module["display_name"] + "账号"
        if payload.password is not None:
            if "password" not in module["credential_types"] or not payload.email.strip() or not payload.password.get_secret_value():
                raise HTTPException(422, "请填写站点账号和密码")
            args = (module_id, payload.email, payload.password.get_secret_value())
            if credential_id:
                current.replace_password(credential_id, *args)
                return credential_id
            return current.save_password(module_id, name, *args[1:])
        if "manual_cookie" not in module["credential_types"]:
            raise HTTPException(422, "此站点需要账号密码登录")
        cookie = validated_cookie(payload)
        if credential_id:
            current.replace_cookie(credential_id, module_id, cookie)
            return credential_id
        return current.save_manual_cookie(module_id, name, cookie)

    @app.get("/health")
    def health():
        # 未启用调度的本机实例可以独立运行。生产环境需确认巡检成功才判定就绪。
        state = daily.scheduler_health() if daily else "stopped"
        ready = not scheduled or state == "healthy"
        return JSONResponse({"status": "ok" if ready else "degraded", "version": VERSION,
                             "scheduler": state}, status_code=200 if ready else 503,
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/platform")
    def platform_mode():
        state = daily.scheduler_health() if daily else "stopped"
        return {"login_required": multiuser, "scheduler_enabled": state != "stopped",
                "scheduler_state": state}

    @app.get("/api/modules")
    def list_modules(user=viewer_dependency) -> list[dict[str, Any]]:
        if settings:
            return settings.catalog(user)
        if executor is None:
            return []
        return [
            {
                "module_id": manifest.module_id,
                "display_name": manifest.display_name,
                "version": manifest.version,
                "credential_types": list(manifest.credential_types),
                "account_unit": manifest.account_unit,
                "qr_login": manifest.module_id in services,
                "web_login": manifest.module_id == "mihoyo" and app.state.mihoyo_web_login,
            }
            for manifest in executor.registry.list_manifests()
        ]

    @app.get("/api/tasks")
    def list_tasks(user=viewer_dependency) -> list[dict[str, Any]]:
        if settings:
            return [task for module in settings.catalog(user) for task in module["tasks"]]
        if executor is None:
            return []
        tasks: list[dict[str, Any]] = []
        for manifest in executor.registry.list_manifests():
            for task in executor.registry.get(manifest.module_id).list_tasks():
                tasks.append(
                    {
                        "task_id": task.task_id,
                        "module_id": task.module_id,
                        "name": task.name,
                        "description": task.description,
                        "default_enabled": task.default_enabled,
                    }
                )
        return tasks

    @app.get("/api/accounts")
    def list_accounts(module_id: Optional[str] = None, current=storage_dependency) -> list[dict[str, Any]]:
        return [
            {
                "account_id": account.account_id,
                "module_id": account.module_id,
                "credential_id": account.credential_id,
                "name": account.name,
                "external_uid": account.external_uid,
                "metadata": dict(account.metadata),
            }
            for account in current.list_accounts(module_id)
        ]

    @app.get("/api/credentials")
    def list_credentials(current=storage_dependency) -> list[dict[str, Any]]:
        return current.list_credentials(include_paused=True, for_display=True)

    @app.put("/api/credentials/order")
    def order_bindings(payload: BindingOrder, current=storage_dependency):
        try:
            current.reorder_credentials(payload.module_id, payload.expected, payload.order)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"status": "ok"}

    @app.patch("/api/credentials/{credential_id}")
    def configure_binding(credential_id: str, payload: BindingSettings, current=storage_dependency):
        name = payload.name.strip()
        if not name:
            raise HTTPException(422, "请填写账号备注")
        try:
            changed = current.update_binding(credential_id, name, payload.enabled,
                                             expected_name=payload.expected_name,
                                             expected_enabled=payload.expected_enabled)
        except CredentialChanged as exc:
            raise HTTPException(409, str(exc)) from None
        if not changed:
            raise HTTPException(404, "找不到该账号")
        return {"status": "ok"}

    @app.delete("/api/credentials/{credential_id}")
    def unbind(credential_id: str, current=storage_dependency):
        if not current.remove_credential(credential_id):
            raise HTTPException(404, "找不到该账号")
        return {"status": "ok"}

    @app.post("/api/modules/{module_id}/credentials", status_code=201)
    def add_cookie(module_id: str, payload: BindingInput, current=storage_dependency, user=viewer_dependency) -> dict[str, str]:
        credential_id = save_binding(current, module_id, payload, user)
        return {"credential_id": credential_id}

    @app.put("/api/modules/{module_id}/credentials/{credential_id}")
    def update_cookie(module_id: str, credential_id: str, payload: BindingInput, current=storage_dependency,
                      user=viewer_dependency) -> dict[str, str]:
        try:
            save_binding(current, module_id, payload, user, credential_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到可更新的账号") from exc
        return {"credential_id": credential_id}

    @app.post("/api/credentials/{credential_id}/sync")
    def sync_roles(credential_id: str, current=storage_dependency, user=viewer_dependency) -> dict[str, Union[int, str]]:
        runner = scoped_executor(current)
        try:
            binding = next((row for row in current.list_credentials() if row["credential_id"] == credential_id), None)
            if binding is None:
                raise KeyError(credential_id)
            available_module(binding["module_id"], user)
            if multiuser:
                guard.cooldown(store, "sync-user:" + user.id, 60, 10)
                with store._connection() as db:
                    interval = guard.config(db).sync
                guard.cooldown(store, f"sync:{user.id}:{credential_id}", interval)
            profiles = runner.sync_credential_accounts(credential_id)
        except (HTTPException, guard.Limited):
            raise
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到该账号") from exc
        except CredentialRejected as exc:
            raise HTTPException(status_code=401, detail="登录已失效，请更新登录") from exc
        except CredentialChanged as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except PartialDiscovery as exc:
            return {"role_count": len(exc.accounts), "warning": str(exc)}
        except Exception as exc:
            raise HTTPException(status_code=502, detail="角色查询失败，请检查登录状态后重试") from exc
        return {"role_count": len(profiles)}

    @app.post("/api/tasks/{task_id:path}/run")
    def run_task(task_id: str, credential_id: Optional[str] = None, makeup: bool = False,
                 selection: MakeupSelection | None = None, current=storage_dependency,
                 user=viewer_dependency) -> dict[str, Any]:
        if selection and not makeup:
            raise HTTPException(400, "角色清单仅用于补签")
        runner = scoped_executor(current)
        try:
            if daily:
                report = daily.run(user, task_id, credential_id, makeup=makeup,
                                   confirmed_roles=selection.roles if selection else None,
                                   confirmed_day=selection.day if selection else None)
            else:
                if makeup:
                    raise HTTPException(400, "补签只适用于平台账号")
                if not execution_lock.acquire(blocking=False):
                    raise TaskBusy
                try:
                    report = runner.execute_task(task_id, credential_id=credential_id)
                finally:
                    execution_lock.release()
        except MakeupChanged:
            raise HTTPException(409, "待补签角色已变化，请刷新后重新确认") from None
        except TaskBusy:
            raise HTTPException(409, "该任务正在运行，请稍后查看记录") from None
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="找不到该签到任务或账号") from exc
        return {
            "task_id": report.task_id,
            "status": report.status,
            "message": report.message,
            "run_ids": list(report.run_ids),
            "items": [
                {
                    "status": item.status,
                    "message": item.message,
                    "game": item.game,
                    "role_uid": item.role_uid,
                    "reward": item.reward,
                }
                for item in report.items
            ],
        }

    @app.get("/api/activity/week")
    def activity_week(current=storage_dependency):
        return activity.week(current)

    @app.get("/api/activity/batches")
    def activity_batches(day: date | None = None, credential_id: str | None = None,
                         task_id: str | None = None, failed_only: bool = False,
                         offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=51),
                         current=storage_dependency):
        return activity.batches(current, day=day, credential_id=credential_id, task_id=task_id,
                                failed_only=failed_only, offset=offset, limit=limit)

    @app.get("/api/activity/batches/{run_id}")
    def activity_detail(run_id: str, credential_id: str | None = None, current=storage_dependency):
        try:
            return activity.batch_detail(current, run_id, credential_id)
        except KeyError:
            raise HTTPException(404, "找不到该批次，记录可能已过期") from None

    @app.get("/api/runs")
    def list_runs(limit: int = 50, today: bool = False, offset: int = Query(0, ge=0),
                  credential_id: str | None = None, task_id: str | None = None,
                  failed_only: bool = False, current=storage_dependency) -> list[dict[str, Any]]:
        start = datetime.now(BEIJING).replace(hour=0, minute=0, second=0, microsecond=0)
        return [
            {
                "run_id": run.run_id,
                "task_id": run.task_id,
                "account_id": run.account_id,
                "credential_id": run.credential_id,
                "credential_name": run.credential_name,
                "batch_id": run.batch_id,
                "status": run.status,
                "started_at": run.started_at.isoformat(),
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                "summary": run.summary,
            }
            for run in current.list_runs(limit, since=start.astimezone(timezone.utc).isoformat() if today else None,
                                         offset=offset, credential_id=credential_id, task_id=task_id,
                                         failed_only=failed_only)
        ]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, current=storage_dependency) -> dict[str, Any]:
        try:
            run = current.get_run(run_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "run_id": run.run_id,
            "task_id": run.task_id,
            "account_id": run.account_id,
            "credential_name": run.credential_name,
            "status": run.status,
            "started_at": run.started_at.isoformat(),
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "summary": run.summary,
            "items": current.get_run_items(run_id),
        }

    @app.post("/api/modules/{module_id}/qr/start")
    def start_qr(module_id: str, payload: Optional[QRLoginInput] = None, current=storage_dependency,
                 user=viewer_dependency) -> dict[str, str]:
        service = services.get(module_id)
        if service is None:
            raise HTTPException(status_code=404, detail="模块不支持二维码登录")
        available_module(module_id, user)
        check_new(module_id, current, payload and payload.credential_id)
        if multiuser:
            guard.cooldown(store, "qr:" + user.id, 60, 3)
        if payload and payload.credential_id and not any(
            row["credential_id"] == payload.credential_id
            for row in current.list_credentials(module_id)
        ):
            raise HTTPException(status_code=404, detail="找不到可更新的账号")
        try:
            with qr_lock:
                form = payload or QRLoginInput()
                result = service.start(form.name.strip(), form.credential_id, owner_id=current.owner_id)
        except QRLoginError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "session_id": result.session_id,
            "status": result.status,
            "message": result.message,
            "qr_png_base64": result.qr_png_base64,
        }

    @app.post("/api/modules/{module_id}/qr/{session_id}")
    def poll_qr(module_id: str, session_id: str, current=storage_dependency, user=viewer_dependency) -> dict[str, str]:
        service = services.get(module_id)
        if service is None:
            raise HTTPException(status_code=404, detail="模块不支持二维码登录")
        available_module(module_id, user)
        try:
            with execution_lock, qr_lock:
                result = service.poll(session_id, owner_id=current.owner_id)
        except QRLoginError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        response = {
            "session_id": result.session_id,
            "status": result.status,
            "message": result.message,
        }
        if result.credential_id:
            response["credential_id"] = result.credential_id
        return response

    @app.post("/api/modules/{module_id}/qr/{session_id}/cancel")
    def cancel_qr(module_id: str, session_id: str, current=storage_dependency) -> dict[str, str]:
        service = services.get(module_id)
        if service is None:
            raise HTTPException(status_code=404, detail="模块不支持二维码登录")
        with qr_lock:
            service.cancel(session_id, owner_id=current.owner_id)
        return {"session_id": session_id, "status": "Cancelled", "message": "二维码会话已取消"}

    def web_login_service(user) -> MiHoYoWebLogin:
        available_module("mihoyo", user)
        if mihoyo_login is None:
            raise HTTPException(404, "米游社网页登录暂未开放")
        return mihoyo_login

    @app.post("/api/modules/mihoyo/web-login")
    async def start_web_login(payload: MiHoYoLoginInput, current=storage_dependency, user=viewer_dependency):
        service = web_login_service(user)
        check_new("mihoyo", current, payload.credential_id)
        account = payload.account.strip()
        password = payload.password.get_secret_value()
        if payload.method == "sms":
            account = account.removeprefix("+86").strip()
            if len(account) != 11 or not account.isascii() or not account.isdecimal() or not account.startswith("1"):
                raise HTTPException(422, "请输入中国大陆手机号")
            if multiuser:
                with store._connection() as db:
                    db.execute("BEGIN IMMEDIATE")
                    key = guard.fingerprint(db, "sms:" + account)
                    if (not guard.hit(db, "otp:" + key, 1, 60)
                            or not guard.hit(db, "day:" + key, guard.config(db).sms)
                            or not guard.hit(db, "sender:" + user.id, 10)):
                        raise guard.Limited("短信请求过于频繁或已达今日上限")
        elif not account or not password:
            raise HTTPException(422, "请输入米游社账号和密码")
        if payload.credential_id and not any(
            row["credential_id"] == payload.credential_id for row in current.list_credentials("mihoyo")
        ):
            raise HTTPException(404, "找不到可更新的账号")
        try:
            return await service.start(current, payload.method, account, password, payload.name.strip(), payload.credential_id)
        except WebLoginError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @app.post("/api/modules/mihoyo/web-login/{session_id}")
    async def complete_web_login(session_id: str, payload: MiHoYoLoginCompletion, current=storage_dependency,
                                 user=viewer_dependency):
        service = web_login_service(user)
        code = payload.code.get_secret_value().strip()
        if code and (not code.isascii() or not code.isdecimal() or len(code) != 6):
            raise HTTPException(422, "请输入 6 位短信验证码")
        verification = payload.verification
        if verification is not None and (
            not isinstance(verification, dict)
            or len(verification) > 8
            or any(
                not isinstance(key, str)
                or len(key) > 64
                or not isinstance(value, str)
                or len(value) > 4096
                for key, value in verification.items()
            )
        ):
            raise HTTPException(422, "安全验证数据格式不符合预期，请重新完成图形验证")
        try:
            return await service.complete(current, session_id, payload.password.get_secret_value(), code, verification)
        except WebLoginError as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @app.post("/api/modules/mihoyo/web-login/{session_id}/cancel")
    async def cancel_web_login(session_id: str, current=storage_dependency, user=viewer_dependency):
        web_login_service(user).cancel(current.owner_id, session_id)
        return {"status": "cancelled"}

    if not multiuser:
        app.add_api_route("/api/modules/{module_id}/qr/{session_id}", poll_qr, methods=["GET"])

    return app
