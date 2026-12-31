"""
阶段 4 采购/生产域远程工具目录（经防腐层调用 SpringBoot MCP/REST 能力）。

==================== 与既有 16 个仓储工具的关系 ====================
- agent/tools/ 的 16 个本地 @tool 完全保留，shared_registry() 仍只含 16 个本地工具；
- 本模块新增的 6 个跨域能力以 ToolSpec(source="mcp", server="springboot") 登记，
  由 ToolRegistry.invoke 执行权限矩阵校验后，经 core/backend_adapter 调用 SpringBoot；
- 权限策略、审计与人工确认令牌与本地工具完全一致，不因协议切换而退化。
"""

from __future__ import annotations

import json
from typing import Any

from agent.mcp.registry import ToolRegistry, ToolSpec, shared_registry
from core.backend_adapter import call_domain

DOMAIN_TOOLS = (
    ToolSpec(
        name="query_procurement_suggestions",
        description="查询基于低库存的采购补货建议（只读）",
        input_schema={"type": "object", "properties": {"goodsId": {"type": "integer"}}},
        server="springboot",
    ),
    ToolSpec(
        name="query_purchase_orders",
        description="查询采购订单列表与状态（只读）",
        input_schema={"type": "object", "properties": {"status": {"type": "integer"}}},
        server="springboot",
    ),
    ToolSpec(
        name="query_production_orders",
        description="查询生产工单列表与状态（只读）",
        input_schema={"type": "object", "properties": {"status": {"type": "integer"}}},
        server="springboot",
    ),
    ToolSpec(
        name="query_capacity_advice",
        description="查询产能建议，评估新计划对生产负荷的影响（只读）",
        input_schema={"type": "object", "properties": {"productGoodsId": {"type": "integer"}}},
        server="springboot",
    ),
    ToolSpec(
        name="create_purchase_order_draft",
        description="管理员创建 status=0 采购订单草稿，不直接改动库存",
        input_schema={
            "type": "object",
            "properties": {
                "supplierId": {"type": "integer"}, "goodsId": {"type": "integer"},
                "qty": {"type": "integer"}, "warehouseId": {"type": "integer"},
                "requestKey": {"type": "string"},
            },
            "required": ["supplierId", "goodsId", "qty", "warehouseId"],
        },
        server="springboot",
    ),
    ToolSpec(
        name="create_production_order_draft",
        description="管理员创建 status=0 生产工单草稿，领料与完工由仓储执行",
        input_schema={
            "type": "object",
            "properties": {
                "productGoodsId": {"type": "integer"}, "qty": {"type": "integer"},
                "warehouseId": {"type": "integer"}, "requestKey": {"type": "string"},
            },
            "required": ["productGoodsId", "qty", "warehouseId"],
        },
        server="springboot",
    ),
)


def _handler_factory(name: str):
    """把 ToolRegistry.invoke 的 (**kwargs) 适配为防腐层 REST 调用（同步返回协程 handler）。"""

    async def _handler(**kwargs: Any) -> str:
        mapping = {
            "query_procurement_suggestions": ("procurement", "GET", "/suggestions"),
            "query_purchase_orders": ("procurement", "GET", "/orders"),
            "query_production_orders": ("production", "GET", "/orders"),
            "query_capacity_advice": ("production", "GET", "/capacity-advice"),
            "create_purchase_order_draft": ("procurement", "POST", "/orders"),
            "create_production_order_draft": ("production", "POST", "/orders"),
        }
        domain, method, path = mapping[name]
        request_id = kwargs.pop("requestKey", None)
        resp = await call_domain(domain, method, path, params=kwargs if method == "GET" else None,
                                 payload=kwargs if method == "POST" else None, request_id=request_id)
        return json.dumps({"code": resp.code, "msg": resp.msg, "data": resp.data}, ensure_ascii=False)

    return _handler


_DOMAIN_REGISTRY: ToolRegistry | None = None


def domain_registry() -> ToolRegistry:
    """16 个本地仓储工具 + 6 个阶段 4 跨域远程工具（进程内复用）。"""
    global _DOMAIN_REGISTRY
    if _DOMAIN_REGISTRY is None:
        registry = ToolRegistry()
        base = shared_registry()
        for tool_obj in base.local_tools():
            registry.register_local(tool_obj)
        for spec in DOMAIN_TOOLS:
            registry.register_remote(spec, handler=_handler_factory(spec.name))
        _DOMAIN_REGISTRY = registry
    return _DOMAIN_REGISTRY
