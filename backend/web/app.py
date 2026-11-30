"""平台二维码登录 HTTP API。"""

from __future__ import annotations

import os
from typing import Any

from fastapi import FastAPI, HTTPException

from backend.core.storage import SQLitePlatformStore
from backend.modules.mihoyo.qr_login import MiHoYoQRLoginService, QRLoginError


def create_app(
    qr_services: dict[str, Any] | None = None,
) -> FastAPI:
    app = FastAPI(title="个人签到平台", version="0.1.0")
    services = qr_services or {}
    if not services:
        master_key = os.getenv("PLATFORM_MASTER_KEY", "").strip().encode("ascii")
        if not master_key:
            raise RuntimeError("请设置 PLATFORM_MASTER_KEY")
        database = os.getenv("PLATFORM_DATABASE", "data/platform.db")
        store = SQLitePlatformStore(database, master_key)
        services["mihoyo"] = MiHoYoQRLoginService(store)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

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
