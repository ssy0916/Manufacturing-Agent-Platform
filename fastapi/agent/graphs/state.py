"""
LangGraph 主管状态定义（TypedDict + add_messages 累加器）。

==================== 状态分层 ====================
- messages：主管对话消息，由 add_messages 归约器按消息 id 追加，配合 Checkpointer 持久化；
- history：路由层从聊天表读取的 user/assistant 历史，经 ContextEngine 预算裁剪后注入；
- question：本轮用户问题（专家分派时的最小任务上下文来源）；
- route / answer：条件边路由结果与主管最终答复；
- steps：本轮产生的标准化步骤事件（供轨迹落库与评测）；
- needs_approval / approval_result： interrupt() 审批挂起与恢复结果；
- trace_id / engine：全链路观测标识与执行引擎（langgraph / native）。

与现有架构的关系：状态对象只承载“图内流转的数据”，用户身份仍由 agent/context.py
的 ContextVar 透传，不由 State 传递 user_id/role，防止模型或图状态伪造权限身份。
"""

from typing import Annotated, TypedDict

from langgraph.graph import add_messages


class AgentState(TypedDict, total=False):
    """主管 StateGraph 的共享状态（total=False 允许节点只返回增量字段）。"""

    messages: Annotated[list, add_messages]  # LangGraph 消息累加器
    history: list[dict]                      # 会话历史（经 Token 预算/滚动摘要处理）
    question: str                            # 本轮用户问题
    session_id: str                          # 会话标识（确认令牌与 Checkpointer thread_id 绑定）
    route: str                               # 条件边选择的下一节点
    answer: str                              # 主管最终答复文本
    steps: list[dict]                        # 标准化 step 事件
    needs_approval: bool                     # 是否需要人工审批挂起
    approval_request: dict | None            # 挂起前签发的确认请求（含 confirmToken/明细/过期时间）
    approval_status: str                     # approved / cancelled / denied
    approval_result: dict | None             # interrupt() 恢复后的审批决策
    trace_id: str                            # 全链路 trace 标识
    engine: str                              # 执行引擎标识
    context_summary: str                     # 滚动摘要（阶段 2 ContextEngine 产出）
    iteration: int                           # 图内迭代计数（预算约束）
