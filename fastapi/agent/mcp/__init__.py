"""MCP 子包：Tool Registry、本地 AI 侧 MCP Server 与双轨 Client。"""

from agent.mcp.client import LocalMcpClient, McpClient, RemoteMcpClient
from agent.mcp.registry import ToolRegistry, ToolSpec, get_default_registry, shared_registry

__all__ = [
    "LocalMcpClient",
    "McpClient",
    "RemoteMcpClient",
    "ToolRegistry",
    "ToolSpec",
    "get_default_registry",
    "shared_registry",
]
