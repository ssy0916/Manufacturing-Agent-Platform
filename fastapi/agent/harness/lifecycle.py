"""
Harness Lifecycle：plan → act → observe → reflect 共享生命周期与统一事件发射。

两种执行引擎（LangGraphEngine / NativeLoopEngine）共用本模块发射 step/token/end/error，
因此前端看到的 SSE 帧格式完全一致；路由层只负责编号、编码与持久化。
"""

from __future__ import annotations

import asyncio
from enum import Enum

from agent.registry import AGENT_MAP


class Phase(str, Enum):
    """生命周期阶段（审批挂起作为独立等待态）。"""

    PLAN = "plan"
    ACT = "act"
    OBSERVE = "observe"
    REFLECT = "reflect"
    WAITING_APPROVAL = "waiting_approval"
    DONE = "done"
    ERROR = "error"


class Lifecycle:
    """单轮运行的生命周期状态机（记录合法流转，不持有跨请求状态）。"""

    _ALLOWED = {
        Phase.PLAN: {Phase.ACT, Phase.WAITING_APPROVAL, Phase.ERROR},
        Phase.ACT: {Phase.OBSERVE, Phase.DONE, Phase.ERROR},
        Phase.OBSERVE: {Phase.ACT, Phase.REFLECT, Phase.DONE, Phase.ERROR},
        Phase.REFLECT: {Phase.ACT, Phase.DONE, Phase.ERROR},
        Phase.WAITING_APPROVAL: {Phase.ACT, Phase.DONE, Phase.ERROR},
        Phase.DONE: set(),
        Phase.ERROR: set(),
    }

    def __init__(self):
        self.phase = Phase.PLAN
        self.history: list[Phase] = [Phase.PLAN]

    def transition(self, target: Phase) -> None:
        if target not in self._ALLOWED[self.phase]:
            raise RuntimeError(f"非法生命周期流转: {self.phase.value} -> {target.value}")
        self.phase = target
        self.history.append(target)


def emit_step(events: asyncio.Queue | None, step: dict) -> None:
    """推送统一 step 事件（可带 key 供 running/done 同号覆盖）。"""
    if events is not None:
        events.put_nowait({"type": "step", "step": step})


def emit_token(events: asyncio.Queue | None, content: str, agent: str = "main_agent") -> None:
    if events is not None and content:
        events.put_nowait({"type": "token", "agent": agent, "content": content})


def emit_error(events: asyncio.Queue | None, msg: str) -> None:
    if events is not None:
        events.put_nowait({"type": "error", "msg": msg})


def emit_end(events: asyncio.Queue | None) -> None:
    if events is not None:
        events.put_nowait({"type": "end", "end": True})


def dispatch_step(to: str, text: str | None = None, key: str = "", status: str = "running") -> dict:
    """构造主管分派步骤（沿用既有 SSE 字段口径）。"""
    return {
        "type": "dispatch", "agent": "main_agent", "label": "调度主管",
        "text": text or f"分派任务给{AGENT_MAP.get(to, {}).get('label', to)}",
        "status": status, "from": "main_agent", "to": to,
        "key": key or None,
    }
