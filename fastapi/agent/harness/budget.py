"""
Budget Guard：步数、Token 与超时预算（阶段 2 Harness 共享组件）。

LangGraphEngine 与 NativeLoopEngine 共用同一预算实例，避免两套执行链路各写一份
限流逻辑；预算耗尽时由引擎发出可读错误事件，不直接暴露堆栈。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class BudgetGuard:
    """单轮执行的步数 / Token / 时间预算。"""

    max_steps: int = 80
    max_tokens: int = 16000
    max_seconds: float = 120.0
    started_at: float = field(default_factory=time.perf_counter)
    used_steps: int = 0
    used_tokens: int = 0

    def allow_step(self) -> bool:
        """检查并占用一个步骤；同时校验绝对超时。"""
        if self.used_steps >= self.max_steps or self.expired:
            return False
        self.used_steps += 1
        return True

    def consume_tokens(self, count: int) -> bool:
        """累计 Token 消耗，超限返回 False。"""
        self.used_tokens += max(0, count)
        return self.used_tokens <= self.max_tokens

    @property
    def expired(self) -> bool:
        return time.perf_counter() - self.started_at >= self.max_seconds

    @property
    def exhausted(self) -> bool:
        return self.used_steps >= self.max_steps or self.used_tokens > self.max_tokens or self.expired

    def snapshot(self) -> dict:
        return {
            "usedSteps": self.used_steps,
            "maxSteps": self.max_steps,
            "usedTokens": self.used_tokens,
            "maxTokens": self.max_tokens,
            "elapsed": round(time.perf_counter() - self.started_at, 2),
        }
