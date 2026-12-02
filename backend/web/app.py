"""平台二维码登录 HTTP API。"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, HTTPException

from backend.core.storage import SQLitePlatformStore
from backend.core.executor import TaskExecutor
from backend.modules.registry import build_registry
from backend.modules.mihoyo.qr_login import MiHoYoQRLoginService, QRLoginError


def create_app(
    qr_services: dict[str, Any] | None = None,
    store: SQLitePlatformStore | None = None,
    executor: TaskExecutor | None = None,
) -> FastAPI:
    app = FastAPI(title="个人签到平台", version="0.1.0")
    services = qr_services or {}
    if not services and store is None and executor is None:
        master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
        if not master_key:
            raise RuntimeError("请设置 PLATFORM_MASTER_KEY")
        database = os.getenv("PLATFORM_DATABASE", "data/platform.db")
        store = SQLitePlatformStore(database, master_key)
        services["mihoyo"] = MiHoYoQRLoginService(store)
    if executor is None and store is not None:
        executor = TaskExecutor(store, build_registry())

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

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
    def list_accounts(module_id: str | None = None) -> list[dict[str, Any]]:
        if store is None:
            return []
        return [
            {
                "account_id": account.account_id,
                "module_id": account.module_id,
                "credential_id": account.credential_id,
                "name": account.name,
                "external_uid": account.external_uid,
                "metadata": dict(account.metadata),
            }
            for account in store.list_accounts(module_id)
        ]

    @app.post("/api/tasks/{task_id:path}/run")
    def run_task(task_id: str) -> dict[str, Any]:
        if executor is None:
            raise HTTPException(status_code=503, detail="执行器未初始化")
        try:
            report = executor.execute_task(task_id)
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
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
    def list_runs(limit: int = 50) -> list[dict[str, Any]]:
        if store is None:
            return []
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
            for run in store.list_runs(limit)
        ]

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        if store is None:
            raise HTTPException(status_code=503, detail="存储未初始化")
        try:
            run = store.get_run(run_id)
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
            "items": store.get_run_items(run_id),
        }

    @app.post("/api/modules/{module_id}/qr/start")
    def start_qr(module_id: str) -> dict[str, str]:
        service = services.get(module_id)
        if service is None:
            raise HTTPException(status_code=404, detail="模块不支持二维码登录")
        try:
            result = service.start()
        except QRLoginError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "session_id": result.session_id,
            "status": result.status,
            "message": result.message,
            "qr_png_base64": result.qr_png_base64,
        }

    @app.get("/api/modules/{module_id}/qr/{session_id}")
    def poll_qr(module_id: str, session_id: str) -> dict[str, str]:
        service = services.get(module_id)
        if service is None:
            raise HTTPException(status_code=404, detail="模块不支持二维码登录")
        try:
            result = service.poll(session_id)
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
    def cancel_qr(module_id: str, session_id: str) -> dict[str, str]:
        service = services.get(module_id)
        if service is None:
            raise HTTPException(status_code=404, detail="模块不支持二维码登录")
        service.cancel(session_id)
        return {"session_id": session_id, "status": "Cancelled", "message": "二维码会话已取消"}

    return app
