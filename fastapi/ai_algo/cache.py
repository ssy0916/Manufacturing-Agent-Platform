"""推理结果缓存：线程安全 TTL + LRU，并支持异步 single-flight 合并重复并发请求。

缓存键由请求指纹（文本 / 文件哈希 / 识别方案 / 模型配置）计算 SHA-256 得到，
不缓存异常或人工反馈状态；缓存命中直接返回深拷贝，避免调用方修改污染缓存。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Awaitable, Callable


def fingerprint(payload: dict[str, Any]) -> str:
    """生成稳定缓存键：字典按键排序、内容 UTF-8 编码后取 SHA-256。"""
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    evictions: int = 0
    expirations: int = 0
    coalesced: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
            "expirations": self.expirations,
            "coalesced": self.coalesced,
        }


class InferenceCache:
    """有界 TTL-LRU 缓存；同步与异步调用共享同一存储。"""

    def __init__(self, maxsize: int = 256, ttl_seconds: float = 300.0, clock: Callable[[], float] | None = None):
        self.maxsize = max(1, int(maxsize))
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._clock = clock or time.monotonic
        self._store: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = threading.RLock()
        self._inflight: dict[str, asyncio.Future[Any]] = {}
        self.stats = CacheStats()

    def _expired(self, expires_at: float) -> bool:
        return expires_at <= self._clock()

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.stats.misses += 1
                return None
            expires_at, value = entry
            if self._expired(expires_at):
                self._store.pop(key, None)
                self.stats.expirations += 1
                self.stats.misses += 1
                return None
            self._store.move_to_end(key)
            self.stats.hits += 1
            return copy.deepcopy(value)

    def set(self, key: str, value: Any) -> None:
        if self.ttl_seconds <= 0:
            return
        with self._lock:
            if key in self._store:
                self._store.pop(key)
            elif len(self._store) >= self.maxsize:
                self._store.popitem(last=False)
                self.stats.evictions += 1
            self._store[key] = (self._clock() + self.ttl_seconds, copy.deepcopy(value))

    def clear(self) -> None:
        with self._lock:
            self._store.clear()

    def __len__(self) -> int:
        with self._lock:
            now = self._clock()
            for key in [k for k, (exp, _) in self._store.items() if exp <= now]:
                self._store.pop(key, None)
            return len(self._store)

    async def get_or_compute(self, key: str, compute: Callable[[], Awaitable[Any]]) -> tuple[Any, bool, bool]:
        """异步读取或计算，返回 (value, cache_hit, coalesced)。

        同一 key 的并发 miss 只允许一个协程真正计算，其余等待同一 Future，
        避免缓存击穿时对 OCR / LLM 发起重复请求。
        """
        cached = self.get(key)
        if cached is not None:
            return cached, True, False
        loop = asyncio.get_running_loop()
        with self._lock:
            future = self._inflight.get(key)
            if future is None or future.done():
                future = loop.create_future()
                self._inflight[key] = future
                owner = True
            else:
                owner = False
                self.stats.misses -= 1  # 合并等待不计入新的缓存未命中
                self.stats.coalesced += 1
        if not owner:
            return copy.deepcopy(await future), True, True
        try:
            value = await compute()
            self.set(key, value)
            if not future.done():
                future.set_result(copy.deepcopy(value))
            return value, False, False
        except Exception as exc:  # 失败不写缓存，唤醒等待者重新尝试或向外抛出
            if not future.done():
                future.set_exception(exc)
                future.exception()  # 标记已读取，避免未被 await 时产生告警
            raise
        finally:
            with self._lock:
                if self._inflight.get(key) is future:
                    self._inflight.pop(key, None)
