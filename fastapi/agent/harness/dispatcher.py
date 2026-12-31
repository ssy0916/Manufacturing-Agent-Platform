"""
Runtime Dispatcher：按任务特征选择执行引擎（Harness 内部策略路由器）。

==================== 裁决口径 ====================
Dispatcher 是 Harness 内部的路由器，不与 LangGraph / Harness 并列：
- 有明确业务 SOP / 需要人工审批挂起 / 跨领域协同 → LangGraphEngine；
- 开放式查询、动态工具探索 → NativeLoopEngine（轻量 ReAct 循环）。
两条链路共享同一 Policy、MCP Client、Trajectory、Budget、SSE 协议。

模式粒度：支持按请求任务类型自动路由（默认，方案推荐），也支持全局配置开关
settings.harness_dispatcher_mode 与单请求显式 mode 覆盖，三者不冲突。
"""

from __future__ import annotations

from core.config import settings

LANGGRAPH = "langgraph"
NATIVE = "native"

# 需要状态机、审批或跨专家协同的确定性特征（评测集可复现）
_SOP_KEYWORDS = (
    "草稿", "建单", "创建", "生成入库单", "生成出库单", "审批", "确认", "补货建议",
    "协同", "跨专家", "跨领域", "流程", "先查", "再建", "采购", "生产", "挂起",
)
# 开放式探索/只读查询特征
_EXPLORE_KEYWORDS = (
    "有哪些", "多少", "趋势", "分布", "统计", "查询", "查一下", "搜索",
    "为什么", "分析", "结构", "流水", "预警", "库存不足",
)


def classify_task(
    question: str,
    *,
    mode: str | None = None,
    global_mode: str | None = None,
    skill: str | bool | None = None,
) -> str:
    """返回执行引擎标识：显式 mode > 全局配置 > Skill 固定 SOP > 任务特征自动路由。"""
    if mode and mode != "auto":
        return mode if mode in (LANGGRAPH, NATIVE) else LANGGRAPH
    configured = global_mode if global_mode is not None else settings.harness_dispatcher_mode
    if configured and configured != "auto":
        return configured if configured in (LANGGRAPH, NATIVE) else LANGGRAPH
    if skill:
        # 启用 Skill = 明确的业务 SOP，固定走有状态链路（Checkpointer + 审批 + 轨迹）；
        # 避免被「有哪些 / 分析」等探索关键词误路由到 NativeLoop，绕过 Skill 约束。
        return LANGGRAPH
    text = str(question or "")
    if any(kw in text for kw in _SOP_KEYWORDS):
        return LANGGRAPH
    if any(kw in text for kw in _EXPLORE_KEYWORDS):
        return NATIVE
    return LANGGRAPH  # 语义不明时保守走有状态主管链路


class RuntimeDispatcher:
    """持有引擎实例并按任务特征选择（引擎在 runtime.py 注入）。"""

    def __init__(self, engines: dict[str, object]):
        self.engines = engines

    def select(self, question: str, *, mode: str | None = None, global_mode: str | None = None,
               skill: str | bool | None = None):
        name = classify_task(question, mode=mode, global_mode=global_mode, skill=skill)
        return name, self.engines[name]
