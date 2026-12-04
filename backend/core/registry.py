"""签到模块注册中心。"""

from __future__ import annotations

from .plugin import CheckinModule


class ModuleRegistry:
    def __init__(self) -> None:
        self._modules: dict[str, CheckinModule] = {}

    def register(self, module: CheckinModule) -> None:
        module_id = module.get_manifest().module_id
        if not module_id:
            raise ValueError("模块 ID 不能为空")
        if module_id in self._modules:
            raise ValueError(f"模块已注册：{module_id}")
        self._modules[module_id] = module

    def get(self, module_id: str) -> CheckinModule:
        try:
            return self._modules[module_id]
        except KeyError as exc:
            raise KeyError(f"未注册模块：{module_id}") from exc

    def list_manifests(self):
        return [module.get_manifest() for module in self._modules.values()]

    def tasks(self):
        return {task.task_id: task for module in self._modules.values() for task in module.list_tasks()}
