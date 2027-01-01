"""独立 AI 算法模块测试：流水线、RAG 匹配、缓存/重试/批量、评测指标、多特征排序与接口。"""

from __future__ import annotations

import asyncio
import base64

import httpx
import pytest

from agent.document_parser import DocumentParseError
from ai_algo.cache import InferenceCache, fingerprint
from ai_algo.dataset_builder import build_dataset
from ai_algo.evaluate import build_catalog_index, evaluate_document, load_dataset, run_evaluation
from ai_algo.extractors import (
    LLMEngine,
    LiveLLMExtractor,
    OfflineLLMAdapter,
    OfflineLLMConfig,
    offline_llm_extract_items,
    parse_llm_json,
)
from ai_algo.material_kb import BatchEmbedder, get_material_kb, reset_material_kb
from ai_algo.optimization import SQLiteOrderSink
from ai_algo.pipeline import RecognitionPipeline, reset_pipeline
from ai_algo.ranking import (
    WEIGHT_PROFILES,
    history_scores,
    load_supplier_history,
    rank_quotes,
    validate_weights,
)
from ai_algo.resilience import AsyncRateLimiter, RetryPolicy, RetryStats, RetryableError, retry_async
from ai_algo.service import feedback_accuracy_score
from core.automation import compare_quotes
from core.config import settings
from core.database import engine

PNG_B64 = base64.b64encode(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)).decode("ascii")


@pytest.fixture(autouse=True)
def _offline_material_kb(monkeypatch):
    """测试固定本地向量与空密钥，避免依赖外部 Embedding / LLM 服务。"""
    monkeypatch.setattr(settings, "rag_embedding_mode", "local")
    monkeypatch.setattr(settings, "llm_api_key", "")
    reset_material_kb()
    reset_pipeline()
    yield
    reset_material_kb()
    reset_pipeline()


def _pipeline() -> RecognitionPipeline:
    return RecognitionPipeline(
        llm_engine=LLMEngine(offline=OfflineLLMAdapter(OfflineLLMConfig(base_latency_ms=0, per_line_ms=0, jitter_ratio=0))),
        cache=InferenceCache(maxsize=16, ttl_seconds=60),
    )


# ==================== 数据与提取 ====================

def test_dataset_has_100_labeled_documents():
    dataset = load_dataset()
    docs = dataset["documents"]
    assert len(docs) == 100
    assert dataset["statistics"]["documents"] == 100
    assert dataset["statistics"]["byDifficulty"] == {"standard": 60, "ocr_noise": 25, "hard": 15}
    assert dataset["statistics"]["bySourceType"] == {"text": 70, "pdf": 15, "image": 15}
    assert len(dataset["labelingGuideline"]) >= 6 and len(dataset["catalog"]) == 21
    for doc in docs:
        items = doc["annotation"]["items"]
        assert items and doc["ocrText"].strip()
        assert all(item["qty"] > 0 and item["unit"] for item in items)
        assert all("canonicalMaterial" in item and "canonicalSpec" in item for item in items)
    # 构造器可复现
    rebuilt = build_dataset()
    assert rebuilt["statistics"] == dataset["statistics"]
    assert rebuilt["documents"][0]["ocrText"] == docs[0]["ocrText"]


def test_offline_llm_handles_table_no_space_and_ocr_qty():
    table = "序号 | 物料名称 | 规格 | 数量 | 单位\n1 | 纯棉梭织面料 | 32S | 24 | 米\n2 | 封箱胶带 | 48mm*150m | 50 | 卷"
    items = offline_llm_extract_items(table)
    assert [(i["material"], i["spec"], i["qty"], i["unit"]) for i in items] == [
        ("纯棉梭织面料", "32S", 24, "米"), ("封箱胶带", "48mm*150m", 50, "卷"),
    ]
    compact = offline_llm_extract_items("深沟球轴承6204-2RS 2O个\n贴片电阻 10KΩ 0805 l0卷")
    assert compact[0]["material"] == "深沟球轴承" and compact[0]["spec"] == "6204-2RS" and compact[0]["qty"] == 20
    assert compact[1]["qty"] == 10 and compact[1]["unit"] == "卷"


def test_llm_json_parse_is_robust():
    fenced = '```json\n[{"material":"轴承","spec":"6204","qty":3,"unit":"个"}]\n```'
    assert parse_llm_json(fenced)[0]["material"] == "轴承"
    wrapped = '结果如下：{"items":[{"material":"胶带","qty":5}]} 以上'
    assert parse_llm_json(wrapped)[0]["qty"] == 5


def test_live_llm_retries_503_then_parses(monkeypatch):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, json={"error": "busy"})
        content = '```json\n[{"material":"深沟球轴承","spec":"6204-2RS","qty":20,"unit":"个"}]\n```'
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    extractor = LiveLLMExtractor(
        api_key="sk-test-valid-key", base_url="https://llm.test", model="test-model",
        policy=RetryPolicy(timeout_seconds=1.0, max_attempts=3, base_delay_seconds=0.001, max_delay_seconds=0.01, jitter_ratio=0),
        transport=httpx.MockTransport(handler),
    )
    outcome = asyncio.run(extractor.extract_async("深沟球轴承 6204-2RS 20个"))
    assert calls["n"] == 2
    assert outcome.extractor == "llm" and outcome.meta["retry"]["attempts"] == 2 and outcome.meta["retry"]["retries"] == 1
    assert outcome.items[0]["qty"] == 20 and outcome.items[0]["spec"] == "6204-2RS"


def test_live_llm_timeout_is_bounded():
    async def slow_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.08)
        return httpx.Response(200, json={"choices": [{"message": {"content": "[]"}}]})

    extractor = LiveLLMExtractor(
        api_key="sk-test-valid-key", base_url="https://llm.test", model="test-model",
        policy=RetryPolicy(timeout_seconds=0.02, max_attempts=2, base_delay_seconds=0.0, jitter_ratio=0),
        transport=httpx.MockTransport(slow_handler),
    )
    with pytest.raises(DocumentParseError) as exc:
        asyncio.run(extractor.extract_async("x"))
    assert "2 次尝试" in str(exc.value)


# ==================== RAG 物料匹配与流水线 ====================

def test_material_kb_and_rag_pipeline_schemes():
    kb = get_material_kb()
    assert kb.status()["documents"] == 21
    hits = kb.search("深沟球轴承 6204-2RS 双面密封")
    assert hits and hits[0]["goodsId"] == 20
    # 目录外长尾不强行匹配
    match = kb.match_one({"material": "气缸", "spec": "SC63*100"}, kb.embedder.embed_sync(["气缸 SC63*100"]).vectors[0])
    assert match["match"] is None

    pipe = _pipeline()
    text = "深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷; PD快充头 20W 10个"
    rules = pipe.recognize_sync(ocr_text=text, scheme="rules", provider="auto", use_cache=False)
    llm = pipe.recognize_sync(ocr_text=text, scheme="llm", provider="offline", use_cache=False)
    rag = pipe.recognize_sync(ocr_text=text, scheme="llm_rag", provider="offline", use_cache=False)
    assert rules["extractor"] == "rules" and all(i["goodsId"] is None for i in rules["items"])
    assert llm["extractor"] == "offline-llm" and llm["warnings"] and all(i["goodsId"] is None for i in llm["items"])
    assert [i["goodsId"] for i in rag["items"]] == [20, 19, 1]
    assert rag["items"][0]["material"] == "深沟球轴承 6204-2RS" and rag["items"][0]["spec"] == "6204-2RS/铬钢/双面密封"
    assert rag["items"][2]["material"] == "快充充电器 20W 黑色"
    for item in rag["items"]:
        assert set(item["fieldConfidence"]) >= {"material", "spec", "qty", "unit", "match"}
        assert 0 <= item["confidence"] <= 1 and item["overallConfidence"] == item["confidence"]
        assert item["requiresConfirmation"] is False
    assert llm["items"][0]["fieldConfidence"]["spec"] == 0.87


def test_pipeline_auto_falls_back_to_rules_without_key_and_reports_warning():
    pipe = _pipeline()
    result = pipe.recognize_sync(ocr_text="封箱胶带 48mm*150m 50卷", scheme="llm_rag", provider="auto", use_cache=False)
    assert result["extractor"] == "rules-fallback" and result["fallback"] is True
    assert any("LLM_API_KEY" in w for w in result["warnings"])
    assert result["items"][0]["goodsId"] == 19  # 回退规则后仍可执行 RAG 匹配


def test_pipeline_cache_hit_and_singleflight():
    pipe = _pipeline()
    first = pipe.recognize_sync(ocr_text="封箱胶带 48mm*150m 50卷", scheme="llm_rag", provider="offline", use_cache=True)
    second = pipe.recognize_sync(ocr_text="封箱胶带 48mm*150m 50卷", scheme="llm_rag", provider="offline", use_cache=True)
    assert first["cacheHit"] is False and second["cacheHit"] is True and second["cacheStatus"] == "hit"
    assert second["originalLatencyMs"] == first["latencyMs"]
    assert pipe.cache_stats()["hits"] >= 1

    cache = InferenceCache(maxsize=8, ttl_seconds=60)
    calls = {"n": 0}

    async def compute():
        calls["n"] += 1
        await asyncio.sleep(0.02)
        return {"value": 42}

    async def race():
        return await asyncio.gather(*(cache.get_or_compute("same-key", compute) for _ in range(4)))

    results = asyncio.run(race())
    assert calls["n"] == 1
    assert all(value == {"value": 42} for value, _, _ in results)
    # 首个协程是真正执行者（miss），其余 3 个等待者合并命中
    assert results[0][1] is False and sum(1 for _, hit, _ in results if hit) == 3
    assert cache.stats.coalesced == 3


def test_cache_ttl_and_lru_eviction():
    now = {"t": 0.0}
    cache = InferenceCache(maxsize=2, ttl_seconds=10, clock=lambda: now["t"])
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1
    cache.set("c", 3)  # 淘汰最久未用的 b
    assert cache.get("b") is None and cache.get("a") == 1 and cache.get("c") == 3
    now["t"] = 11.0
    assert cache.get("a") is None
    assert cache.stats.expirations >= 1 and cache.stats.evictions == 1
    assert fingerprint({"b": 1, "a": 2}) == fingerprint({"a": 2, "b": 1})


# ==================== 评测指标 ====================

def test_evaluation_metrics_alignment_and_catalog_rules():
    dataset = load_dataset()
    catalog = build_catalog_index(dataset)
    gold = [
        {"material": "深沟球轴承", "spec": "6204-2RS", "qty": 20, "unit": "个", "goodsId": 20,
         "canonicalMaterial": "深沟球轴承 6204-2RS", "canonicalSpec": "6204-2RS/铬钢/双面密封"},
        {"material": "气缸", "spec": "SC63*100", "qty": 2, "unit": "个", "goodsId": None,
         "canonicalMaterial": "气缸", "canonicalSpec": "SC63*100"},
    ]
    # 预测顺序打乱，但都正确
    perfect = [
        {"material": "气缸", "spec": "SC63*100", "qty": 2, "unit": "个", "goodsId": None},
        {"material": "深沟球轴承 6204-2RS", "spec": "6204-2RS/铬钢/双面密封", "qty": 20, "unit": "个", "goodsId": 20},
    ]
    ev = evaluate_document(gold, perfect, catalog)
    assert ev["itemExact"] == 2 and ev["normalizedExact"] == 2 and ev["documentExact"] == 1
    assert ev["fieldHits"]["goodsId"] == 2 and ev["catalogCorrect"] == 1 and ev["longTailFalseMatch"] == 0

    # 漏识别 + 长尾误匹配 + 数量错误
    pred = [
        {"material": "深沟球轴承", "spec": "6204", "qty": 2, "unit": "个", "goodsId": 20},
        {"material": "气缸", "spec": "SC63*100", "qty": 2, "unit": "个", "goodsId": 1},
    ]
    ev2 = evaluate_document(gold, pred, catalog)
    # 规格 6204 既不等于原文也不等于目录规格；qty 错误；长尾 goodsId 误匹配
    assert ev2["fieldHits"]["material"] == 2
    assert ev2["fieldHits"]["spec"] == 1 and ev2["fieldHits"]["qty"] == 1 and ev2["fieldHits"]["unit"] == 2
    assert ev2["fieldHits"]["goodsId"] == 1 and ev2["longTailFalseMatch"] == 1
    assert ev2["itemExact"] == 1 and ev2["normalizedExact"] == 0


def test_small_evaluation_report_structure():
    dataset = load_dataset()
    report = run_evaluation(
        dataset, provider="offline", limit=5,
        offline_config=OfflineLLMConfig(base_latency_ms=0, per_line_ms=0, jitter_ratio=0),
    )
    assert [r["scheme"] for r in report["results"]] == ["rules", "llm", "llm_rag"]
    for row in report["results"]:
        m = row["metrics"]
        assert m["fields"].keys() >= {"material", "spec", "qty", "unit", "goodsId"}
        for f in m["fields"].values():
            assert 0 <= f["precision"] <= 1 and 0 <= f["recall"] <= 1 and 0 <= f["f1"] <= 1
        assert row["latency"]["p50Ms"] >= 0 and len(row["perDocument"]) == 5
    assert report["dataset"]["documentsEvaluated"] == 5
    assert report["dataset"]["provider"] == "offline-simulated"
    # 规则方案没有 goodsId；RAG 方案的目录匹配应更高
    by = {r["scheme"]: r["metrics"] for r in report["results"]}
    assert by["rules"]["catalogMatchAccuracy"] == 0.0
    assert by["llm_rag"]["catalogMatchAccuracy"] >= by["llm"]["catalogMatchAccuracy"]


def test_feedback_accuracy_score():
    parsed = [{"material": "轴承", "spec": "6204", "qty": 2, "unit": "个", "goodsId": 20}]
    corrected = [{"material": "轴承", "spec": "6204", "qty": 20, "unit": "个", "goodsId": 20}]
    assert feedback_accuracy_score(parsed, None, "accepted") == 1.0
    assert feedback_accuracy_score(parsed, corrected, "corrected") == 0.8
    assert feedback_accuracy_score([], [], "accepted") == 1.0


# ==================== 供应商多特征排序 ====================

def test_ranking_profiles_and_weights_validation():
    assert set(WEIGHT_PROFILES) == {"balanced", "cost_first", "delivery_first", "quality_first"}
    for weights in WEIGHT_PROFILES.values():
        assert abs(sum(weights.values()) - 1.0) < 1e-9
    with pytest.raises(ValueError):
        validate_weights({"price": 0.9, "delivery": 0.2, "quality": 0, "fulfillment": 0})
    with pytest.raises(ValueError):
        validate_weights({"price": -0.1, "delivery": 0.5, "quality": 0.3, "fulfillment": 0.3})


def test_ranking_scores_and_seed_case_decision():
    history = load_supplier_history()
    assert len(history) == 10
    h4, h7 = history_scores(4, history), history_scores(7, history)
    assert h4["hasHistory"] and 0 < h4["qualityScore"] < 1 and 0 < h4["fulfillmentScore"] < 1
    assert h7["qualityScore"] > h4["qualityScore"] and h7["fulfillmentScore"] > h4["fulfillmentScore"]
    assert history_scores(999, history)["hasHistory"] is False

    quotes = [
        {"quoteId": 1, "supplierId": 4, "supplierName": "京诚五金", "unitPrice": 65.00, "leadDays": 3},
        {"quoteId": 2, "supplierId": 7, "supplierName": "东莞精工", "unitPrice": 62.50, "leadDays": 5},
    ]
    legacy = rank_quotes(quotes, strategy="lowest_price")
    assert legacy["recommendedSupplierId"] == 7 and legacy["recommendedPrice"] == 62.50

    multi = rank_quotes(quotes, strategy="multi_feature", profile="balanced", history=history)
    assert multi["recommendedSupplierId"] == 4 and multi["recommendedPrice"] == 65.00
    assert multi["lowestPriceSupplierId"] == 7 and multi["priceSpread"] == 2.50
    best = multi["quotes"][0]
    assert best["rank"] == 1 and best["isRecommended"] is True
    # 价格竞争力 = 最低价/报价；交期逆序 min-max 最短为 1、最长为 0
    q4 = next(q for q in multi["quotes"] if q["supplierId"] == 4)
    q7 = next(q for q in multi["quotes"] if q["supplierId"] == 7)
    assert q4["scores"]["price"] == round(62.5 / 65.0, 4)
    assert q4["scores"]["delivery"] == 1.0 and q7["scores"]["delivery"] == 0.0
    assert q4["scores"]["quality"] == h4["qualityScore"] and q4["scores"]["fulfillment"] == h4["fulfillmentScore"]
    assert abs(sum(best["weightedContributions"].values()) - best["totalScore"]) < 1e-6
    assert multi["pricePremiumPctVsLowest"] == round((65.0 - 62.5) / 62.5 * 100, 2)

    ties = [{"quoteId": 1, "supplierId": 1, "unitPrice": 10, "leadDays": 3},
            {"quoteId": 2, "supplierId": 2, "unitPrice": 10, "leadDays": 3}]
    tied = rank_quotes(ties, strategy="multi_feature", history=history)
    assert all(q["scores"]["price"] == 1.0 and q["scores"]["delivery"] == 1.0 for q in tied["quotes"])


def test_compare_quotes_multi_feature_api_and_legacy_default(client, admin_headers):
    # 直接服务层验证并恢复演示询价单默认比价结果
    try:
        with engine.begin() as conn:
            rows = compare_quotes(conn, 1, strategy="multi_feature", profile="balanced")
        by_goods = {row["goodsId"]: row for row in rows}
        assert by_goods[20]["recommendedSupplierId"] == 4 and by_goods[20]["recommendedPrice"] == 65.0
        assert by_goods[20]["lowestPrice"] == 62.5 and by_goods[20]["lowestPriceSupplierId"] == 7
        assert by_goods[20]["weights"] == WEIGHT_PROFILES["balanced"]
        assert by_goods[20]["quotes"][0]["scores"]["delivery"] == 1.0
        with engine.begin() as conn:
            legacy = compare_quotes(conn, 1)
        assert {r["goodsId"]: r for r in legacy}[20]["recommendedSupplierId"] == 7
    finally:
        with engine.begin() as conn:
            compare_quotes(conn, 1)

    bad = client.post(
        "/wms/comparison/1",
        json={"strategy": "multi_feature", "weights": {"price": 0.9, "delivery": 0.2, "quality": 0, "fulfillment": 0}},
        headers=admin_headers,
    ).json()
    assert bad["code"] == 400 and "权重之和" in bad["msg"]
    # API 显式启用多特征排序
    multi_resp = client.post(
        "/wms/comparison/1", json={"strategy": "multi_feature", "profile": "balanced"}, headers=admin_headers,
    ).json()
    assert multi_resp["code"] == 200
    multi_row = {r["goodsId"]: r for r in multi_resp["data"]}[20]
    assert multi_row["recommendedSupplierId"] == 4 and multi_row["lowestPrice"] == 62.5
    assert multi_row["quotes"][0]["scores"]["price"] == round(62.5 / 65.0, 4)
    # 既有不传 body 的调用仍按最低价
    ok = client.post("/wms/comparison/1", headers=admin_headers).json()
    assert ok["code"] == 200
    assert {r["goodsId"]: r for r in ok["data"]}[20]["recommendedSupplierId"] == 7
    with engine.begin() as conn:
        compare_quotes(conn, 1)


# ==================== 缓存/批量/重试/限流/落库组件 ====================

def test_cache_batch_embedder_batches_and_counts_calls():
    calls = {"n": 0}

    def fake_remote(texts: list[str]) -> list[list[float]]:
        calls["n"] += 1
        return [[float(len(t)), 1.0] for t in texts]

    embedder = BatchEmbedder(mode="remote", batch_size=16, remote_sync_fn=fake_remote)
    texts = [f"物料{i}" for i in range(35)]
    outcome = embedder.embed_sync(texts)
    assert calls["n"] == 3 and outcome.calls == 3 and outcome.batches == 3 and outcome.mode == "remote"
    assert len(outcome.vectors) == 35 and outcome.vectors[0] == [3.0, 1.0]

    async def fake_async(chunk: list[str]) -> list[list[float]]:
        calls["n"] += 1
        return [[float(len(t)), 2.0] for t in chunk]

    calls["n"] = 0
    async_embedder = BatchEmbedder(mode="remote", batch_size=16, remote_async_fn=fake_async)
    async_outcome = asyncio.run(async_embedder.embed_async(texts))
    assert calls["n"] == 3 and async_outcome.calls == 3 and len(async_outcome.vectors) == 35

    # auto 模式远程失败一次后记住降级，后续直接走本地，不重复 404/超时
    remote_calls = {"n": 0}

    def failing_remote(_texts: list[str]) -> list[list[float]]:
        remote_calls["n"] += 1
        raise RuntimeError("404 Not Found")

    fallback = BatchEmbedder(mode="auto", batch_size=16, remote_sync_fn=failing_remote)
    first = fallback.embed_sync(["深沟球轴承"])
    second = fallback.embed_sync(["封箱胶带"])
    assert remote_calls["n"] == 1 and fallback._remote_disabled is True
    assert first.mode == "local" and second.mode == "local" and len(second.vectors) == 1


def test_retry_timeout_and_rate_limiter():
    attempts = {"n": 0}

    async def flaky():
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise RetryableError("temporary")
        return "ok"

    stats = RetryStats()
    result = asyncio.run(retry_async(
        flaky, RetryPolicy(timeout_seconds=1, max_attempts=3, base_delay_seconds=0.001, max_delay_seconds=0.005, jitter_ratio=0),
        stats=stats,
    ))
    assert result == "ok" and stats.attempts == 3 and stats.retries == 2 and stats.failures == 2

    async def slow():
        await asyncio.sleep(0.05)

    timeout_stats = RetryStats()
    with pytest.raises(TimeoutError):
        asyncio.run(retry_async(slow, RetryPolicy(timeout_seconds=0.01, max_attempts=2, base_delay_seconds=0.0), stats=timeout_stats))
    assert timeout_stats.attempts == 2

    async def limited():
        limiter = AsyncRateLimiter(rate_per_second=100.0, burst=1)
        waits = [await limiter.acquire() for _ in range(3)]
        return limiter, waits

    limiter, waits = asyncio.run(limited())
    assert limiter.acquired == 3 and waits[0] == 0 and waits[1] > 0 and limiter.total_wait_seconds > 0


def test_sqlite_order_sink_writes_and_resets(tmp_path):
    sink = SQLiteOrderSink(tmp_path / "perf.db")
    sink.reset()
    first = sink.write_order("DOC-1", [{"goodsId": 20, "qty": 2}, {"goodsId": 19, "qty": 10}])
    second = sink.write_order("DOC-2", [{"goodsId": None, "qty": 1}])
    assert first["orderId"] == 1 and second["orderId"] == 2 and sink.count() == 2
    sink.reset()
    assert sink.count() == 0


# ==================== /ai-algo 独立接口 ====================

def test_ai_algo_routes_and_permissions(client, admin_headers, user_headers):
    status = client.get("/ai-algo/status", headers=user_headers).json()
    assert status["code"] == 200 and status["data"]["name"] == "ai_algo"
    assert {s["key"] for s in status["data"]["schemes"]} == {"rules", "llm", "llm_rag"}
    assert status["data"]["providers"]["offlineSimulated"] is True

    assert client.post("/ai-algo/recognize", json={"ocrText": "封箱胶带 48mm*150m 50卷"},
                       headers=user_headers).json()["code"] == 403
    resp = client.post("/ai-algo/recognize", json={
        "ocrText": "深沟球轴承 6204-2RS 20个; 封箱胶带 48mm*150m 50卷",
        "scheme": "llm_rag", "provider": "offline", "useCache": False,
    }, headers=admin_headers).json()
    assert resp["code"] == 200
    data = resp["data"]
    assert data["scheme"] == "llm_rag" and [i["goodsId"] for i in data["items"]] == [20, 19]
    assert all("fieldConfidence" in i and "overallConfidence" in i for i in data["items"])
    assert any("离线 LLM 适配器" in w for w in data["warnings"])

    fallback = client.post("/ai-algo/recognize", json={
        "ocrText": "封箱胶带 48mm*150m 50卷", "scheme": "llm", "provider": "auto", "useCache": False,
    }, headers=admin_headers).json()["data"]
    assert fallback["extractor"] == "rules-fallback" and fallback["fallback"] is True

    assert client.post("/ai-algo/recognize", json={"ocrText": "", "scheme": "rules"},
                       headers=admin_headers).json()["code"] == 400

    # 反馈与准确率
    fb = client.post("/ai-algo/feedback", json={
        "source": "ai_algo_test", "engine": "offline-llm", "rawText": "深沟球轴承 6204-2RS 20个",
        "parsedItems": [{"material": "深沟球轴承", "spec": "6204-2RS", "qty": 2, "unit": "个", "goodsId": 20}],
        "feedback": "corrected",
        "correctedItems": [{"material": "深沟球轴承", "spec": "6204-2RS", "qty": 20, "unit": "个", "goodsId": 20}],
    }, headers=admin_headers).json()
    assert fb["code"] == 200 and fb["data"]["accuracyScore"] == 0.8
    assert client.post("/ai-algo/feedback", json={
        "rawText": "x", "feedback": "corrected",
    }, headers=admin_headers).json()["code"] == 400
    acc = client.get("/ai-algo/accuracy?source=ai_algo_test", headers=user_headers).json()["data"]
    assert acc["feedback"]["total"] == 1 and acc["feedback"]["accuracyRate"] == 0.8

    kb_search = client.get("/ai-algo/material-kb/search", params={"q": "深沟球轴承 6204-2RS"}, headers=user_headers).json()
    assert kb_search["code"] == 200 and kb_search["data"]["hits"][0]["goodsId"] == 20
    assert client.get("/ai-algo/material-kb/search", headers=user_headers).json()["code"] == 400
    assert client.post("/ai-algo/material-kb/reindex", headers=user_headers).json()["code"] == 403
    assert client.post("/ai-algo/material-kb/reindex", headers=admin_headers).json()["data"]["documents"] == 21

    # 报告读取接口（报告文件由实验脚本生成后应可读）
    for path in ("/ai-algo/evaluation/latest", "/ai-algo/ranking/latest", "/ai-algo/performance/latest"):
        body = client.get(path, headers=admin_headers).json()
        assert body["code"] in (200, 404)
