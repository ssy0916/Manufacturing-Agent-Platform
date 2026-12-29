"""阶段 2：Harness 评测集（路由/参数/成功率/预算/摘要）与 MCP 双轨权限测试。"""

import asyncio
import json
from uuid import uuid4

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from sqlalchemy import text

from agent.context import AgentActor, reset_agent_context, set_agent_context
from agent.harness import (
    BudgetGuard,
    ContextEngine,
    HarnessRuntime,
    LANGGRAPH,
    NATIVE,
    RuntimeDispatcher,
    classify_task,
)
from agent.harness.engines import LangGraphEngine, NativeLoopEngine
from agent.mcp import LocalMcpClient, ToolRegistry, ToolSpec, shared_registry
from agent.mcp.local_server import build_local_mcp_server
from core.database import engine
from routers.agent import stream_chat


# ==================== 评测集 1：路由准确率 ====================
ROUTING_CASES = [
    ("哪些商品库存不足，需要补货？", NATIVE),
    ("各仓库库存分布如何？", NATIVE),
    ("查询一下库存冻结情况", NATIVE),
    ("搜索快充充电器", NATIVE),
    ("帮我代建一张入库单草稿", LANGGRAPH),
    ("创建出库单草稿并提醒人工审核", LANGGRAPH),
    ("库存不足时补货并评估对生产计划的影响", LANGGRAPH),
    ("先查库存再建入库单", LANGGRAPH),
    ("需要审批的采购流程怎么处理", LANGGRAPH),
    ("数据线最近一个月的出入库趋势是什么", NATIVE),
]


def test_eval_routing_accuracy():
    """路由准确率评测：标注样本集上全部命中且结果可复现。"""
    correct = sum(1 for question, expected in ROUTING_CASES
                  if classify_task(question, global_mode="auto") == expected)
    accuracy = correct / len(ROUTING_CASES)
    assert accuracy == 1.0, f"路由准确率 {accuracy:.2f} 低于 1.0"
    # 全局开关可覆盖自动路由（方案待确认决策：两者都支持）
    assert classify_task("各仓库库存分布如何？", global_mode="langgraph") == LANGGRAPH
    assert classify_task("创建入库单草稿", mode="native") == NATIVE


# ==================== 评测集 2：工具参数正确率 ====================
PARAM_CASES = [
    ("search_goods", {"keyword": "充电器"}),
    ("query_inventory", {"goods_name": "快充充电器", "warehouse_name": "中央仓"}),
    ("query_stock_in", {"keyword": "RK2026"}),
    ("query_low_stock", {}),
    ("stats_in_out_trend", {}),
    ("create_stock_in_draft", {
        "warehouse_name": "中央仓", "in_type": 4, "supplier_name": "",
        "items_json": '[{"goods_name":"快充充电器","qty":1,"location_code":"A-01-01"}]',
    }),
]


def test_eval_tool_parameter_correctness():
    """工具参数正确率评测：样例参数通过原 @tool args_schema 校验。"""
    registry = shared_registry()
    correct = 0
    for name, args in PARAM_CASES:
        spec = registry.get(name)
        assert spec is not None and spec.source == "local"
        tool_obj = next(t for t in registry.local_tools() if t.name == name)
        try:
            tool_obj.args_schema.model_validate(args)
            correct += 1
        except Exception:
            pass
    assert correct / len(PARAM_CASES) == 1.0
    # 注册清单与权限矩阵一一对应，均为 16 个本地业务工具
    assert len(registry.list_specs(source="local")) == 16


# ==================== 评测集 3：Token 预算与滚动摘要 ====================
def test_eval_context_budget_and_rolling_summary():
    """长历史下摘要截断、最近消息保留、预算不超限。"""
    history = [{"role": "user" if i % 2 == 0 else "assistant",
                "content": f"第{i}轮问题：查询库存情况 " * 20} for i in range(20)]
    ctx = ContextEngine()
    summary = ctx.prepare(history)
    assert "更早对话共 8 条" in summary
    assert len(summary) <= ctx.budget.summary_char_limit
    messages = ctx.build_messages(history, "各仓库库存分布如何？")
    assert messages[0]["role"] == "system"
    assert len(messages) <= ctx.budget.keep_recent_messages + 2
    assert messages[-1] == {"role": "user", "content": "各仓库库存分布如何？"}

    budget = BudgetGuard(max_steps=2, max_tokens=10, max_seconds=60)
    assert budget.allow_step() and budget.allow_step()
    assert not budget.allow_step()
    assert budget.consume_tokens(6) and not budget.consume_tokens(6)
    assert budget.exhausted


class FakeMainAgent:
    """无 LLM 主管替身，用于评测任务成功率与 SSE 协议一致性。"""

    def __init__(self, events):
        self.events = events

    async def astream(self, _inp, stream_mode=None):
        yield ("messages", (AIMessageChunk(content="", tool_call_chunks=[
            {"id": "tc-eval", "name": "inventory_agent", "args": ""}
        ]), {}))
        yield ("messages", (ToolMessage(content="库存充足", tool_call_id="tc-eval", name="inventory_agent"), {}))
        yield ("messages", (AIMessageChunk(content="库存充足。"), {}))


class FakeBoundLlm:
    """无网络 ReAct 替身：第一轮调一个只读工具，第二轮给最终答案。"""

    def __init__(self):
        self.calls = 0

    async def ainvoke(self, messages):
        self.calls += 1
        if self.calls == 1:
            return AIMessage(content="", tool_calls=[{
                "id": "native-tc-1", "name": "query_low_stock", "args": {}
            }])
        return AIMessage(content="低库存分析完成。")

    def bind_tools(self, tools):
        names = {t.name for t in tools}
        assert names and "create_stock_in_draft" not in names
        return self


def test_eval_task_success_and_sse_protocol_both_modes(monkeypatch):
    """两种引擎在同一问题上跑通并产出相同 SSE 帧格式（step/token/done/error）。"""
    monkeypatch.setattr("agent.graphs.supervisor_graph.build_main_agent", lambda q: FakeMainAgent(q))
    actor = AgentActor(1, "admin", "admin", f"eval-{uuid4().hex[:12]}")
    token = set_agent_context(actor)
    try:
        dispatcher = RuntimeDispatcher({LANGGRAPH: LangGraphEngine(), NATIVE: NativeLoopEngine(FakeBoundLlm())})
        runtime = HarnessRuntime(dispatcher=dispatcher)

        async def _run(mode):
            events = asyncio.Queue()
            answer = await runtime.run(
                session_id=f"eval-{uuid4().hex[:12]}", question="各仓库库存分布如何？",
                history=[], actor=actor, events=events, mode=mode,
            )
            items = []
            while not events.empty():
                items.append(events.get_nowait())
            return answer, items

        for mode in (LANGGRAPH, NATIVE):
            answer, items = asyncio.run(_run(mode))
            assert "库存" in answer
            types = {e["type"] for e in items}
            assert {"meta", "step", "token", "end"}.issubset(types)
            assert "error" not in types
            assert all(e["step"]["status"] in {"running", "done", "error"} for e in items if e["type"] == "step")
    finally:
        reset_agent_context(token)


def test_stream_chat_preserves_sse_frame_format_and_done_fields(monkeypatch):
    """端到端 SSE 生成器：帧格式不变，done 帧附 engine/traceId，聊天记录仍落库。"""
    actor = AgentActor(1, "admin", "admin", f"sse-{uuid4().hex[:12]}")
    token = set_agent_context(actor)
    runtime = HarnessRuntime(dispatcher=RuntimeDispatcher({
        LANGGRAPH: LangGraphEngine(), NATIVE: NativeLoopEngine(FakeBoundLlm()),
    }))
    monkeypatch.setattr("routers.agent.get_harness_runtime", lambda: runtime)
    monkeypatch.setattr("agent.graphs.supervisor_graph.build_main_agent", lambda q: FakeMainAgent(q))
    try:
        async def _collect():
            frames = []
            async for frame in stream_chat(
                actor.session_id, [{"role": "user", "content": "各仓库库存分布如何？"}],
                actor, mode=LANGGRAPH,
            ):
                frames.append(frame)
            return frames

        frames = asyncio.run(_collect())
        events, payloads = [], []
        for frame in frames:
            lines = frame.strip().split("\n")
            events.append(lines[0].split(": ", 1)[1])
            payloads.append(json.loads(lines[1].split(": ", 1)[1]))
        assert "step" in events and "token" in events and "done" in events
        assert "error" not in events
        done = payloads[events.index("done")]
        assert done["engine"] == LANGGRAPH and done["traceId"]
        steps = [p for e, p in zip(events, payloads) if e == "step"]
        assert steps[0]["type"] == "plan" and steps[0]["status"] == "running"
        assert steps[1]["type"] == "plan" and steps[1]["status"] == "done"
        assert steps[-1]["type"] == "summary" and steps[-1]["status"] == "done"
    finally:
        reset_agent_context(token)


# ==================== MCP 双轨与权限 ====================
def test_tool_registry_and_local_mcp_server_security():
    """本地 MCP Server 不含高风险工具；远程工具未登记权限矩阵默认拒绝。"""
    server = build_local_mcp_server()
    names = set(server._tool_manager._tools.keys())
    assert {"recognize_document", "query_low_stock", "stats_inventory_structure"}.issubset(names)
    from agent.permissions import FORBIDDEN_AI_ACTIONS
    assert names.isdisjoint(FORBIDDEN_AI_ACTIONS)

    registry = ToolRegistry()
    registry.register_remote(ToolSpec(name="unknown_remote_tool", description="test", input_schema={}))
    token = set_agent_context(AgentActor(1, "admin", "admin", "mcp-test"))
    try:
        denied = asyncio.run(registry.invoke("unknown_remote_tool", {}))
    except PermissionError as exc:
        denied = str(exc)
    finally:
        reset_agent_context(token)
    assert "未登记" in str(denied)
    with engine.connect() as conn:
        assert conn.execute(text(
            "SELECT COUNT(*) FROM ai_tool_audit WHERE tool_name = 'unknown_remote_tool' AND allowed = 0"
        )).scalar() >= 1

    client = LocalMcpClient(shared_registry())
    assert len(asyncio.run(client.list_tools())) == 16
