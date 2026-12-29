"""阶段 4 跨域协同验收：ToolRegistry 远程能力、权限矩阵与 Enterprise Supervisor 链路。"""

import asyncio
from uuid import uuid4

from agent.context import AgentActor, reset_agent_context, set_agent_context
from agent.domain import DOMAIN_TOOLS, domain_registry, get_enterprise_supervisor
from core.backend_adapter import BackendResponse, BackendUnavailableError


def test_domain_registry_keeps_16_local_and_adds_6_remote_tools():
    """16 个本地仓储工具零回归，阶段 4 新增 6 个采购/生产远程工具。"""
    registry = domain_registry()
    assert len(registry.list_specs(source="local")) == 16
    remote = registry.list_specs(source="mcp")
    assert len(remote) == len(DOMAIN_TOOLS) == 6
    assert all(spec.server == "springboot" for spec in remote)
    assert all(spec.risk in ("read", "draft") for spec in remote)
    # 默认共享注册表仍只含 16 个本地工具，既有能力口径不变
    from agent.mcp.registry import shared_registry
    assert len(shared_registry().list_specs()) == 16


def test_domain_draft_tools_enforce_role_and_confirmation():
    """采购/生产草稿工具沿用权限矩阵：普通用户拒绝、管理员无确认令牌拒绝。"""
    registry = domain_registry()
    session = f"domain-{uuid4().hex[:10]}"
    for actor, expect_msg in (
        (AgentActor(2, "user", "user", session), "无权调用"),
        (AgentActor(1, "admin", "admin", session), "缺少人工确认令牌"),
    ):
        token = set_agent_context(actor)
        try:
            try:
                asyncio.run(registry.invoke("create_purchase_order_draft", {
                    "supplierId": 1, "goodsId": 10, "qty": 5, "warehouseId": 1,
                }))
            except PermissionError as exc:
                assert expect_msg in str(exc)
            else:
                raise AssertionError("未授权草稿工具调用应被拒绝")
        finally:
            reset_agent_context(token)


def test_enterprise_supervisor_local_fallback_chain():
    """未切流时基于本地 SQLite 完成「低库存 → 采购建议 → 生产影响」链路。"""
    from core.backend_adapter import call_domain as real_call
    import agent.domain.enterprise_supervisor as mod

    async def unavailable(*args, **kwargs):
        raise BackendUnavailableError("未切流")

    mod.call_domain = unavailable
    actor = AgentActor(1, "admin", "admin", f"ent-{uuid4().hex[:10]}")
    try:
        result = asyncio.run(get_enterprise_supervisor().analyze_shortage_impact("哪些商品库存不足？", actor=actor))
    finally:
        mod.call_domain = real_call
    assert "库存不足识别" in result["answer"]
    assert "采购补货建议" in result["answer"]
    assert "生产计划的影响" in result["answer"]
    assert "sqlite:warehouse" in result["sources"]
    assert "unavailable:production" in result["sources"]


def test_enterprise_supervisor_remote_sources():
    """切流到 SpringBoot 后，三类域数据与来源标注全部来自远程业务真相源。"""
    import agent.domain.enterprise_supervisor as mod
    from core.backend_adapter import call_domain as real_call

    async def fake_call(domain, method, path, **kwargs):
        data = {
            "warehouse": [{"goodsId": 10, "goodsName": "测试物料", "warehouseId": 1,
                           "availableQty": 2, "safetyStock": 5, "lowStock": 1}],
            "procurement": [{"goodsId": 10, "goodsName": "测试物料", "suggestedQty": 8}],
            "production": [{"productGoodsId": 20, "suggestion": "产能充足"}],
        }[domain]
        return BackendResponse(code=0, msg="ok", data=data, upstream="springboot")

    mod.call_domain = fake_call
    actor = AgentActor(1, "admin", "admin", f"ent-remote-{uuid4().hex[:10]}")
    try:
        result = asyncio.run(get_enterprise_supervisor().analyze_shortage_impact("评估补货影响", actor=actor))
    finally:
        mod.call_domain = real_call
    assert result["sources"] == ["springboot:warehouse", "springboot:procurement", "springboot:production"]
    assert result["purchaseAdvice"][0]["suggestedQty"] == 8
    assert "产能充足" in result["answer"]
