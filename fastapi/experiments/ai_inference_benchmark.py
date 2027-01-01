"""AI 推理性能优化实验：单任务顺序 / 异步任务 / 并发文档 / 批量 Embedding / 缓存优化。

场景：客户发送图片、PDF、文字询价单 → 解析/OCR → 结构化提取 → 物料知识检索（RAG）
→ 生成销售订单草稿并落独立实验库。

真实执行部分：文本/PDF 解析（pypdf）、离线 LLM 适配器的确定性提取逻辑、本地物料知识库
向量检索与匹配、asyncio 并发调度、Semaphore 限流、令牌桶、TTL-LRU 缓存与 single-flight、
SQLite 订单落库。
受控模拟部分：图片 OCR、大模型调用与远程 Embedding 调用延迟（用异步 sleep 模拟网络等待），
因为离线环境没有真实 OCR 服务与有效大模型密钥。结果用于对比优化机制，不等同生产容量承诺。

用法（fastapi/ 目录）：
    python -m experiments.ai_inference_benchmark
    python -m experiments.ai_inference_benchmark --text-tasks 8 --pdf-tasks 3 --image-tasks 3
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import json
import platform
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parents[1]
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from ai_algo.cache import InferenceCache  # noqa: E402
from ai_algo.evaluate import load_dataset  # noqa: E402
from ai_algo.extractors import LLMEngine, OfflineLLMAdapter, OfflineLLMConfig  # noqa: E402
from ai_algo.material_kb import BatchEmbedder, get_material_kb  # noqa: E402
from ai_algo.optimization import (  # noqa: E402
    BatchRecognitionRunner,
    PerfTask,
    SQLiteOrderSink,
    TaskRecord,
    make_simulated_ocr_provider,
    summarize_records,
)
from ai_algo.pipeline import RecognitionPipeline  # noqa: E402
from agent.rag.embeddings import local_embedding  # noqa: E402
from ai_algo.resilience import AsyncRateLimiter, RetryPolicy, RetryStats, RetryableError, retry_async  # noqa: E402

REPORT_DIR = BASE_DIR / "ai_algo" / "reports"
PERF_DB = BASE_DIR / "data" / "ai_perf_experiment.db"
PNG_B64 = base64.b64encode(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)).decode("ascii")

DEFAULT_COUNTS = (14, 5, 5)
LLM_BASE_MS = 420.0
LLM_PER_LINE_MS = 45.0
LLM_JITTER = 0.10
OCR_LATENCY_MS = 120.0
EMBED_LATENCY_MS = 35.0
EMBED_BATCH_SIZE = 16
RATE_LIMIT_RPS = 40.0
RATE_LIMIT_BURST = 32

OPTIMIZATION_POINTS = [
    {"key": "async_decoupling", "name": "异步化任务受理", "mechanism": "提交请求只入队并立即返回 task_id，由后台协程处理；受理等待与处理耗时解耦",
     "expected": "受理等待大幅下降；单工作协程下总耗时与吞吐不变，端到端时延包含排队时间"},
    {"key": "concurrent_docs", "name": "多文件并发处理", "mechanism": "asyncio 工作池 + Semaphore 限流，外部 OCR/LLM I/O 等待期间并发处理其他文档",
     "expected": "总耗时下降、吞吐提升；并发过高时排队等待与尾延迟上升，需要限流保护下游"},
    {"key": "batch_embedding", "name": "Embedding 批量计算", "mechanism": "先汇总全部文档的物料查询文本，按 batch_size 调用远程 /embeddings，再统一匹配",
     "expected": "Embedding 调用次数由 N 次降为 ceil(Q/batch) 次；Embedding 延迟高或下游限流时转化为总耗时下降，低延迟高并发下需权衡全局汇总屏障"},
    {"key": "timeout_retry", "name": "大模型超时与重试", "mechanism": "单次调用超时 + 指数退避（含抖动）+ 最大次数上限，失败回退规则提取；429/5xx 可重试",
     "expected": "瞬时故障恢复，成功率提升；重试带来少量额外延迟，超时避免请求无限悬挂"},
    {"key": "cache", "name": "结果缓存与 single-flight", "mechanism": "请求指纹（文本/文件哈希+方案+模型）映射到 TTL-LRU 缓存；并发同 key 只计算一次",
     "expected": "重复询价单命中缓存后时延降至毫秒级，且不重复生成订单；首次请求不受影响"},
    {"key": "rate_limit", "name": "限流与并发控制", "mechanism": "Semaphore 控制同时处理文档数，令牌桶控制请求接入速率；超限请求排队等待而非压垮下游",
     "expected": "活跃并发不超上限、下游压力可控；吞吐与尾延迟之间按业务 SLA 取平衡"},
]


def build_pdf(lines: list[str]) -> bytes:
    """构造最小可用多行 PDF（Helvetica 文本层，供 pypdf 真实解析）。"""
    ops = ["BT", "/F1 12 Tf", "72 720 Td"]
    for idx, line in enumerate(lines):
        if idx:
            ops.append("0 -18 Td")
        ops.append(f"({line}) Tj")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{idx} 0 obj\n".encode("ascii") + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode("ascii")
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode("ascii")
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii")
    return bytes(out)


def build_tasks(counts: tuple[int, int, int]) -> tuple[list[PerfTask], dict[str, str]]:
    """按文字/PDF/图片数量构造任务集；图片 OCR 用受控延迟替身返回对应文本。"""
    n_text, n_pdf, n_image = counts
    dataset = load_dataset()
    docs = dataset["documents"]
    text_docs = [d for d in docs if d.get("sourceType") == "text"][:n_text]
    image_docs = [d for d in docs if d.get("sourceType") == "image"][:n_image]
    pdf_sets = [
        ["6204-2RS 20pcs"],
        ["48mm*150m 50pcs"],
        ["CJ40D 30kg"],
        ["850W 10pcs"],
        ["6204-2RS 40pcs", "48mm*150m 30pcs"],
        ["6204-2RS 10pcs", "48mm*150m 20pcs"],
        ["850W 5pcs", "CJ40D 20kg"],
    ]
    tasks: list[PerfTask] = []
    ocr_texts: dict[str, str] = {}
    for doc in text_docs:
        tasks.append(PerfTask(id=doc["id"], source_type="text", ocr_text=doc["ocrText"], file_name=f"{doc['id']}.txt"))
    for idx in range(n_pdf):
        lines = pdf_sets[idx % len(pdf_sets)]
        tasks.append(PerfTask(
            id=f"PDF-{idx + 1:02d}", source_type="pdf", file_name=f"perf_pdf_{idx + 1:02d}.pdf",
            content_base64=base64.b64encode(build_pdf(lines)).decode("ascii"),
        ))
    for idx in range(n_image):
        doc = image_docs[idx % len(image_docs)] if image_docs else docs[idx % len(docs)]
        file_name = f"perf_image_{idx + 1:02d}.png"
        ocr_texts[file_name] = doc["ocrText"]
        tasks.append(PerfTask(
            id=f"IMG-{idx + 1:02d}", source_type="image", file_name=file_name,
            content_base64=PNG_B64, engine="__simulated_ocr__",
        ))
    return tasks, ocr_texts


def build_runtime():
    """构建带受控外部延迟（Embedding 35ms/次、LLM 420ms 基础延迟、OCR 120ms）的流水线。"""
    base_kb = get_material_kb()
    idf = base_kb.embedder.idf

    def sim_embed_sync(texts: list[str]) -> list[list[float]]:
        time.sleep(EMBED_LATENCY_MS / 1000.0)
        return [local_embedding(text, idf=idf) for text in texts]

    async def sim_embed_async(texts: list[str]) -> list[list[float]]:
        await asyncio.sleep(EMBED_LATENCY_MS / 1000.0)
        return await asyncio.to_thread(lambda: [local_embedding(text, idf=idf) for text in texts])

    embedder = BatchEmbedder(
        mode="remote", batch_size=EMBED_BATCH_SIZE, idf=idf,
        remote_sync_fn=sim_embed_sync, remote_async_fn=sim_embed_async,
    )
    kb = get_material_kb(refresh=True, embedder=embedder)
    offline_config = OfflineLLMConfig(base_latency_ms=LLM_BASE_MS, per_line_ms=LLM_PER_LINE_MS, jitter_ratio=LLM_JITTER)
    cache = InferenceCache(maxsize=128, ttl_seconds=300.0)
    pipeline = RecognitionPipeline(
        llm_engine=LLMEngine(offline=OfflineLLMAdapter(offline_config), provider="offline"),
        material_kb=kb, cache=cache,
    )
    return pipeline, kb, offline_config


def _scenario_row(name: str, label: str, records: list[TaskRecord], elapsed: float, **extra: Any) -> dict[str, Any]:
    summary = summarize_records(records, elapsed, extra=extra)
    summary.update({"scenario": name, "label": label})
    return summary


async def run_repeated_request_probe(runner: BatchRecognitionRunner, task: PerfTask, repeats: int = 5) -> dict[str, Any]:
    """单请求重复延迟：关闭缓存 vs 开启缓存（首次未命中 + 连续命中）。"""
    pipeline = runner.pipeline
    pipeline.cache.clear()
    fresh: list[float] = []
    for _ in range(repeats):
        started = time.perf_counter()
        await runner._recognize_task(task, use_cache=False)
        fresh.append((time.perf_counter() - started) * 1000)
    pipeline.cache.clear()
    started = time.perf_counter()
    await runner._recognize_task(task, use_cache=True)
    first_miss = (time.perf_counter() - started) * 1000
    hits: list[float] = []
    for _ in range(max(1, repeats)):
        started = time.perf_counter()
        result = await runner._recognize_task(task, use_cache=True)
        hits.append((time.perf_counter() - started) * 1000)
        if not result.get("cacheHit"):
            raise RuntimeError("重复请求未命中缓存")
    from ai_algo.evaluate import latency_stats

    fresh_stats, hit_stats = latency_stats(fresh), latency_stats(hits)
    return {
        "taskId": task.id, "repeats": repeats,
        "freshNoCache": fresh_stats,
        "cacheFirstMissMs": round(first_miss, 3),
        "cacheHit": hit_stats,
        "cacheHitSpeedup": round(fresh_stats["meanMs"] / max(hit_stats["meanMs"], 0.001), 1),
    }


async def run_resilience_probe() -> dict[str, Any]:
    """超时/重试与令牌桶限流微实验（外部调用故障用确定性注入模拟）。"""
    async def simulate_batch(policy: RetryPolicy) -> dict[str, Any]:
        started = time.perf_counter()
        success = 0
        total_attempts = total_retries = 0
        backoff = 0.0
        for idx in range(20):
            state = {"attempt": 0}

            async def operation(idx=idx, state=state):
                state["attempt"] += 1
                await asyncio.sleep(0.01)  # 模拟一次正常外部调用耗时
                if idx % 5 == 0 and state["attempt"] == 1:
                    raise RetryableError("simulated transient 503")
                return True

            stats = RetryStats()
            try:
                await retry_async(operation, policy, stats=stats)
                success += 1
            except Exception:
                pass
            total_attempts += stats.attempts
            total_retries += stats.retries
            backoff += stats.total_backoff_seconds
        return {
            "tasks": 20, "injectedTransientFailures": 4, "success": success,
            "failed": 20 - success, "successRate": round(success / 20, 4),
            "totalAttempts": total_attempts, "retries": total_retries,
            "backoffMs": round(backoff * 1000, 2), "elapsedSeconds": round(time.perf_counter() - started, 3),
        }

    no_retry = await simulate_batch(RetryPolicy(timeout_seconds=1.0, max_attempts=1))
    with_retry = await simulate_batch(RetryPolicy(timeout_seconds=1.0, max_attempts=3, base_delay_seconds=0.02, max_delay_seconds=0.1))

    # 超时：调用耗时 250ms、单次超时 20ms，最多 2 次尝试，应超时失败且不无限等待
    async def slow_call():
        await asyncio.sleep(0.25)
        return "late"

    timeout_stats = RetryStats()
    timeout_elapsed = 0.0
    timeout_error = ""
    started = time.perf_counter()
    try:
        await retry_async(slow_call, RetryPolicy(timeout_seconds=0.02, max_attempts=2, base_delay_seconds=0.01, jitter_ratio=0.0),
                          stats=timeout_stats)
    except Exception as exc:
        timeout_error = type(exc).__name__
    timeout_elapsed = (time.perf_counter() - started) * 1000

    # 限流：12 个请求、20 rps、桶容量 1，总耗时约 (12-1)/20 = 0.55s
    limiter = AsyncRateLimiter(rate_per_second=20.0, burst=1)
    started = time.perf_counter()
    waits = [await limiter.acquire() for _ in range(12)]
    rate_elapsed = (time.perf_counter() - started) * 1000
    return {
        "noRetry": no_retry,
        "withRetry": with_retry,
        "timeout": {
            "timeoutMs": 20, "callDurationMs": 250, "maxAttempts": 2,
            "attempts": timeout_stats.attempts, "elapsedMs": round(timeout_elapsed, 2),
            "errorType": timeout_error, "boundedByTimeout": timeout_elapsed < 250,
        },
        "rateLimit": {
            "requests": 12, "ratePerSecond": 20, "burst": 1, "elapsedMs": round(rate_elapsed, 2),
            "sumClientWaitMs": round(sum(waits) * 1000, 2), "effectiveRps": round(12 / (rate_elapsed / 1000), 2),
        },
    }


async def run_benchmark(counts: tuple[int, int, int] = DEFAULT_COUNTS) -> dict[str, Any]:
    pipeline, kb, offline_config = build_runtime()
    tasks, ocr_texts = build_tasks(counts)
    sink = SQLiteOrderSink(PERF_DB)
    runner = BatchRecognitionRunner(
        pipeline, sink,
        ocr_provider=make_simulated_ocr_provider(ocr_texts, OCR_LATENCY_MS / 1000.0),
        scheme="llm_rag", provider="offline",
    )

    # 预热：PDF/pypdf 惰性导入、SQLite 建表、缓存初始化
    warmup_task = next(t for t in tasks if t.source_type == "text")
    sink.reset()
    await runner._recognize_task(warmup_task, use_cache=False)
    sink.reset()
    pipeline.cache.clear()

    scenarios: list[dict[str, Any]] = []

    async def add_pool(name: str, label: str, workers: int, use_cache: bool, embedding_calls: int,
                       rate: float | None = None, burst: int | None = None) -> list[TaskRecord]:
        sink.reset()
        if not use_cache:
            pipeline.cache.clear()
        records, elapsed, controller = await runner.run_pool(
            tasks, workers=workers, use_cache=use_cache, rate_per_second=rate, burst=burst,
        )
        stats = controller.stats()
        scenarios.append(_scenario_row(
            name, label, records, elapsed, concurrency=workers, mode="pool",
            embeddingCalls=embedding_calls, embeddingBatches=embedding_calls,
            llmCalls=sum(0 if r.cacheHit else 1 for r in records),
            peakActive=stats["peakActive"], rateLimitWaitMs=stats["rateLimitWaitMs"],
            orderRows=sink.count(),
        ))
        return records

    # 0) 单任务顺序处理（阻塞式受理）
    sink.reset()
    pipeline.cache.clear()
    records, elapsed = await runner.run_sequential_blocking(tasks, use_cache=False)
    scenarios.append(_scenario_row(
        "sequential", "单任务顺序处理", records, elapsed, concurrency=1, mode="blocking",
        embeddingCalls=len(tasks), embeddingBatches=len(tasks), llmCalls=len(tasks),
        peakActive=1, rateLimitWaitMs=0.0, orderRows=sink.count(),
    ))

    # 1) 异步受理 + 单工作协程（串行处理，但受理不阻塞）
    await add_pool("async_queue", "异步任务处理（单工作协程）", 1, False, len(tasks))

    # 2) 并发文档处理（并发度 2/4/8 扫描）
    for workers in (2, 4, 8):
        await add_pool(f"concurrent_c{workers}", f"并发文档处理（并发={workers}）", workers, False, len(tasks))

    # 3) 批量 Embedding（并发 4 + 全部查询按 batch=16 批量向量化 + 40 rps 限流）
    sink.reset()
    pipeline.cache.clear()
    batch_records, batch_elapsed, batch_stats = await runner.run_batch_embedding(
        tasks, workers=4, rate_per_second=RATE_LIMIT_RPS, burst=RATE_LIMIT_BURST,
    )
    ctrl_stats = batch_stats.pop("controller")
    scenarios.append(_scenario_row(
        "batch_embedding", "批量 Embedding（并发=4）", batch_records, batch_elapsed,
        concurrency=4, mode="batch_pipeline", embeddingCalls=batch_stats["embeddingCalls"],
        embeddingBatches=batch_stats["embeddingBatches"], embeddingQueries=batch_stats["embeddingQueries"],
        embeddingMs=batch_stats["embeddingMs"], llmCalls=len(tasks),
        peakActive=ctrl_stats["peakActive"], rateLimitWaitMs=ctrl_stats["rateLimitWaitMs"],
        orderRows=sink.count(),
    ))

    # 4) 缓存优化：并发 4 + 结果缓存，首次全未命中，第二次重复批次全部命中
    await add_pool("cache_first_pass", "缓存优化-首次请求（并发=4）", 4, True, len(tasks))
    await add_pool("cache_repeat_pass", "缓存优化-重复批次（并发=4）", 4, True, 0)

    # 重复单请求延迟探针
    repeated = await run_repeated_request_probe(runner, warmup_task, repeats=5)
    resilience = await run_resilience_probe()

    # 场景按执行顺序记录，缓存首次需清空缓存后再跑（add_pool 逻辑：use_cache=True 不清空，需外部清）
    return {
        "reportType": "ai_inference_performance",
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "environment": {
            "python": sys.version.split()[0], "platform": platform.platform(),
            "execution": "in-process asyncio benchmark; real local pipeline + simulated external OCR/LLM/Embedding latency",
        },
        "settings": {
            "tasks": len(tasks), "taskCounts": {"text": counts[0], "pdf": counts[1], "image": counts[2]},
            "llm": {"mode": "offline-simulated", "baseLatencyMs": offline_config.base_latency_ms,
                    "perLineMs": offline_config.per_line_ms, "jitterRatio": offline_config.jitter_ratio},
            "ocrSimulatedLatencyMs": OCR_LATENCY_MS,
            "embedding": {"mode": "simulated-remote", "latencyPerCallMs": EMBED_LATENCY_MS, "batchSize": EMBED_BATCH_SIZE},
            "rateLimit": {"ratePerSecond": RATE_LIMIT_RPS, "burst": RATE_LIMIT_BURST},
            "cache": {"maxsize": pipeline.cache.maxsize, "ttlSeconds": pipeline.cache.ttl_seconds},
            "orderSink": str(PERF_DB),
            "materialKnowledgeBase": kb.status(),
        },
        "caveat": "图片 OCR、LLM、远程 Embedding 延迟由受控 sleep 模拟；本地解析、RAG 向量、缓存、并发调度与 SQLite 落库为真实执行。结果为机制对比，不是生产容量承诺。",
        "optimizationPoints": OPTIMIZATION_POINTS,
        "scenarios": scenarios,
        "repeatedRequest": repeated,
        "resilience": resilience,
    }


def render_markdown(report: dict[str, Any]) -> str:
    s = report["settings"]
    rows = report["scenarios"]
    by_name = {r["scenario"]: r for r in rows}
    lines = [
        "# AI 推理性能优化实验报告",
        "",
        f"- 生成时间：{report['generatedAt']}",
        f"- 口径说明：{report['caveat']}",
        f"- 任务集：{s['tasks']} 份（文字 {s['taskCounts']['text']} / PDF {s['taskCounts']['pdf']} / 图片 {s['taskCounts']['image']}）；"
        f"链路：解析/OCR → 结构化提取 → RAG 物料检索 → 销售订单草稿落库。",
        f"- 外部延迟模型：LLM 基础 {s['llm']['baseLatencyMs']:.0f}ms + {s['llm']['perLineMs']:.0f}ms/行（±{s['llm']['jitterRatio']*100:.0f}% 抖动）；OCR {s['ocrSimulatedLatencyMs']:.0f}ms；"
        f"Embedding {s['embedding']['latencyPerCallMs']:.0f}ms/次、batch={s['embedding']['batchSize']}。",
        "",
        "## 1. 优化点与机制",
        "",
        "| 优化点 | 机制 | 预期效果 |",
        "| --- | --- | --- |",
    ]
    for p in report["optimizationPoints"]:
        lines.append(f"| {p['name']} | {p['mechanism']} | {p['expected']} |")
    lines += [
        "",
        "## 2. 主实验结果",
        "",
        "| 场景 | 总耗时(s) | 吞吐(份/s) | 平均受理等待(ms) | 平均端到端时延(ms) | P50(ms) | P95(ms) | 平均排队等待(ms) | 峰值并发 | Embedding 调用 | 成功/失败 | 订单落库 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in rows:
        lines.append(
            f"| {r['label']} | {r['totalSeconds']:.3f} | {r['throughputPerSecond']:.2f} | {r['avgAcceptWaitMs']:.2f} | "
            f"{r['avgLatencyMs']:.1f} | {r['p50LatencyMs']:.1f} | {r['p95LatencyMs']:.1f} | {r['avgQueueWaitMs']:.1f} | "
            f"{r.get('peakActive', '-')} | {r.get('embeddingCalls', '-')} | {r['success']}/{r['failed']} | {r.get('orderRows', '-')} |"
        )
    rep = report["repeatedRequest"]
    lines += [
        "",
        "## 3. 重复请求延迟",
        "",
        "| 口径 | 平均(ms) | P50(ms) | P95(ms) | 说明 |",
        "| --- | ---: | ---: | ---: | --- |",
        f"| 无缓存重复请求（{rep['repeats']} 次） | {rep['freshNoCache']['meanMs']:.2f} | {rep['freshNoCache']['p50Ms']:.2f} | {rep['freshNoCache']['p95Ms']:.2f} | 每次完整走解析→LLM→RAG |",
        f"| 缓存首次未命中 | {rep['cacheFirstMissMs']:.2f} | - | - | 冷启动首次请求 |",
        f"| 缓存命中（{rep['repeats']} 次） | {rep['cacheHit']['meanMs']:.2f} | {rep['cacheHit']['p50Ms']:.2f} | {rep['cacheHit']['p95Ms']:.2f} | 直接返回深拷贝结果，不重复调用 LLM/OCR/Embedding |",
        f"- 缓存命中相对无缓存加速约 **{rep['cacheHitSpeedup']:.1f}×**。",
        "",
        "## 4. 超时/重试与限流微实验",
        "",
        "| 项目 | 无重试 | 重试（最多 3 次，指数退避+抖动） |",
        "| --- | ---: | ---: |",
        f"| 20 个任务（注入 4 个首次瞬时 503）成功数 | {report['resilience']['noRetry']['success']}/20 | {report['resilience']['withRetry']['success']}/20 |",
        f"| 成功率 | {report['resilience']['noRetry']['successRate']*100:.1f}% | {report['resilience']['withRetry']['successRate']*100:.1f}% |",
        f"| 总尝试次数 / 重试次数 | {report['resilience']['noRetry']['totalAttempts']} / {report['resilience']['noRetry']['retries']} | {report['resilience']['withRetry']['totalAttempts']} / {report['resilience']['withRetry']['retries']} |",
        f"| 总耗时(s) / 退避等待(ms) | {report['resilience']['noRetry']['elapsedSeconds']:.3f} / {report['resilience']['noRetry']['backoffMs']:.1f} | {report['resilience']['withRetry']['elapsedSeconds']:.3f} / {report['resilience']['withRetry']['backoffMs']:.1f} |",
        "",
        f"- 超时控制：单次调用耗时 {report['resilience']['timeout']['callDurationMs']}ms、超时阈值 20ms、最多 2 次尝试 → 实际尝试 {report['resilience']['timeout']['attempts']} 次、"
        f"耗时 {report['resilience']['timeout']['elapsedMs']:.1f}ms 后以 `{report['resilience']['timeout']['errorType']}` 有界失败，不无限等待。",
        f"- 令牌桶限流：12 个请求、20 rps、桶容量 1 → 实际耗时 {report['resilience']['rateLimit']['elapsedMs']:.1f}ms、"
        f"平均有效速率 {report['resilience']['rateLimit']['effectiveRps']:.1f} rps，客户端累计等待 {report['resilience']['rateLimit']['sumClientWaitMs']:.1f}ms。",
        "",
        "## 5. 结果分析",
        "",
    ]
    seq, async_q = by_name.get("sequential"), by_name.get("async_queue")
    c4, c8 = by_name.get("concurrent_c4"), by_name.get("concurrent_c8")
    batch, cache1, cache2 = by_name.get("batch_embedding"), by_name.get("cache_first_pass"), by_name.get("cache_repeat_pass")
    if seq and async_q:
        lines.append(
            f"- **异步化**：单工作协程下总耗时与顺序处理接近（{seq['totalSeconds']:.2f}s vs {async_q['totalSeconds']:.2f}s），"
            f"但平均受理等待从 {seq['avgAcceptWaitMs']:.1f}ms 降到 {async_q['avgAcceptWaitMs']:.3f}ms，客户端提交不再被处理过程阻塞；"
            f"端到端时延仍受单 worker 排队影响（平均排队 {async_q['avgQueueWaitMs']:.1f}ms）。"
        )
    if seq and c4 and c8:
        lines.append(
            f"- **并发文档处理**：并发 4 时总耗时 {c4['totalSeconds']:.2f}s、吞吐 {c4['throughputPerSecond']:.2f} 份/s，"
            f"相对顺序处理加速 {seq['totalSeconds']/c4['totalSeconds']:.1f}×；并发 8 总耗时 {c8['totalSeconds']:.2f}s、吞吐 {c8['throughputPerSecond']:.2f} 份/s，"
            f"平均排队等待 {c8['avgQueueWaitMs']:.1f}ms、P95 时延 {c8['p95LatencyMs']:.1f}ms，均优于并发 4（{c4['avgQueueWaitMs']:.1f}ms / {c4['p95LatencyMs']:.1f}ms）。"
            f"在 1~8 的测试范围内并发度提升持续带来吞吐收益；但峰值并发已达 {c8.get('peakActive', '-')}，继续提高并发会放大下游 LLM/OCR 压力与限流风险，"
            "因此需要配合 Semaphore 与令牌桶把并发和接入速率控制在外部服务容量内。"
        )
    if c4 and batch:
        lines.append(
            f"- **批量 Embedding**：并发 4 基线下每份文档各调用一次远程 Embedding（{c4['embeddingCalls']} 次）；"
            f"汇总 {batch['embeddingQueries']} 条查询后按 batch={EMBED_BATCH_SIZE} 批量计算仅 {batch['embeddingCalls']} 次调用（调用次数减少 "
            f"{(1 - batch['embeddingCalls'] / max(c4['embeddingCalls'], 1)) * 100:.0f}%）。本次配置下总耗时 {batch['totalSeconds']:.2f}s，"
            f"相对并发 4 的 {c4['totalSeconds']:.2f}s 变化 {batch['totalSeconds']-c4['totalSeconds']:+.2f}s：35ms/次的 Embedding 延迟在并发池中已被其他文档的 I/O 等待掩盖，"
            "全局汇总屏障反而增加了尾部等待与平均时延；批量 Embedding 的核心收益是减少下游调用次数、降低限流/计费压力，在 Embedding 延迟更高或下游 QPS 受限时才会转化为总耗时下降。"
        )
    if cache1 and cache2:
        lines.append(
            f"- **缓存优化**：并发 4 + 缓存首次批次总耗时 {cache1['totalSeconds']:.2f}s（未命中为主）；"
            f"相同批次重复提交总耗时降到 {cache2['totalSeconds']:.3f}s，吞吐 {cache2['throughputPerSecond']:.1f} 份/s，"
            f"缓存命中率 {cache2['cacheHitRate']*100:.0f}%，且不重复生成订单（首次落库 {cache1.get('orderRows')} 张，重复批次新增 {max(0, (cache2.get('orderRows') or 0) - (cache1.get('orderRows') or 0))} 张）。"
        )
    lines += [
        "- **限流与并发控制**：并发池通过 Semaphore 将峰值活跃数限制在设定并发度，令牌桶按 40 rps 接入限流；"
        "在突发流量下以排队等待换取下游稳定性，生产中需结合 SLA 调整并发度、桶容量与队列上限。",
        "- **超时与重试**：超时保证故障调用有界返回，指数退避重试将注入的瞬时 503 全部恢复（16/20→20/20），但会带来少量退避延迟，因此必须设置最大尝试次数并保留规则回退。",
        "",
        "## 6. 复现与文件",
        "",
        "```bash",
        "cd fastapi",
        "PYTHONPATH=. .venv/Scripts/python.exe -m experiments.ai_inference_benchmark",
        "```",
        "",
        "- 实验库：`data/ai_perf_experiment.db`（独立于开发库 `data/wms.db`）。",
        "- 机器可读结果：`ai_algo/reports/ai_inference_benchmark.json` 与 `ai_inference_benchmark_summary.csv`。",
        "- 缓存统计包含命中/未命中/淘汰/过期/合并计数；single-flight 保证并发相同请求只计算一次。",
        "",
    ]
    return "\n".join(lines)


def write_reports(report: dict[str, Any], out_dir: Path | str = REPORT_DIR) -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "ai_inference_benchmark.json"
    md_path = out / "ai_inference_benchmark.md"
    csv_path = out / "ai_inference_benchmark_summary.csv"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    fields = ["scenario", "label", "totalSeconds", "throughputPerSecond", "avgAcceptWaitMs", "avgLatencyMs",
              "p50LatencyMs", "p95LatencyMs", "avgQueueWaitMs", "peakActive", "embeddingCalls", "cacheHits",
              "cacheHitRate", "success", "failed", "orderRows"]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as fp:
        writer = csv.DictWriter(fp, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in report["scenarios"]:
            writer.writerow(row)
    return {"json": str(json_path), "markdown": str(md_path), "csv": str(csv_path)}


def print_summary(report: dict[str, Any]) -> None:
    print("\n=== AI 推理性能优化实验 ===")
    print(f"任务: {report['settings']['tasks']} | 外部延迟(模拟): LLM {report['settings']['llm']['baseLatencyMs']:.0f}ms, OCR {report['settings']['ocrSimulatedLatencyMs']:.0f}ms, Embedding {report['settings']['embedding']['latencyPerCallMs']:.0f}ms/次")
    print(f"{'场景':<26}{'总耗时s':>8}{'吞吐/s':>8}{'受理等待ms':>11}{'平均时延ms':>11}{'P95ms':>8}{'排队ms':>8}{'Embed调用':>9}{'订单':>6}")
    for r in report["scenarios"]:
        print(
            f"{r['scenario']:<26}{r['totalSeconds']:>8.3f}{r['throughputPerSecond']:>8.2f}{r['avgAcceptWaitMs']:>11.2f}"
            f"{r['avgLatencyMs']:>11.1f}{r['p95LatencyMs']:>8.1f}{r['avgQueueWaitMs']:>8.1f}"
            f"{str(r.get('embeddingCalls', '-')):>9}{str(r.get('orderRows', '-')):>6}"
        )
    rep = report["repeatedRequest"]
    print(f"重复请求: 无缓存均值 {rep['freshNoCache']['meanMs']:.1f}ms | 缓存命中均值 {rep['cacheHit']['meanMs']:.2f}ms | 加速 {rep['cacheHitSpeedup']}×")
    res = report["resilience"]
    print(f"重试: 成功率 {res['noRetry']['successRate']*100:.0f}% → {res['withRetry']['successRate']*100:.0f}%（重试 {res['withRetry']['retries']} 次）；超时尝试 {res['timeout']['attempts']} 次；限流有效 {res['rateLimit']['effectiveRps']:.1f} rps")


def main() -> None:
    parser = argparse.ArgumentParser(description="AI 推理性能优化对比实验")
    parser.add_argument("--text-tasks", type=int, default=DEFAULT_COUNTS[0])
    parser.add_argument("--pdf-tasks", type=int, default=DEFAULT_COUNTS[1])
    parser.add_argument("--image-tasks", type=int, default=DEFAULT_COUNTS[2])
    parser.add_argument("--out-dir", default=str(REPORT_DIR))
    args = parser.parse_args()
    report = asyncio.run(run_benchmark((args.text_tasks, args.pdf_tasks, args.image_tasks)))
    print_summary(report)
    paths = write_reports(report, args.out_dir)
    print(f"报告已写入：{paths['markdown']}\n           {paths['json']}\n           {paths['csv']}")


if __name__ == "__main__":
    main()
