"""签到模块的统一接口。"""

from __future__ import annotations

from typing import Mapping, Protocol

from .models import AccountProfile, ModuleManifest, TaskDefinition, TaskResult


Credential = Mapping[str, str]


class CredentialRejected(ValueError):
    """站点拒绝了登录凭据。"""


class PartialDiscovery(ValueError):
    """部分查询失败，同时保留已确认的角色。"""

    def __init__(self, accounts: list[AccountProfile], message: str) -> None:
        super().__init__(message)
        self.accounts = accounts


class CheckinModule(Protocol):
    """核心调度器依赖的最小模块接口。"""

    def get_manifest(self) -> ModuleManifest:
        ...

    def validate_credential(self, credential: Credential) -> tuple[bool, str]:
        ...

    def discover_accounts(self, credential: Credential) -> list[AccountProfile]:
        ...

    def list_tasks(self) -> list[TaskDefinition]:
        ...

    def execute_task(
        self,
        task_id: str,
        account: AccountProfile,
        credential: Credential,
    ) -> TaskResult:
        ...
