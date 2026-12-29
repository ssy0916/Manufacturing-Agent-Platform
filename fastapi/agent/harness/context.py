"""
Context Engine：会话 / 任务 / 能力 / 结果四层上下文治理（阶段 2）。

==================== 解决什么问题 ====================
旧版主管历史全量读取，没有 Token 预算与滚动摘要，长会话会持续膨胀。
本模块提供确定性的历史压缩：保留最近 N 条原文，更早历史折叠为滚动摘要，
既限制上下文预算，又保证评测可复现（不依赖额外 LLM 调用生成摘要）。

==================== 四层边界 ====================
1. 会话上下文：本模块裁剪后的 user/assistant 历史；
2. 任务上下文：专家仍只接收主管改写的 query（由 agents.py 保证）；
3. 能力上下文：主管只见专家工具，NativeLoop 只见 READ 风险工具；
4. 结果上下文：工具结果限量返回，主管只拿专家摘要，不拿内部轨迹。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContextBudget:
    """上下文预算（以字符数近似估算 Token，避免引入额外分词依赖）。"""

    keep_recent_messages: int = 12   # 最近原文消息条数
    summary_char_limit: int = 400    # 滚动摘要最大字符数
    message_char_limit: int = 2000   # 单条消息最大字符数


class ContextEngine:
    """四层上下文装配与滚动摘要。"""

    def __init__(self, budget: ContextBudget | None = None):
        self.budget = budget or ContextBudget()

    def prepare(self, history: list[dict]) -> str:
        """生成滚动摘要文本（确定性规则，供追踪与评测记录）。"""
        if not history:
            return ""
        keep = self.budget.keep_recent_messages
        older = history[:-keep] if len(history) > keep else []
        if not older:
            return ""
        lines = [
            f"{'用户' if m.get('role') == 'user' else '助手'}: {str(m.get('content', ''))[:60]}"
            for m in older
        ]
        summary = f"更早对话共 {len(older)} 条：" + "；".join(lines)
        return summary[:self.budget.summary_char_limit]

    def build_messages(self, history: list[dict], question: str) -> list[dict]:
        """组装发送给主管的消息列表：滚动摘要 + 最近原文（保证最后一条是本轮问题）。"""
        summary = self.prepare(history)
        recent = history[-self.budget.keep_recent_messages:]
        messages: list[dict] = []
        if summary:
            messages.append({"role": "system", "content": f"会话历史摘要（仅供背景参考）：{summary}"})
        for msg in recent:
            content = str(msg.get("content", ""))[:self.budget.message_char_limit]
            messages.append({"role": msg.get("role", "user"), "content": content})
        if not messages or messages[-1].get("content") != question:
            messages.append({"role": "user", "content": question[:self.budget.message_char_limit]})
        return messages
