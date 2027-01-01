"""AI 推理性能优化组件：异步任务池、并发/限流控制、批量 Embedding 流水与订单落库。

本模块提供可复用的运行时组件与性能实验执行器；外部 OCR/LLM/Embedding 延迟可由调用方
注入受控的异步函数（实验中用 sleep 模拟网络等待），本地 PDF 解析、RAG 向量计算、
缓存、并发调度与 SQLite 订单落库均为真实执行。
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from ai_algo.extractors import DocumentParseError
from ai_algo.material_kb import apply_match
from ai_algo.parsing import parse_input_async
from ai_algo.pipeline import RecognitionPipeline
from ai_algo.resilience import ConcurrencyController

_GOODS_BASE_PRICES = {i: round(6.0 + (i % 7) * 4.5, 2) for i in range(1, 22)}


@dataclass
class PerfTask:
    id: str
    source_type: str
    ocr_text: str = ""
    file_name: str = ""
    content_base64: str | None = None
    engine: str | None = None


@dataclass
class TaskRecord:
    taskId: str
    sourceType: str
    submittedAt: float
    acceptedAt: float
    startedAt: float
    completedAt: float
    acceptWaitMs: float = 0.0
    queueWaitMs: float = 0.0
    latencyMs: float = 0.0
    cacheHit: bool = False
    success: bool = True
    itemCount: int = 0
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "taskId": self.taskId, "sourceType": self.sourceType,
            "acceptWaitMs": round(self.acceptWaitMs, 3), "queueWaitMs": round(self.queueWaitMs, 3),
            "latencyMs": round(self.latencyMs, 3), "cacheHit": self.cacheHit, "success": self.success,
            "itemCount": self.itemCount, "error": self.error,
        }


class SQLiteOrderSink:
    """订单草稿落库（独立性能实验库，真实 SQLite 写入，WAL + busy_timeout 支持并发）。"""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._counter = 0

    def reset(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            path = Path(str(self.db_path) + suffix)
            if path.exists():
                path.unlink()
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS perf_order (
                        order_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        doc_id TEXT NOT NULL,
                        item_count INTEGER NOT NULL,
                        total_qty INTEGER NOT NULL,
                        total_amount REAL NOT NULL,
                        create_time TEXT NOT NULL
                    )
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_perf_order_doc ON perf_order(doc_id)")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def write_order(self, doc_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        """按识别明细生成一张销售订单草稿金额并落库（不触碰主业务库与库存）。"""
        total_qty = 0
        total_amount = 0.0
        for item in items or []:
            qty = max(0, int(item.get("qty") or 0))
            gid = item.get("goodsId")
            unit_price = _GOODS_BASE_PRICES.get(int(gid), 12.5) if gid else 12.5
            total_qty += qty
            total_amount += qty * unit_price
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    "INSERT INTO perf_order (doc_id, item_count, total_qty, total_amount, create_time) VALUES (?, ?, ?, ?, ?)",
                    (doc_id, len(items or []), total_qty, round(total_amount, 2), time.strftime("%Y-%m-%d %H:%M:%S")),
                )
                order_id = int(cursor.lastrowid)
        return {"orderId": order_id, "docId": doc_id, "itemCount": len(items or []), "totalAmount": round(total_amount, 2)}

    def count(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM perf_order").fetchone()[0])


def make_simulated_ocr_provider(text_by_filename: dict[str, str], latency_seconds: float) -> Callable[[str, str], Awaitable[str]]:
    """返回图片 OCR 替身：按文件名返回已知文本，并 sleep 模拟 OCR 外部延迟。"""

    async def provider(_content_base64: str, file_name: str) -> str:
        await asyncio.sleep(latency_seconds)
        return text_by_filename.get(file_name, "")

    return provider


class BatchRecognitionRunner:
    """批量识别执行器：支持顺序阻塞、异步队列、并发池、批量 Embedding 与缓存。"""

    def __init__(
        self,
        pipeline: RecognitionPipeline,
        sink: SQLiteOrderSink,
        *,
        ocr_provider: Callable[[str, str], Awaitable[str]] | None = None,
        scheme: str = "llm_rag",
        provider: str = "offline",
    ):
        self.pipeline = pipeline
        self.sink = sink
        self.ocr_provider = ocr_provider
        self.scheme = scheme
        self.provider = provider

    async def _recognize_task(self, task: PerfTask, use_cache: bool) -> dict[str, Any]:
        return await self.pipeline.recognize_async(
            ocr_text=task.ocr_text, file_name=task.file_name, content_base64=task.content_base64,
            engine=task.engine, scheme=self.scheme, provider=self.provider, use_cache=use_cache,
            ocr_provider=self.ocr_provider,
        )

    async def _finish_order(self, task: PerfTask, result: dict[str, Any]) -> int:
        if result.get("cacheHit"):
            return 0  # 缓存命中直接复用首次结果，不重复生成订单（重复请求幂等语义）
        await asyncio.to_thread(self.sink.write_order, task.id, result["items"])
        return len(result["items"])

    async def run_sequential_blocking(self, tasks: list[PerfTask], *, use_cache: bool = False) -> tuple[list[TaskRecord], float]:
        """单任务顺序处理：调用方提交后阻塞等待完成，再提交下一条。"""
        records: list[TaskRecord] = []
        started_all = time.perf_counter()
        for task in tasks:
            submitted = time.perf_counter()
            try:
                result = await self._recognize_task(task, use_cache)
                await self._finish_order(task, result)
                completed = time.perf_counter()
                records.append(TaskRecord(
                    taskId=task.id, sourceType=task.source_type, submittedAt=submitted, acceptedAt=completed,
                    startedAt=submitted, completedAt=completed, acceptWaitMs=(completed - submitted) * 1000,
                    queueWaitMs=0.0, latencyMs=(completed - submitted) * 1000,
                    cacheHit=bool(result.get("cacheHit")), success=True, itemCount=len(result["items"]),
                ))
            except Exception as exc:  # 单任务失败不阻断整批，保留失败记录
                completed = time.perf_counter()
                records.append(TaskRecord(
                    taskId=task.id, sourceType=task.source_type, submittedAt=submitted, acceptedAt=completed,
                    startedAt=submitted, completedAt=completed, acceptWaitMs=(completed - submitted) * 1000,
                    latencyMs=(completed - submitted) * 1000, success=False, error=str(exc)[:200],
                ))
        return records, time.perf_counter() - started_all

    async def run_pool(
        self, tasks: list[PerfTask], *, workers: int, use_cache: bool = False,
        rate_per_second: float | None = None, burst: int | None = None,
    ) -> tuple[list[TaskRecord], float, ConcurrencyController]:
        """异步任务受理 + 工作池并发处理（Semaphore + 可选令牌桶限流）。"""
        controller = ConcurrencyController(max_concurrency=workers, rate_per_second=rate_per_second, burst=burst)
        started_all = time.perf_counter()

        async def worker(task: PerfTask, submitted_at: float, accepted_at: float) -> TaskRecord:
            try:
                async with controller.slot() as slot:
                    started = time.perf_counter()
                    result = await self._recognize_task(task, use_cache)
                    await self._finish_order(task, result)
                    completed = time.perf_counter()
                return TaskRecord(
                    taskId=task.id, sourceType=task.source_type, submittedAt=submitted_at, acceptedAt=accepted_at,
                    startedAt=started, completedAt=completed,
                    acceptWaitMs=(accepted_at - submitted_at) * 1000, queueWaitMs=float(slot["queueWaitMs"]),
                    latencyMs=(completed - submitted_at) * 1000, cacheHit=bool(result.get("cacheHit")),
                    success=True, itemCount=len(result["items"]),
                )
            except Exception as exc:
                completed = time.perf_counter()
                return TaskRecord(
                    taskId=task.id, sourceType=task.source_type, submittedAt=submitted_at, acceptedAt=accepted_at,
                    startedAt=accepted_at, completedAt=completed,
                    acceptWaitMs=(accepted_at - submitted_at) * 1000,
                    queueWaitMs=max(0.0, (completed - accepted_at) * 1000),
                    latencyMs=(completed - submitted_at) * 1000, success=False, error=str(exc)[:200],
                )

        coroutines = []
        for task in tasks:
            submitted = time.perf_counter()
            # 异步受理：仅入队/创建协程，立即返回 accepted；真正处理由工作池并发执行
            accepted = time.perf_counter()
            coroutines.append(worker(task, submitted, accepted))
        records = await asyncio.gather(*coroutines)
        return list(records), time.perf_counter() - started_all, controller

    async def run_batch_embedding(
        self, tasks: list[PerfTask], *, workers: int = 4,
        rate_per_second: float | None = None, burst: int | None = None,
    ) -> tuple[list[TaskRecord], float, dict[str, Any]]:
        """两阶段批量 Embedding：并发解析+LLM 提取 → 汇总全部查询批量向量化 → 匹配+订单。"""
        controller = ConcurrencyController(max_concurrency=workers, rate_per_second=rate_per_second, burst=burst)
        started_all = time.perf_counter()
        submitted_at = time.perf_counter()
        accepted_at = submitted_at
        kb = self.pipeline.material_kb
        warnings: list[str] = []

        async def parse_extract(task: PerfTask) -> dict[str, Any]:
            async with controller.slot() as slot:
                started = time.perf_counter()
                try:
                    parsed = await parse_input_async(
                        ocr_text=task.ocr_text, file_name=task.file_name, content_base64=task.content_base64,
                        engine=task.engine, ocr_provider=self.ocr_provider,
                    )
                    extract_start = time.perf_counter()
                    items, extractor, provider_info, fallback = await self.pipeline._extract_async(
                        parsed.text, self.scheme, self.provider, warnings,
                    )
                    return {
                        "task": task, "items": items, "extractor": extractor, "parsed": parsed,
                        "startedAt": started, "stageDoneAt": time.perf_counter(),
                        "queueWaitMs": float(slot["queueWaitMs"]), "parseMs": parsed.parse_ms,
                        "extractMs": (time.perf_counter() - extract_start) * 1000, "error": None,
                    }
                except Exception as exc:
                    return {"task": task, "error": str(exc)[:200], "startedAt": started, "stageDoneAt": time.perf_counter(),
                            "queueWaitMs": float(slot["queueWaitMs"]), "items": []}

        stage1 = await asyncio.gather(*(parse_extract(task) for task in tasks))
        # 汇总全部物料查询，按批次做 Embedding（而非每份文档各自调用一次）
        query_texts: list[str] = []
        owners: list[int] = []
        for idx, entry in enumerate(stage1):
            if entry.get("error"):
                continue
            for text in kb.query_texts(entry["items"]):
                query_texts.append(text)
                owners.append(idx)
        embed_started = time.perf_counter()
        embed_outcome = await kb.embedder.embed_async(query_texts)
        embed_ms = round((time.perf_counter() - embed_started) * 1000, 3)
        vectors_by_doc: dict[int, list[list[float]]] = {}
        for owner, vector in zip(owners, embed_outcome.vectors):
            vectors_by_doc.setdefault(owner, []).append(vector)

        async def finalize(index: int, entry: dict[str, Any]) -> TaskRecord:
            task: PerfTask = entry["task"]
            if entry.get("error"):
                completed = time.perf_counter()
                return TaskRecord(
                    taskId=task.id, sourceType=task.source_type, submittedAt=submitted_at, acceptedAt=accepted_at,
                    startedAt=entry["startedAt"], completedAt=completed,
                    queueWaitMs=entry["queueWaitMs"], latencyMs=(completed - submitted_at) * 1000,
                    success=False, error=entry["error"],
                )
            try:
                items = entry["items"]
                if items:
                    vectors = vectors_by_doc.get(index, [])
                    expected = len(kb.query_texts(items))
                    if len(vectors) != expected:
                        raise DocumentParseError("批量向量数量与查询不匹配")
                    match_results = kb.match_items_with_vectors(items, vectors)
                    for item, match_result in zip(items, match_results):
                        apply_match(item, match_result)
                items = self.pipeline._finalize_items(items, rag_applied=True)
                order = await asyncio.to_thread(self.sink.write_order, task.id, items)
                completed = time.perf_counter()
                return TaskRecord(
                    taskId=task.id, sourceType=task.source_type, submittedAt=submitted_at, acceptedAt=accepted_at,
                    startedAt=entry["startedAt"], completedAt=completed,
                    acceptWaitMs=(accepted_at - submitted_at) * 1000, queueWaitMs=entry["queueWaitMs"],
                    latencyMs=(completed - submitted_at) * 1000, success=True, itemCount=len(items),
                    extra={"orderId": order["orderId"], "embedMs": embed_ms},
                )
            except Exception as exc:
                completed = time.perf_counter()
                return TaskRecord(
                    taskId=task.id, sourceType=task.source_type, submittedAt=submitted_at, acceptedAt=accepted_at,
                    startedAt=entry["startedAt"], completedAt=completed,
                    queueWaitMs=entry["queueWaitMs"], latencyMs=(completed - submitted_at) * 1000,
                    success=False, error=str(exc)[:200],
                )

        records = [await finalize(idx, entry) for idx, entry in enumerate(stage1)]
        stats = {
            "embeddingCalls": embed_outcome.calls,
            "embeddingBatches": embed_outcome.batches,
            "embeddingMode": embed_outcome.mode,
            "embeddingQueries": len(query_texts),
            "embeddingMs": embed_ms,
            "controller": controller.stats(),
        }
        return records, time.perf_counter() - started_all, stats


def summarize_records(records: list[TaskRecord], elapsed_seconds: float, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """汇总一批任务：总耗时、吞吐、受理等待、排队等待、端到端时延分位数与缓存命中率。"""
    from ai_algo.evaluate import latency_stats

    success = [r for r in records if r.success]
    latencies = [r.latencyMs for r in success]
    accepts = [r.acceptWaitMs for r in records]
    queues = [r.queueWaitMs for r in records]
    stats = latency_stats(latencies)
    n = len(records) or 1
    cache_hits = sum(1 for r in records if r.cacheHit)
    out = {
        "tasks": len(records), "success": len(success), "failed": len(records) - len(success),
        "totalSeconds": round(elapsed_seconds, 3),
        "throughputPerSecond": round(len(success) / elapsed_seconds, 2) if elapsed_seconds > 0 else 0.0,
        "avgAcceptWaitMs": round(sum(accepts) / n, 3),
        "avgLatencyMs": stats["meanMs"], "p50LatencyMs": stats["p50Ms"], "p95LatencyMs": stats["p95Ms"],
        "p99LatencyMs": stats["p99Ms"], "maxLatencyMs": stats["maxMs"],
        "avgQueueWaitMs": round(sum(queues) / n, 3), "maxQueueWaitMs": round(max(queues), 3) if queues else 0.0,
        "cacheHits": cache_hits, "cacheHitRate": round(cache_hits / n, 4),
    }
    if extra:
        out.update(extra)
    return out
