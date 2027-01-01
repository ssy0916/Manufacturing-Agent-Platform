"""推理链路韧性组件：超时/重试策略、令牌桶限流与并发控制。"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Awaitable, Callable


class RetryableError(RuntimeError):
    """可重试的外部服务错误（超时、连接中断、5xx、临时格式异常）。"""


@dataclass(frozen=True)
class RetryPolicy:
    """外部模型调用重试策略。

    - timeout_seconds：单次尝试超时；
    - max_attempts：包含首次尝试在内的最大次数（1 表示不重试）；
    - base_delay_seconds / max_delay_seconds：指数退避基数与上限；
    - jitter_ratio：退避时间抖动比例，避免大量请求同一时刻重试造成二次尖峰。
    """

    timeout_seconds: float = 15.0
    max_attempts: int = 3
    base_delay_seconds: float = 0.2
    max_delay_seconds: float = 2.0
    jitter_ratio: float = 0.1

    def delay_for(self, attempt: int, random_value: float = 0.0) -> float:
        """第 attempt 次失败后的退避秒数（attempt 从 1 开始）。"""
        raw = min(self.max_delay_seconds, self.base_delay_seconds * (2 ** max(0, attempt - 1)))
        jitter = raw * self.jitter_ratio * max(0.0, min(1.0, random_value) * 2 - 1)
        return max(0.0, raw + jitter)


@dataclass
class RetryStats:
    attempts: int = 0
    failures: int = 0
    retries: int = 0
    total_backoff_seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "attempts": self.attempts,
            "failures": self.failures,
            "retries": self.retries,
            "totalBackoffMs": round(self.total_backoff_seconds * 1000, 2),
        }


async def retry_async(
    operation: Callable[[], Awaitable[Any]],
    policy: RetryPolicy,
    *,
    retry_if: Callable[[Exception], bool] | None = None,
    on_retry: Callable[[int, Exception, float], None] | None = None,
    stats: RetryStats | None = None,
) -> Any:
    """执行异步操作并按策略重试；记录尝试次数/失败/退避耗时到 stats。"""
    sink = stats if stats is not None else RetryStats()
    last_exc: Exception | None = None
    for attempt in range(1, max(1, policy.max_attempts) + 1):
        sink.attempts += 1
        try:
            return await asyncio.wait_for(operation(), timeout=policy.timeout_seconds)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - 统一分类后决定是否重试
            last_exc = exc
            sink.failures += 1
            retryable = retry_if(exc) if retry_if is not None else isinstance(exc, (TimeoutError, asyncio.TimeoutError, RetryableError, OSError))
            if not retryable or attempt >= policy.max_attempts:
                raise
            delay = policy.delay_for(attempt)
            sink.retries += 1
            sink.total_backoff_seconds += delay
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            if delay > 0:
                await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc


class AsyncRateLimiter:
    """令牌桶限流器：按固定速率补充令牌，超出容量的突发请求排队等待。"""

    def __init__(self, rate_per_second: float, burst: int | None = None):
        self.rate = max(0.001, float(rate_per_second))
        self.capacity = max(1.0, float(burst if burst is not None else max(1, int(self.rate))))
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()
        self.total_wait_seconds = 0.0
        self.acquired = 0

    async def acquire(self) -> float:
        """获取一个令牌，返回实际等待秒数。"""
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._updated
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            self._updated = now
            wait = 0.0
            if self._tokens < 1.0:
                wait = (1.0 - self._tokens) / self.rate
                self._tokens = 0.0
                self._updated = now + wait
            else:
                self._tokens -= 1.0
            self.total_wait_seconds += wait
            self.acquired += 1
        if wait > 0:
            await asyncio.sleep(wait)
        return wait


class ConcurrencyController:
    """并发信号量 + 令牌桶限流组合，统计排队等待、活跃数与拒绝数。"""

    def __init__(self, max_concurrency: int = 8, rate_per_second: float | None = None, burst: int | None = None):
        self.max_concurrency = max(1, int(max_concurrency))
        self.semaphore = asyncio.Semaphore(self.max_concurrency)
        self.limiter = AsyncRateLimiter(rate_per_second, burst) if rate_per_second else None
        self.active = 0
        self.peak_active = 0
        self.queue_wait_seconds: list[float] = []
        self.completed = 0

    @asynccontextmanager
    async def slot(self):
        started = time.monotonic()
        rate_wait = await self.limiter.acquire() if self.limiter is not None else 0.0
        await self.semaphore.acquire()
        acquired = time.monotonic()
        self.queue_wait_seconds.append(acquired - started)
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        try:
            yield {"queueWaitMs": round((acquired - started) * 1000, 3), "rateLimitWaitMs": round(rate_wait * 1000, 3)}
        finally:
            self.active -= 1
            self.completed += 1
            self.semaphore.release()

    def stats(self) -> dict[str, Any]:
        waits = self.queue_wait_seconds
        return {
            "maxConcurrency": self.max_concurrency,
            "peakActive": self.peak_active,
            "completed": self.completed,
            "rateLimitRps": self.limiter.rate if self.limiter else None,
            "rateLimitWaitMs": round(self.limiter.total_wait_seconds * 1000, 3) if self.limiter else 0.0,
            "avgQueueWaitMs": round(sum(waits) / len(waits) * 1000, 3) if waits else 0.0,
            "maxQueueWaitMs": round(max(waits) * 1000, 3) if waits else 0.0,
        }
