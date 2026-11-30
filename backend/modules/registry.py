"""构建平台内置模块注册表。"""

from backend.core.registry import ModuleRegistry
from backend.modules.mihoyo.adapter import module as mihoyo_module


def build_registry() -> ModuleRegistry:
    registry = ModuleRegistry()
    registry.register(mihoyo_module)
    return registry
