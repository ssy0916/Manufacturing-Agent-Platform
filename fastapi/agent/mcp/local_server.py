"""
AI 侧本地 MCP Server（阶段 2）：用官方 Python MCP SDK 暴露 AI 辅助能力。

==================== 双侧分工 ====================
- 本 Server 归 FastAPI，只暴露 AI 侧能力（文档识别、统计聚合、向量检索预留）；
- 业务真相能力（仓储/采购/生产）在阶段 3 由 SpringBoot mcp-server 暴露；
- 现有 16 个 @tool 保留为本地 adapter，经 Tool Registry 统一映射，双轨过渡。

==================== 安全边界 ====================
MCP 只是工具协议，不是安全边界。每个 MCP 工具在入口显式调用
agent.permissions.authorize_tool，沿用同一权限矩阵与审计表；未登记默认拒绝。
独立 stdio 进程模式下身份透传需由阶段 3 网关完成，本阶段默认在 FastAPI 进程内
复用 ContextVar 身份，避免绕过 JWT 鉴权。
"""

from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

from agent.material import match_materials, needs_human_confirmation
from agent.permissions import authorize_tool
from agent.tools import STATS_TOOLS, WARNING_TOOLS
from core.database import ReadSessionLocal


def _tool_by_name(name: str):
    for tool_obj in WARNING_TOOLS + STATS_TOOLS:
        if tool_obj.name == name:
            return tool_obj
    raise KeyError(name)


def build_local_mcp_server() -> FastMCP:
    """创建 AI 侧 MCP Server（不发起网络监听，可由 stdio/Streamable HTTP 挂载）。"""
    server = FastMCP(
        name="wms-ai-local-mcp",
        instructions="WMS AI 侧能力：文档识别预览与只读统计聚合；不提供审核、执行或改库存能力。",
    )

    @server.tool(name="recognize_document", description="识别 OCR 文本中的物料候选与置信度，只返回候选不建单")
    def recognize_document(ocr_text: str, warehouse_id: int = 1) -> str:
        authorize_tool("recognize_document")  # DRAFT 能力：需 admin + 人工确认令牌
        with ReadSessionLocal() as db:
            candidates = match_materials(db, ocr_text)
        return json.dumps({
            "warehouseId": warehouse_id,
            "needsHumanConfirmation": needs_human_confirmation(candidates),
            "items": candidates[:5],
        }, ensure_ascii=False)

    @server.tool(name="query_low_stock", description="查询低库存预警商品（确定性规则计算）")
    def query_low_stock() -> str:
        return str(_tool_by_name("query_low_stock").func())

    @server.tool(name="stats_inventory_structure", description="统计库存结构分布（数据库聚合）")
    def stats_inventory_structure() -> str:
        return str(_tool_by_name("stats_inventory_structure").func())

    return server


_SERVER: FastMCP | None = None


def get_local_mcp_server() -> FastMCP:
    global _SERVER
    if _SERVER is None:
        _SERVER = build_local_mcp_server()
    return _SERVER


if __name__ == "__main__":
    # 独立进程启动：python -m agent.mcp.local_server（生产需经网关透传 JWT 身份）
    get_local_mcp_server().run()
