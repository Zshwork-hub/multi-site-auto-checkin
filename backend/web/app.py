"""提供本地签到管理台和 HTTP API。"""

from __future__ import annotations

import os
from pathlib import Path
from threading import Lock
from typing import Any, Optional, Union

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr

from backend.core.executor import TaskExecutor
from backend.core.plugin import CredentialRejected, PartialDiscovery
from backend.core.storage import CredentialChanged, SQLitePlatformStore
from backend.core.users import AuthenticationBusy, UserStore
from backend.modules.registry import build_registry
from backend.modules.mihoyo.qr_login import MiHoYoQRLoginService, QRLoginError
from .auth import owned_store, router as auth_router


STATIC_DIR = Path(__file__).with_name("static")


class CookieInput(BaseModel):
    name: str = Field(default="米游社账号", max_length=80)
    cookie: SecretStr


class QRLoginInput(BaseModel):
    name: str = Field(default="", max_length=80)
    credential_id: str = Field(default="", max_length=64)


def create_app(
    qr_services: dict[str, Any] | None = None,
    store: SQLitePlatformStore | None = None,
    executor: TaskExecutor | None = None,
    *,
    multiuser: bool | None = None,
) -> FastAPI:
    app = FastAPI(title="个人签到平台", version="0.1.0")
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
    if multiuser is None:
        multiuser = os.getenv("PLATFORM_MULTIUSER") == "1"
    users = UserStore(store) if store is not None else None
    if multiuser and (users is None or not users.initialized()):
        raise RuntimeError("请先运行 python -m backend.init_admin 初始化平台管理员")
    if not multiuser and users is not None and users.initialized():
        raise RuntimeError("此数据库已启用用户登录，请设置 PLATFORM_MULTIUSER=1")
    app.state.users = users
    if multiuser:
        app.include_router(auth_router)
    qr_lock = Lock()
    execution_lock = Lock()

    app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="assets")

    @app.middleware("http")
    async def protect_local_api(request: Request, call_next):
        is_api = request.url.path.startswith("/api/")
        if is_api:
            origin = request.headers.get("origin")
            expected_origin = f"{request.url.scheme}://{request.url.netloc}"
            if (origin and origin != expected_origin) or request.headers.get("sec-fetch-site") == "cross-site":
                return JSONResponse({"detail": "请在管理台页面内操作"}, status_code=403)
            if multiuser and request.method not in {"GET", "HEAD", "OPTIONS"} and origin != expected_origin:
                return JSONResponse({"detail": "请在签到台页面内操作"}, status_code=403)
        response = await call_next(request)
        if is_api:
            response.headers["Cache-Control"] = "no-store"
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return JSONResponse({"detail": "输入格式不正确"}, status_code=422)

    @app.exception_handler(AuthenticationBusy)
    async def authentication_busy(_request: Request, _error: AuthenticationBusy):
        return JSONResponse({"detail": "登录服务繁忙，请稍后重试"}, status_code=503)

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={
            "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'",
            "Referrer-Policy": "no-referrer",
        })

    def local_store() -> SQLitePlatformStore:
        if store is None:
            raise HTTPException(status_code=503, detail="存储未初始化")
        return store

    storage_dependency = Depends(owned_store if multiuser else local_store)

    def scoped_executor(current: SQLitePlatformStore) -> TaskExecutor:
        if executor is None:
            raise HTTPException(status_code=503, detail="执行器未初始化")
        return executor if current is store else TaskExecutor(current, executor.registry)

    def validated_cookie(payload: CookieInput) -> str:
        cookie = payload.cookie.get_secret_value().strip().removeprefix("Cookie:").strip()
        if (
            not cookie or "=" not in cookie or len(cookie) > 16384
            or any(not 32 <= ord(character) <= 126 for character in cookie)
        ):
            raise HTTPException(status_code=422, detail="请粘贴完整的单行 Cookie")
        return cookie

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/platform")
    def platform_mode() -> dict[str, bool]:
        return {"login_required": multiuser}

    @app.get("/api/modules")
    def list_modules() -> list[dict[str, Any]]:
        if executor is None:
            return []
        return [
            {
                "module_id": manifest.module_id,
                "display_name": manifest.display_name,
                "version": manifest.version,
                "credential_types": list(manifest.credential_types),
            }
            for manifest in executor.registry.list_manifests()
        ]

    @app.get("/api/tasks")
    def list_tasks() -> list[dict[str, Any]]:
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
    def list_credentials(current=storage_dependency) -> list[dict[str, str]]:
        return current.list_credentials()

    @app.post("/api/modules/mihoyo/credentials", status_code=201)
    def add_cookie(payload: CookieInput, current=storage_dependency) -> dict[str, str]:
        with execution_lock:
            credential_id = current.save_manual_cookie(
                "mihoyo", payload.name.strip() or "米游社账号", validated_cookie(payload)
            )
        return {"credential_id": credential_id}

    @app.put("/api/modules/mihoyo/credentials/{credential_id}")
    def update_cookie(credential_id: str, payload: CookieInput, current=storage_dependency) -> dict[str, str]:
        try:
            with execution_lock:
                current.replace_cookie(credential_id, "mihoyo", validated_cookie(payload))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="找不到可更新的米游社账号") from exc
        return {"credential_id": credential_id}

    @app.post("/api/credentials/{credential_id}/sync")
    def sync_roles(credential_id: str, current=storage_dependency) -> dict[str, Union[int, str]]:
        runner = scoped_executor(current)
        try:
            with execution_lock:
                profiles = runner.sync_credential_accounts(credential_id)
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
    def run_task(task_id: str, credential_id: Optional[str] = None, current=storage_dependency) -> dict[str, Any]:
        runner = scoped_executor(current)
        if not execution_lock.acquire(blocking=False):
            raise HTTPException(status_code=409, detail="已有签到任务正在运行")
        try:
            report = runner.execute_task(task_id, credential_id=credential_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="找不到该签到任务或账号") from exc
        finally:
            execution_lock.release()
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

    @app.get("/api/runs")
    def list_runs(limit: int = 50, current=storage_dependency) -> list[dict[str, Any]]:
        return [
            {
                "run_id": run.run_id,
                "task_id": run.task_id,
                "account_id": run.account_id,
                "status": run.status,
                "started_at": run.started_at.isoformat(),
                "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                "summary": run.summary,
            }
            for run in current.list_runs(limit)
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
            "status": run.status,
            "started_at": run.started_at.isoformat(),
            "finished_at": run.finished_at.isoformat() if run.finished_at else None,
            "summary": run.summary,
            "items": current.get_run_items(run_id),
        }

    @app.post("/api/modules/{module_id}/qr/start")
    def start_qr(module_id: str, payload: Optional[QRLoginInput] = None, current=storage_dependency) -> dict[str, str]:
        service = services.get(module_id)
        if service is None:
            raise HTTPException(status_code=404, detail="模块不支持二维码登录")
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
    def poll_qr(module_id: str, session_id: str, current=storage_dependency) -> dict[str, str]:
        service = services.get(module_id)
        if service is None:
            raise HTTPException(status_code=404, detail="模块不支持二维码登录")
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

    if not multiuser:
        app.add_api_route("/api/modules/{module_id}/qr/{session_id}", poll_qr, methods=["GET"])

    return app
