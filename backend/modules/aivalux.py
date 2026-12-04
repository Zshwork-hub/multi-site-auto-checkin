"""通过统一执行器运行 Aivalux 签到和红包任务。"""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from backend.core.models import AccountProfile, ModuleManifest, TaskDefinition, TaskItemResult, TaskResult
from backend.core.plugin import Credential
from signers.aivalux import AivaluxError, AuthTokens, check_in, claim_red_packet, get_status, open_session


CHECKIN_TASK = "aivalux.daily_checkin"
RED_PACKET_TASK = "aivalux.red_packet"


class AivaluxModule:
    def get_manifest(self) -> ModuleManifest:
        return ModuleManifest("aivalux", "Aivalux", credential_types=("password",), default_audience="admin")

    def validate_credential(self, credential: Credential) -> tuple[bool, str]:
        if credential.get("email") and credential.get("password"):
            return True, "凭据格式已通过基础检查"
        return False, "请配置 Aivalux 登录账号和密码"

    def list_tasks(self) -> list[TaskDefinition]:
        return [
            TaskDefinition(CHECKIN_TASK, "aivalux", "Aivalux 每日签到", "执行每日免费签到"),
            TaskDefinition(RED_PACKET_TASK, "aivalux", "Aivalux 红包领取", "查询并领取可领红包",
                           False, "09:30", 5),
        ]

    def discover_accounts(self, credential: Credential) -> list[AccountProfile]:
        # 登录账号只用于鉴权，账号资料和运行记录不需要保存邮箱。
        credential_id = credential["credential_id"]
        account_id = str(uuid5(NAMESPACE_URL, f"aivalux:{credential_id}"))
        return [AccountProfile(account_id, "aivalux", "Aivalux", "", credential_id)]

    def execute_task(self, task_id: str, _account: AccountProfile, credential: Credential) -> TaskResult:
        if task_id not in {CHECKIN_TASK, RED_PACKET_TASK}:
            return TaskResult("skipped", "任务未注册")
        tokens = AuthTokens("", "", credential["email"], credential["password"])
        try:
            with open_session() as session:
                status_data = get_status(session, tokens)
                if task_id == CHECKIN_TASK:
                    message, _ = check_in(session, tokens, status_data)
                    status = "success"
                else:
                    packet = status_data.get("red_packet")
                    success, message = claim_red_packet(session, tokens, status_data)
                    status = "success" if success else "failed"
                    if success and (
                        not isinstance(packet, dict)
                        or (not packet.get("claimed") and packet.get("can_claim") is not True)
                        or message == "红包已被抢完"
                    ):
                        status = "skipped"
        except AivaluxError as exc:
            status = "failed"
            message = "登录已失效，请更新 Aivalux 登录" if exc.status == 401 else str(exc)
        return TaskResult(status, message, (TaskItemResult(status, message, "Aivalux"),))
