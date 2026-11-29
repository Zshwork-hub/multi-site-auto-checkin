"""将现有米游社签到器接入平台核心。"""

from __future__ import annotations

import logging
import uuid

import requests

from backend.core.models import (
    AccountProfile,
    ModuleManifest,
    TaskDefinition,
    TaskItemResult,
    TaskResult,
)
from signers.base import AccountSecret, DEFAULT_TIMEOUT
from signers.mihoyo import (
    ROLE_URL,
    SUPPORTED_GAMES,
    _api_error,
    _headers,
    _json,
    _sign_role,
)


LOGGER = logging.getLogger("checkin.platform.mihoyo")


class MiHoYoModule:
    def get_manifest(self) -> ModuleManifest:
        return ModuleManifest(
            module_id="mihoyo",
            display_name="米游社",
            credential_types=("manual_cookie",),
        )

    def validate_credential(self, credential: dict[str, str]) -> tuple[bool, str]:
        cookie = credential.get("cookie", "").strip()
        if not cookie:
            return False, "缺少 Cookie"
        return True, "凭据格式已通过基础检查"

    def list_tasks(self) -> list[TaskDefinition]:
        return [
            TaskDefinition(
                task_id="mihoyo.game_checkin",
                module_id="mihoyo",
                name="米游社游戏签到",
                description="签到所有已绑定的米哈游国服游戏角色",
            )
        ]

    def discover_accounts(self, credential: dict[str, str]) -> list[AccountProfile]:
        cookie = credential.get("cookie", "").strip()
        if not cookie:
            raise ValueError("缺少 Cookie")
        credential_id = credential.get("credential_id", "")
        profiles: list[AccountProfile] = []
        with requests.Session() as session:
            for game in SUPPORTED_GAMES:
                try:
                    response = session.get(
                        ROLE_URL,
                        params={"game_biz": game.game_biz},
                        headers=_headers(cookie),
                        timeout=DEFAULT_TIMEOUT,
                    )
                    payload = _json(response)
                    if payload.get("retcode") != 0:
                        raise ValueError(f"{game.name}获取角色失败（{_api_error(payload)}）")
                    data = payload.get("data") or {}
                    for role in data.get("list") or []:
                        if not isinstance(role, dict):
                            continue
                        uid = str(role.get("game_uid") or "")
                        region = str(role.get("region") or "")
                        if not uid or not region:
                            continue
                        profiles.append(
                            AccountProfile(
                                account_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"mihoyo:{credential_id}:{game.game_biz}:{region}:{uid}")),
                                module_id="mihoyo",
                                name=str(role.get("nickname") or "未命名角色"),
                                external_uid=uid,
                                credential_id=credential_id,
                                metadata={
                                    "game_biz": game.game_biz,
                                    "game_name": game.name,
                                    "region": region,
                                },
                            )
                        )
                except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
                    LOGGER.warning("[%s] 账号发现失败，继续检查其他游戏：%s", game.name, exc)
        return profiles

    def execute_task(
        self,
        task_id: str,
        account: AccountProfile,
        credential: dict[str, str],
    ) -> TaskResult:
        if task_id != "mihoyo.game_checkin":
            return TaskResult("skipped", f"不支持任务：{task_id}")
        game_biz = str(account.metadata.get("game_biz") or "")
        game = next((item for item in SUPPORTED_GAMES if item.game_biz == game_biz), None)
        if game is None:
            return TaskResult("failed", f"未识别游戏业务：{game_biz}")
        role = {
            "game_uid": account.external_uid,
            "region": account.metadata.get("region", ""),
            "nickname": account.name,
        }
        cookie_account = AccountSecret(account.name, credential.get("cookie", ""))
        with requests.Session() as session:
            ok, message = _sign_role(session, cookie_account, role, game)
        item = TaskItemResult(
            status="success" if ok else "failed",
            message=message,
            game=game.name,
            role_uid=account.external_uid,
        )
        return TaskResult(item.status, item.message, (item,))


module = MiHoYoModule()
