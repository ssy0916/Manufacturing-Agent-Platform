"""
MCP Client：双轨支持本地直调与远程 MCP 动态发现（阶段 2 落地，阶段 3 接 SpringBoot）。

==================== 两条轨 ====================
LocalMcpClient：经 ToolRegistry 调用本地 16 个 @tool（guard 鉴权），零网络开销；
RemoteMcpClient：通过官方 MCP SDK 的 Streamable HTTP 连接远程 MCP Server，
    list_tools() 动态发现能力并注册到 ToolRegistry，call_tool() 执行前强制 authorize_tool。

无论哪条轨，权限与审计都由本侧 Policy 强制执行，不信任远程 Server 的声明。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from agent.mcp.registry import ToolRegistry, ToolSpec
from agent.permissions import authorize_tool


class McpClient(ABC):
    """协议无关的工具发现与调用客户端。"""

    @abstractmethod
    async def list_tools(self) -> list[ToolSpec]:
        """返回可用工具规格（远程实现为动态发现）。"""

    @abstractmethod
    async def call_tool(self, name: str, arguments: dict | None = None) -> str:
        """执行一次工具调用，返回文本结果。"""


class LocalMcpClient(McpClient):
    """本地直调轨：能力等价于 ToolRegistry，用于阶段 1~2 零回归运行。"""

    def __init__(self, registry: ToolRegistry):
        self.registry = registry

    async def list_tools(self) -> list[ToolSpec]:
        return self.registry.list_specs()

    async def call_tool(self, name: str, arguments: dict | None = None) -> str:
        return await self.registry.invoke(name, arguments)


class RemoteMcpClient(McpClient):
    """远程 MCP 轨：Streamable HTTP + 动态工具发现（阶段 3 SpringBoot mcp-server）。"""

    def __init__(self, url: str, registry: ToolRegistry, headers: dict[str, str] | None = None):
        self.url = url
        self.registry = registry
        self.headers = headers or {}

    async def list_tools(self) -> list[ToolSpec]:
        def _make_handler(tool_name: str):
            """把 (name, arguments) 形态适配为 Registry 的 (**kwargs) 形态。"""
            async def _handler(**kwargs):
                return await self.call_tool(tool_name, kwargs)
            return _handler

        async with streamablehttp_client(self.url, headers=self.headers) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.list_tools()
                specs = []
                for item in result.tools:
                    spec = ToolSpec(
                        name=item.name,
                        description=item.description or "",
                        input_schema=item.inputSchema or {},
                        source="mcp",
                        server=self.url,
                    )
                    self.registry.register_remote(spec, handler=_make_handler(item.name))
                    specs.append(spec)
                return specs

    async def call_tool(self, name: str, arguments: dict | None = None) -> str:
        # 权限矩阵在网关侧先强制执行，远程业务侧再做二次校验
        authorize_tool(name)
        async with streamablehttp_client(self.url, headers=self.headers) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments or {})
                parts = [part.text for part in result.content if getattr(part, "type", "") == "text" and hasattr(part, "text")]
                if result.isError:
                    raise RuntimeError("MCP 远程工具执行失败: " + " ".join(parts))
                return "\n".join(parts)
