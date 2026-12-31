"""Skill 工程化层测试：SKILL.md 发现/校验/热加载、MCP 工具绑定、权限、执行日志、评测与 chat 接入。"""

import asyncio
import json
from uuid import uuid4

from langchain_core.messages import AIMessage

from agent.context import AgentActor
from agent.domain import domain_registry
from agent.harness import HarnessRuntime, RuntimeDispatcher
from agent.harness.dispatcher import LANGGRAPH
from agent.harness.engines import LangGraphEngine
from agent.skills import (
    SkillPermissionError,
    SkillRegistry,
    SkillRunner,
    SkillValidationError,
    get_skill_registry,
    recent_executions,
    skill_stats,
)
from agent.skills.loader import parse_skill_text
from core.database import engine
from routers.agent import stream_chat
from sqlalchemy import text

BUILTIN_NAMES = ["inventory-analysis", "procurement-planning", "production-planning"]

VALID_SKILL = """---
name: {name}
title: 测试技能
description: 用于测试的自定义技能
version: 1.2.0
keywords: [测试技能, 自定义]
tools: [query_low_stock]
allowed_roles: [{roles}]
max_steps: 4
tags: [test]
---

# 测试技能手册
先调用 query_low_stock，再输出结论。
"""


def _write_skill(root, name, *, roles="admin, user", tools=None, content=None):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    body = content if content is not None else VALID_SKILL.format(name=name, roles=roles)
    if tools is not None:
        body = body.replace("tools: [query_low_stock]", f"tools: [{', '.join(tools)}]")
    (folder / "SKILL.md").write_text(body, encoding="utf-8")
    return folder / "SKILL.md"


class FakeSkillLlm:
    """无网络 Skill 模型替身：第一轮调用一个授权工具 + 一个越权工具，第二轮给结论。"""

    def __init__(self, tool_calls=None, answer="库存分析结论：低库存商品需补货。"):
        self.tool_calls = tool_calls if tool_calls is not None else [{
            "id": "tc-1", "name": "query_low_stock", "args": {},
        }]
        self.answer = answer
        self.calls = 0
        self.bound_names: list[str] = []

    def bind_tools(self, tools):
        self.bound_names = [tool.name for tool in tools]
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        if self.calls == 1 and self.tool_calls:
            return AIMessage(content="", tool_calls=self.tool_calls)
        return AIMessage(content=self.answer)


# ==================== 发现 / 校验 / 动态加载 ====================
def test_builtin_skill_discovery_metadata_and_mcp_binding():
    """内置 3 个 Skill 自动发现，本地工具与远程 MCP 工具绑定来源清晰，角色权限可描述。"""
    registry = SkillRegistry()
    summary = registry.summary()
    assert summary["total"] == 3
    assert summary["skills"] == BUILTIN_NAMES
    assert summary["errors"] == []

    inventory = registry.describe(registry.get("inventory-analysis"), role="user", include_instructions=True)
    assert "库存异常诊断" in inventory["title"] or "库存分析" in inventory["title"]
    assert "库存分析与异常诊断" in inventory["instructions"]
    assert inventory["allowed"] is True
    assert set(inventory["toolNames"]) >= {"query_low_stock", "search_goods", "query_inventory"}
    assert inventory["mcpTools"] == []

    procurement = registry.describe(registry.get("procurement-planning"), role="user")
    assert set(procurement["mcpTools"]) == {"query_procurement_suggestions", "query_purchase_orders"}
    mcp_bindings = [tool for tool in procurement["tools"] if tool["source"] == "mcp"]
    assert mcp_bindings and all(tool["server"] == "springboot" and tool["available"] for tool in mcp_bindings)
    local_bindings = [tool for tool in procurement["tools"] if tool["source"] == "local"]
    assert {"query_low_stock", "generate_replenishment_advice"} <= {tool["name"] for tool in local_bindings}

    production = registry.describe(registry.get("production-planning"), role="user")
    assert set(production["mcpTools"]) == {"query_production_orders", "query_capacity_advice"}


def test_skill_discovery_matching_is_deterministic():
    """Skill Discovery：关键词匹配返回可复现的 Top-K 结果，且按角色过滤。"""
    registry = get_skill_registry()
    inv = registry.match("帮我分析一下哪些商品库存不足，需要补货", top_k=2)
    assert inv and inv[0]["skill"].name == "inventory-analysis"
    assert inv[0]["score"] > 0 and "库存不足" in inv[0]["hits"]

    prod = registry.match("评估一下生产计划产能和缺料风险", top_k=1)
    assert prod[0]["skill"].name == "production-planning"

    proc = registry.match("哪些物料要采购，推荐供应商", top_k=1)
    assert proc[0]["skill"].name == "procurement-planning"

    assert registry.match("", top_k=3) == []


def test_custom_skill_discovery_validation_and_hot_reload(tmp_path):
    """自定义目录发现、非法 SKILL.md 隔离、目录指纹变化自动热加载。"""
    _write_skill(tmp_path, "custom-demo")
    _write_skill(tmp_path, "bad-tool", tools=["not_registered_tool"])
    _write_skill(tmp_path, "wrong-name", content=VALID_SKILL.format(name="different-name", roles="admin, user"))  # 目录名与 name 不一致

    registry = SkillRegistry(tool_registry=domain_registry(), roots=[(tmp_path, "custom")])
    assert [spec.name for spec in registry.list_skills()] == ["custom-demo"]
    errors = " | ".join(item["error"] for item in registry.errors)
    assert "not_registered_tool" in errors and "不一致" in errors

    # 动态加载：修改 SKILL.md 后 refresh 通过目录指纹感知并热替换
    before = registry.get("custom-demo")
    new_content = VALID_SKILL.format(name="custom-demo", roles="admin, user").replace("测试技能", "热更新技能")
    (tmp_path / "custom-demo" / "SKILL.md").write_text(new_content, encoding="utf-8")
    assert registry.refresh() is True
    after = registry.get("custom-demo")
    assert after.title == "热更新技能" and after.definition_hash != before.definition_hash
    assert registry.refresh() is False


def test_skill_definition_rejects_invalid_structure():
    """加载器结构校验：缺 frontmatter / 缺工具 / 非法角色 / 步数越界均拒绝。"""
    for bad in (
        "# 没有 frontmatter",
        "---\nname: x-wrong\n---\n正文",
        "---\nname: invalid-name\ntitle: t\ndescription: d\ntools: []\n---\n正文",
        "---\nname: role-check\ntitle: t\ndescription: d\ntools: [query_low_stock]\nallowed_roles: [root]\n---\n正文",
        "---\nname: step-check\ntitle: t\ndescription: d\ntools: [query_low_stock]\nmax_steps: 999\n---\n正文",
    ):
        try:
            parse_skill_text(bad)
        except SkillValidationError:
            continue
        raise AssertionError(f"应拒绝非法 SKILL.md: {bad[:40]}")
    spec = parse_skill_text(VALID_SKILL.format(name="ok-skill", roles="admin"))
    assert spec.max_steps == 4 and spec.version == "1.2.0" and spec.allowed_roles == ("admin",)


# ==================== 权限 / 执行 / 日志 / 评测 ====================
def test_skill_runner_enforces_role_whitelist_and_logs(tmp_path):
    """普通用户被管理员专属技能拒绝；授权技能只绑定白名单工具，越权调用被拒并落库评估。"""
    _write_skill(tmp_path, "admin-only", roles="admin")
    _write_skill(tmp_path, "custom-demo")
    registry = SkillRegistry(tool_registry=domain_registry(), roots=[(tmp_path, "custom")])
    llm = FakeSkillLlm(tool_calls=[
        {"id": "tc-1", "name": "query_low_stock", "args": {}},
        {"id": "tc-2", "name": "search_goods", "args": {"keyword": "充电器"}},  # 不在白名单
    ])
    runner = SkillRunner(registry=registry, llm=llm)

    denied_actor = AgentActor(2, "user", "user", f"skill-{uuid4().hex[:10]}")
    try:
        asyncio.run(runner.run("admin-only", "测试", denied_actor))
    except SkillPermissionError as exc:
        assert "无权使用技能" in str(exc)
    else:
        raise AssertionError("普通用户不应能执行 admin-only 技能")
    density = recent_executions("admin-only", limit=5)
    assert density and density[0]["status"] == "denied"

    admin_actor = AgentActor(1, "admin", "admin", f"skill-{uuid4().hex[:10]}")
    registry2 = SkillRegistry(tool_registry=domain_registry(), roots=[(tmp_path, "custom")])
    result = asyncio.run(SkillRunner(registry=registry2, llm=llm).run("custom-demo", "哪些商品库存不足", admin_actor))
    assert result["status"] == "done"
    assert result["toolsUsed"] == ["query_low_stock"]
    assert llm.bound_names == ["query_low_stock"]  # 只有白名单工具被绑定给模型
    assert [step["status"] for step in result["steps"]] == ["done", "denied"]
    assert result["answer"].startswith("库存分析结论")
    assert result["skill"]["name"] == "custom-demo" and result["budget"]["usedSteps"] == 2

    rows = recent_executions("custom-demo", limit=5)
    row = next(item for item in rows if item["executionId"] == result["executionId"])
    assert row["status"] == "done" and row["toolsUsed"] == ["query_low_stock"] and row["userId"] == 1
    with engine.connect() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM ai_skill_execution WHERE execution_id = :eid"),
                             {"eid": result["executionId"]}).scalar()
    assert count == 1

    stats = skill_stats("custom-demo")
    assert stats["total"] >= 1 and stats["succeeded"] >= 1 and stats["successRate"] > 0
    assert {"tool": "query_low_stock", "count": 1} in stats["toolUsage"]
    assert any(item["skill"] == "custom-demo" for item in stats["skills"])


def test_skill_runner_step_budget_and_missing_tool(monkeypatch):
    """步数预算耗尽记为 error 并写入执行日志；未注册技能抛 LookupError。"""
    registry = get_skill_registry()
    runner = SkillRunner(registry=registry, llm=FakeSkillLlm())
    actor = AgentActor(1, "admin", "admin", f"skill-{uuid4().hex[:10]}")
    try:
        asyncio.run(runner.run("no-such-skill", "测试", actor))
    except LookupError as exc:
        assert "不存在" in str(exc)
    else:
        raise AssertionError("不存在的技能应抛 LookupError")

    class LoopLlm:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return AIMessage(content="", tool_calls=[{"id": "loop", "name": "query_low_stock", "args": {}}])

    result_holder = {}

    async def _run_loop():
        try:
            await SkillRunner(registry=registry, llm=LoopLlm()).run("inventory-analysis", "循环调用", actor)
        except Exception as exc:  # SkillRunError
            result_holder["error"] = str(exc)

    asyncio.run(_run_loop())
    assert "步数超限" in result_holder.get("error", "")
    latest = recent_executions("inventory-analysis", limit=5)[0]
    assert latest["status"] == "error" and "步数超限" in latest["error"]


# ==================== API ====================
def test_skill_api_list_detail_match_and_admin_reload(client, admin_headers, user_headers):
    """列表/详情/匹配对登录用户开放；重载与评估接口仅管理员可用。"""
    resp = client.get("/agent/skills", headers=user_headers)
    assert resp.json()["code"] == 200
    data = resp.json()["data"]
    assert data["total"] == 3 and data["errors"] == []
    assert {item["name"] for item in data["skills"]} == set(BUILTIN_NAMES)
    assert all(item["allowed"] is True for item in data["skills"])

    detail = client.get("/agent/skills/inventory-analysis", headers=user_headers).json()
    assert detail["code"] == 200 and "## 执行步骤" in detail["data"]["instructions"]
    assert detail["data"]["localTools"]

    missing = client.get("/agent/skills/not-exists", headers=user_headers).json()
    assert missing["code"] == 404

    matched = client.post("/agent/skills/match", json={"question": "哪些商品库存不足，需要补货"}, headers=user_headers)
    assert matched.json()["code"] == 200
    assert matched.json()["data"]["matches"][0]["skill"]["name"] == "inventory-analysis"

    assert client.post("/agent/skills/reload", headers=user_headers).status_code == 403
    reloaded = client.post("/agent/skills/reload", headers=admin_headers).json()
    assert reloaded["code"] == 200 and reloaded["data"]["total"] == 3

    assert client.get("/agent/skills/eval/summary", headers=user_headers).status_code == 403
    assert client.get("/agent/skills/executions", headers=user_headers).status_code == 403
    assert client.get("/agent/skills/inventory-analysis/stats", headers=user_headers).status_code == 403
    summary = client.get("/agent/skills/eval/summary", headers=admin_headers).json()
    assert summary["code"] == 200 and "skills" in summary["data"]


def test_skill_run_api_success_and_permission_denied(client, user_headers, admin_headers, monkeypatch, tmp_path):
    """POST /agent/skills/{name}/run：授权用户执行成功并落库；管理员专属技能对普通用户返回 403。"""
    llm = FakeSkillLlm(answer="低库存清单见表格。")
    runner = SkillRunner(registry=get_skill_registry(), llm=llm)
    monkeypatch.setattr("routers.skills.get_skill_runner", lambda: runner)

    resp = client.post("/agent/skills/inventory-analysis/run",
                       json={"question": "哪些商品库存不足？", "sessionId": "skill-api-1"},
                       headers=user_headers).json()
    assert resp["code"] == 200, resp
    data = resp["data"]
    assert data["status"] == "done" and data["toolsUsed"] == ["query_low_stock"]
    assert data["answer"] == "低库存清单见表格。" and data["executionId"].startswith("skill-")

    executions = client.get("/agent/skills/executions?skill=inventory-analysis", headers=admin_headers).json()
    assert any(item["executionId"] == data["executionId"] for item in executions["data"]["executions"])
    stats = client.get("/agent/skills/inventory-analysis/stats", headers=admin_headers).json()
    assert stats["data"]["succeeded"] >= 1

    # 未知技能
    not_found = client.post("/agent/skills/not-exists/run", json={"question": "测试"}, headers=user_headers).json()
    assert not_found["code"] == 404

    # 管理员专属技能：普通用户 403，且被记录为 denied
    _write_skill(tmp_path, "admin-only", roles="admin")
    custom_registry = SkillRegistry(tool_registry=domain_registry(), roots=[(tmp_path, "custom")])
    monkeypatch.setattr("routers.skills.get_skill_registry", lambda: custom_registry)
    monkeypatch.setattr("routers.skills.get_skill_runner",
                        lambda: SkillRunner(registry=custom_registry, llm=FakeSkillLlm()))
    denied = client.post("/agent/skills/admin-only/run", json={"question": "测试"}, headers=user_headers).json()
    assert denied["code"] == 403 and "无权使用技能" in denied["msg"]
    ok_resp = client.post("/agent/skills/admin-only/run", json={"question": "测试"}, headers=admin_headers).json()
    assert ok_resp["code"] == 200 and ok_resp["data"]["status"] == "done"


# ==================== /agent/chat 可选 skill 接入 ====================
class FakeMainAgent:
    def __init__(self, events):
        self.events = events

    async def astream(self, _inp, stream_mode=None):
        from langchain_core.messages import AIMessageChunk, ToolMessage

        yield ("messages", (AIMessageChunk(content="", tool_call_chunks=[
            {"id": "tc-skill", "name": "inventory_agent", "args": ""}
        ]), {}))
        # 模拟专家内部工具事件冒泡：经同一 events 队列进入 SSE 时间线与 Skill 执行日志
        self.events.put_nowait({"type": "step", "step": {
            "type": "tool", "agent": "inventory_agent", "label": "库存查询专家",
            "key": "skill-tc:tool:1", "text": "库存查询专家完成低库存预警",
            "status": "done", "tool": "query_low_stock", "result": "低库存清单", "duration": 0.01,
        }})
        yield ("messages", (ToolMessage(content="低库存分析完成", tool_call_id="tc-skill", name="inventory_agent"), {}))
        yield ("messages", (AIMessageChunk(content="按库存分析技能完成诊断。"), {}))


def _collect_frames(session_id, question, actor, **kwargs):
    async def _run():
        frames = []
        async for frame in stream_chat(session_id, [{"role": "user", "content": question}], actor, **kwargs):
            frames.append(frame)
        return frames

    frames = asyncio.run(_run())
    events, payloads = [], []
    for frame in frames:
        lines = frame.strip().split("\n")
        events.append(lines[0].split(": ", 1)[1])
        payloads.append(json.loads(lines[1].split(": ", 1)[1]))
    return events, payloads


def test_chat_with_skill_injects_context_and_logs_execution(monkeypatch):
    """指定 skill 时注入 Skill 上下文、固定走 LangGraph 引擎，done 帧带 skill 并写入执行日志。"""
    captured = {}

    def fake_factory(events, question=None, skill=None):
        captured["skill"] = skill
        captured["question"] = question
        return FakeMainAgent(events)

    monkeypatch.setattr("agent.graphs.supervisor_graph.build_main_agent", fake_factory)
    runtime = HarnessRuntime(dispatcher=RuntimeDispatcher({LANGGRAPH: LangGraphEngine()}))
    monkeypatch.setattr("routers.agent.get_harness_runtime", lambda: runtime)
    actor = AgentActor(1, "admin", "admin", f"chat-skill-{uuid4().hex[:10]}")
    events, payloads = _collect_frames(
        actor.session_id, "各仓库库存分布如何？", actor, skill="inventory-analysis",
    )
    assert "error" not in events and "done" in events
    done = payloads[events.index("done")]
    assert done["skill"] == "inventory-analysis" and done["engine"] == LANGGRAPH
    assert captured["skill"] is not None and captured["skill"].name == "inventory-analysis"
    assert "库存分析与异常诊断" in captured["skill"].instructions
    assert "".join(p["content"] for e, p in zip(events, payloads) if e == "token") == "按库存分析技能完成诊断。"

    latest = next(row for row in recent_executions("inventory-analysis", limit=10)
                  if row["sessionId"] == actor.session_id)
    assert latest["status"] == "done"
    assert latest["toolsUsed"] == ["query_low_stock"]


def test_chat_with_unknown_or_forbidden_skill_returns_error_event(monkeypatch, tmp_path):
    """不存在的技能或无权使用的技能：SSE 返回 error 帧，不进入模型执行；越权写 denied 日志。"""
    runtime = HarnessRuntime(dispatcher=RuntimeDispatcher({LANGGRAPH: LangGraphEngine()}))
    monkeypatch.setattr("routers.agent.get_harness_runtime", lambda: runtime)
    actor = AgentActor(1, "admin", "admin", f"chat-bad-{uuid4().hex[:10]}")
    events, payloads = _collect_frames(actor.session_id, "查库存", actor, skill="no-such-skill")
    assert "error" in events
    assert "不存在" in next(p["msg"] for e, p in zip(events, payloads) if e == "error")

    _write_skill(tmp_path, "admin-only", roles="admin")
    custom_registry = SkillRegistry(tool_registry=domain_registry(), roots=[(tmp_path, "custom")])
    monkeypatch.setattr("agent.skills.get_skill_registry", lambda: custom_registry)
    user_actor = AgentActor(2, "user", "user", f"chat-deny-{uuid4().hex[:10]}")
    events, payloads = _collect_frames(user_actor.session_id, "查库存", user_actor, skill="admin-only")
    assert "error" in events
    assert "无权使用技能" in next(p["msg"] for e, p in zip(events, payloads) if e == "error")
    rows = recent_executions("admin-only", limit=10)
    assert any(row["sessionId"] == user_actor.session_id and row["status"] == "denied" for row in rows)


def test_skill_routing_forced_to_langgraph():
    """Skill 路由口径：启用 skill 时即使是探索型问题也固定走 LangGraph，不指定时行为不变。"""
    from agent.harness.dispatcher import NATIVE, classify_task

    question = "各仓库库存分布如何？"
    assert classify_task(question) == NATIVE
    assert classify_task(question, skill=True) == LANGGRAPH
    assert classify_task(question, mode=LANGGRAPH) == LANGGRAPH
