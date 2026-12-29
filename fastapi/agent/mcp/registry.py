"""
Tool Registry：本地 @tool 与远程 MCP 工具的统一能力目录。

==================== 双轨过渡 ====================
阶段 1：16 个本地 @tool 由 LangGraph 节点直接调用，零回归；
阶段 2：本注册表把本地工具与 MCP 工具抽象为同一 ToolSpec，支持本地直调与 MCP 动态发现；
阶段 3：SpringBoot 暴露业务 MCP Server，仓储/采购/生产工具经本层逐步切到远程 MCP。

==================== 权限不因协议切换而退化 ====================
MCP 只是协议，不是安全边界：
- 本地工具经 agent/tools/__init__.py::guard 包装，执行前调用 authorize_tool；
- 远程 MCP 工具在 Registry.invoke 中显式调用 authorize_tool；
- 两者共用 agent/permissions.py::TOOL_CAPABILITIES，未登记工具默认拒绝，被拒调用同样审计。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from agent.permissions import authorize_tool, capability_for
from agent.tools import ALL_TOOLS


@dataclass(frozen=True)
class ToolSpec:
    """工具能力的协议无关描述（可供 LLM、MCP 发现与权限矩阵共用）。"""

    name: str
    description: str
    input_schema: dict[str, Any]
    source: str = "local"                 # local | mcp
    server: str | None = None             # MCP Server 标识（远程时填写）
    capability: str = "unknown"
    risk: str = "high"
    confirmation_required: bool = True


def _spec_from_local(tool_obj) -> ToolSpec:
    capability, risk, confirmation_required = capability_for(tool_obj.name)
    return ToolSpec(
        name=tool_obj.name,
        description=tool_obj.description,
        input_schema=tool_obj.args_schema.model_json_schema() if hasattr(tool_obj.args_schema, "model_json_schema") else {},
        source="local",
        capability=capability,
        risk=risk,
        confirmation_required=confirmation_required,
    )


class ToolRegistry:
    """统一工具目录：注册、发现、鉴权与调用。"""

    def __init__(self):
        self._specs: dict[str, ToolSpec] = {}
        self._local_tools: dict[str, Any] = {}
        self._remote_handlers: dict[str, Callable[..., Any]] = {}

    def register_local(self, tool_obj) -> None:
        """注册一个已由 guard 包装的本地 @tool。"""
        self._specs[tool_obj.name] = _spec_from_local(tool_obj)
        self._local_tools[tool_obj.name] = tool_obj

    def register_remote(self, spec: ToolSpec, handler: Callable[..., Any] | None = None) -> None:
        """注册一个远程 MCP 工具（阶段 3 SpringBoot 暴露的业务能力）。"""
        capability, risk, confirmation_required = capability_for(spec.name)
        # 权限矩阵是唯一权威：远程工具不得绕过 TOOL_CAPABILITIES 自定义风险级别
        merged = ToolSpec(
            name=spec.name, description=spec.description, input_schema=spec.input_schema,
            source="mcp", server=spec.server, capability=capability,
            risk=risk, confirmation_required=confirmation_required,
        )
        self._specs[spec.name] = merged
        if handler is not None:
            self._remote_handlers[spec.name] = handler

    def get(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def list_specs(self, *, risk: str | None = None, source: str | None = None) -> list[ToolSpec]:
        return [
            spec for spec in self._specs.values()
            if (risk is None or spec.risk == risk) and (source is None or spec.source == source)
        ]

    def local_tools(self) -> list[Any]:
        """返回 guard 包装后的本地工具列表（供 LangGraph 节点直接绑定）。"""
        return list(self._local_tools.values())

    async def invoke(self, name: str, arguments: dict | None = None) -> str:
        """按来源执行工具；本地走 guard 鉴权，远程先鉴权再调用 MCP handler。"""
        args = arguments or {}
        spec = self._specs.get(name)
        if spec is None:
            # 未登记默认拒绝，并复用 authorize_tool 写入 denied 审计记录
            authorize_tool(name)
        if spec.source == "local":
            # guard 内部已执行 authorize_tool 与审计，避免重复审计
            result = self._local_tools[name].func(**args)
            return str(result)
        # 远程 MCP：权限矩阵仍由本侧强制执行，业务侧还需二次校验
        authorize_tool(name)
        handler = self._remote_handlers.get(name)
        if handler is None:
            raise RuntimeError(f"远程 MCP 工具[{name}]尚未绑定调用器")
        result = handler(**args)
        if hasattr(result, "__await__"):
            result = await result
        return str(result)


def get_default_registry() -> ToolRegistry:
    """构建包含 16 个本地业务工具的默认注册表（进程内复用）。"""
    registry = ToolRegistry()
    for tool_obj in ALL_TOOLS:
        registry.register_local(tool_obj)
    return registry


_DEFAULT_REGISTRY: ToolRegistry | None = None


def shared_registry() -> ToolRegistry:
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = get_default_registry()
    return _DEFAULT_REGISTRY
