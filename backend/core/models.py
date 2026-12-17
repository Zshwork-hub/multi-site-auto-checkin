"""平台核心的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ModuleManifest:
    module_id: str
    display_name: str
    version: str = "0.1.0"
    credential_types: tuple[str, ...] = ("manual_cookie",)
    account_unit: str = "账号"
    default_audience: str = "all"


@dataclass(frozen=True)
class TaskDefinition:
    task_id: str
    module_id: str
    name: str
    description: str
    default_enabled: bool = True
    daily_time: str = "07:15"
    catchup_minutes: int = 120
    supports_makeup: bool = False


@dataclass(frozen=True)
class AccountProfile:
    account_id: str
    module_id: str
    name: str
    external_uid: str
    credential_id: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TaskItemResult:
    status: str
    message: str
    game: str = ""
    role_uid: str = ""
    reward: str = ""


@dataclass(frozen=True)
class TaskResult:
    status: str
    message: str
    items: tuple[TaskItemResult, ...] = ()


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    task_id: str
    account_id: str
    status: str
    started_at: datetime
    finished_at: datetime | None = None
    summary: str = ""
    credential_id: str = ""
    credential_name: str = ""
    batch_id: str = ""
