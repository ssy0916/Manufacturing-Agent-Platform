"""统一识别流水线：解析 → 结构化提取 → （可选）RAG 物料匹配 → 字段级置信度。

流水线只产出候选结果，不创建业务单据、不修改库存，所有低置信度/目录外结果
均标记 requiresConfirmation=True，等待人工确认。
"""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from typing import Any

from agent.document_parser import DocumentParseError
from ai_algo.cache import InferenceCache, fingerprint
from ai_algo.extractors import LLMEngine, OfflineLLMAdapter, OfflineLLMConfig, extract_rules
from ai_algo.material_kb import (
    DEFAULT_TOP_K,
    BatchEmbedder,
    MaterialKnowledgeBase,
    apply_match,
    get_material_kb,
)
from ai_algo.parsing import parse_input, parse_input_async
from core.config import settings

CACHE_SCHEMA_VERSION = "ai_algo.v1"
VALID_SCHEMES = ("auto", "rules", "llm", "llm_rag")
VALID_PROVIDERS = ("auto", "live", "offline")
CONFIRM_OVERALL_THRESHOLD = 0.72
CONFIRM_MATCH_THRESHOLD = 0.65


def _overall_confidence(field_conf: dict[str, float], rag_applied: bool, matched: bool) -> float:
    core = (
        0.35 * float(field_conf.get("material", 0.0))
        + 0.25 * float(field_conf.get("spec", 0.0))
        + 0.30 * float(field_conf.get("qty", 0.0))
        + 0.10 * float(field_conf.get("unit", 0.0))
    )
    if not rag_applied:
        return round(max(0.0, min(1.0, core)), 4)
    match_conf = float(field_conf.get("match", 0.0))
    if matched:
        return round(max(0.0, min(1.0, 0.65 * core + 0.35 * match_conf)), 4)
    return round(max(0.0, min(1.0, core * 0.55)), 4)


class RecognitionPipeline:
    """可注入依赖的识别流水线：LLM 引擎、物料知识库、缓存、离线延迟配置均可替换。"""

    def __init__(
        self,
        *,
        llm_engine: LLMEngine | None = None,
        material_kb: MaterialKnowledgeBase | None = None,
        cache: InferenceCache | None = None,
        offline_config: OfflineLLMConfig | None = None,
        top_k: int = DEFAULT_TOP_K,
    ):
        self.llm = llm_engine or LLMEngine(offline=OfflineLLMAdapter(offline_config))
        self._material_kb = material_kb
        self.cache = cache or InferenceCache(maxsize=256, ttl_seconds=300)
        self.top_k = top_k

    @property
    def material_kb(self) -> MaterialKnowledgeBase:
        return self._material_kb or get_material_kb()

    def _resolve_scheme(self, scheme: str | None) -> str:
        choice = (scheme or "auto").strip().lower()
        if choice == "auto":
            return "rules" if (settings.inquiry_extract_mode or "auto").strip().lower() == "regex" else "llm_rag"
        if choice not in VALID_SCHEMES:
            raise DocumentParseError(f"未知识别方案: {scheme}（可选 auto/rules/llm/llm_rag）")
        return choice

    def _cache_key(self, *, ocr_text: str, file_name: str, content_base64: str | None, engine: str | None,
                   scheme: str, provider: str) -> str:
        content_digest = hashlib.sha256((content_base64 or "").encode("utf-8")).hexdigest() if content_base64 else ""
        return fingerprint({
            "schema": CACHE_SCHEMA_VERSION, "scheme": scheme, "provider": provider,
            "ocrText": ocr_text or "", "fileName": file_name or "", "contentDigest": content_digest,
            "engine": engine or settings.ocr_engine, "llmModel": settings.llm_name,
        })

    def _finalize_items(self, items: list[dict[str, Any]], *, rag_applied: bool) -> list[dict[str, Any]]:
        for item in items:
            fc = dict(item.get("fieldConfidence") or {})
            for key in ("material", "spec", "qty", "unit"):
                fc[key] = round(max(0.0, min(1.0, float(fc.get(key, 0.0)))), 4)
            matched = bool(rag_applied and item.get("goodsId") is not None)
            if rag_applied:
                fc["match"] = round(max(0.0, min(1.0, float(item.get("matchConfidence") or 0.0))), 4)
            item["fieldConfidence"] = fc
            overall = _overall_confidence(fc, rag_applied, matched)
            item["overallConfidence"] = overall
            item["confidence"] = overall
            if rag_applied:
                item["requiresConfirmation"] = (
                    not matched or float(item.get("matchConfidence") or 0.0) < CONFIRM_MATCH_THRESHOLD
                    or overall < CONFIRM_OVERALL_THRESHOLD
                )
            else:
                item["requiresConfirmation"] = True
            item.setdefault("goodsId", None)
            item.setdefault("goodsName", item.get("material") or "")
            item.setdefault("candidates", [])
            item.setdefault("matchedBy", "not_applied" if not rag_applied else "none")
            item["qty"] = int(item.get("qty") or 0)
        return items

    async def _extract_async(self, text: str, scheme: str, provider: str, warnings: list[str]) -> tuple[list[dict[str, Any]], str, dict[str, Any], bool]:
        """返回 (items, extractor, provider_info, fallback)。"""
        if scheme == "rules":
            outcome = extract_rules(text)
            return outcome.items, outcome.extractor, {"provider": "rules"}, False
        chosen = self.llm.resolve_provider(provider)
        if chosen == "unavailable":
            reason = "未配置有效的 LLM_API_KEY（当前为空或占位符），已回退规则提取"
            warnings.append(reason)
            outcome = extract_rules(text)
            return outcome.items, "rules-fallback", {"provider": "unavailable", "fallbackReason": reason}, True
        try:
            outcome = await self.llm.extract_async(text, provider=chosen)
            info = dict(outcome.meta)
            info["provider"] = chosen if chosen == "live" else "offline-simulated"
            if chosen == "offline":
                warnings.append("使用离线 LLM 适配器（确定性模拟提取与受控延迟），不代表真实大模型调用")
            return outcome.items, outcome.extractor, info, False
        except DocumentParseError as exc:
            reason = f"大模型提取失败，已回退规则提取: {exc}"
            warnings.append(reason)
            outcome = extract_rules(text)
            return outcome.items, "rules-fallback", {"provider": chosen, "fallbackReason": reason}, True

    async def _run_async(
        self, *, ocr_text: str, file_name: str, content_base64: str | None, engine: str | None,
        scheme: str, provider: str, ocr_provider=None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        warnings: list[str] = []
        parsed = await parse_input_async(
            ocr_text=ocr_text, file_name=file_name, content_base64=content_base64, engine=engine,
            ocr_provider=ocr_provider,
        )
        extract_started = time.perf_counter()
        items, extractor, provider_info, fallback = await self._extract_async(parsed.text, scheme, provider, warnings)
        extract_ms = round((time.perf_counter() - extract_started) * 1000, 3)

        rag_applied = scheme == "llm_rag"
        rag_ms = 0.0
        embedding_info: dict[str, Any] = {}
        if rag_applied and items:
            rag_started = time.perf_counter()
            kb = self.material_kb
            match_results, embed_outcome = await kb.match_items_async(items, top_k=self.top_k)
            for item, match_result in zip(items, match_results):
                apply_match(item, match_result)
            rag_ms = round((time.perf_counter() - rag_started) * 1000, 3)
            embedding_info = embed_outcome.as_dict()

        items = self._finalize_items(items, rag_applied=rag_applied)
        total_ms = round((time.perf_counter() - started) * 1000, 3)
        return {
            "text": parsed.text,
            "engine": parsed.engine,
            "fileType": parsed.file_type,
            "scheme": scheme,
            "extractor": extractor,
            "fallback": fallback,
            "items": items,
            "latencyMs": total_ms,
            "timings": {
                "parseMs": parsed.parse_ms,
                "extractMs": extract_ms,
                "ragMs": rag_ms,
                "otherMs": round(max(0.0, total_ms - parsed.parse_ms - extract_ms - rag_ms), 3),
            },
            "provider": provider_info,
            "embedding": embedding_info,
            "cacheHit": False,
            "traceId": uuid.uuid4().hex[:16],
            "warnings": warnings,
        }

    def recognize_sync(
        self, *, ocr_text: str = "", file_name: str = "", content_base64: str | None = None,
        engine: str | None = None, scheme: str = "auto", provider: str = "auto", use_cache: bool = True,
    ) -> dict[str, Any]:
        """同步识别入口（供同步 REST 端点/离线评测调用）。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.recognize_async(
                ocr_text=ocr_text, file_name=file_name, content_base64=content_base64,
                engine=engine, scheme=scheme, provider=provider, use_cache=use_cache,
            ))
        raise DocumentParseError("事件循环内请调用 recognize_async")

    async def recognize_async(
        self, *, ocr_text: str = "", file_name: str = "", content_base64: str | None = None,
        engine: str | None = None, scheme: str = "auto", provider: str = "auto", use_cache: bool = True,
        ocr_provider=None,
    ) -> dict[str, Any]:
        resolved_scheme = self._resolve_scheme(scheme)
        provider_choice = (provider or "auto").strip().lower()
        if provider_choice not in VALID_PROVIDERS:
            raise DocumentParseError(f"未知 provider: {provider}（可选 auto/live/offline）")

        async def _compute() -> dict[str, Any]:
            return await self._run_async(
                ocr_text=ocr_text, file_name=file_name, content_base64=content_base64,
                engine=engine, scheme=resolved_scheme, provider=provider_choice, ocr_provider=ocr_provider,
            )

        if not use_cache:
            result = await _compute()
            result["cacheStatus"] = "disabled"
            return result

        key = self._cache_key(
            ocr_text=ocr_text, file_name=file_name, content_base64=content_base64,
            engine=engine, scheme=resolved_scheme, provider=provider_choice,
        )
        async def _compute_and_remember() -> dict[str, Any]:
            return await _compute()

        started = time.perf_counter()
        value, hit, coalesced = await self.cache.get_or_compute(key, _compute_and_remember)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        if hit:
            value["cacheHit"] = True
            value["cacheStatus"] = "coalesced" if coalesced else "hit"
            value["originalLatencyMs"] = value.get("latencyMs")
            value["latencyMs"] = elapsed_ms
            value["timings"] = {"cacheLookupMs": elapsed_ms}
            return value
        value["cacheHit"] = False
        value["cacheStatus"] = "miss"
        return value

    def cache_stats(self) -> dict[str, int]:
        return self.cache.stats.as_dict()


_PIPELINE: RecognitionPipeline | None = None


def get_pipeline() -> RecognitionPipeline:
    global _PIPELINE
    if _PIPELINE is None:
        _PIPELINE = RecognitionPipeline()
    return _PIPELINE


def reset_pipeline() -> None:
    global _PIPELINE
    _PIPELINE = None


def recognize_inquiry(
    *, ocr_text: str = "", file_name: str = "", content_base64: str | None = None,
    engine: str | None = None, scheme: str = "auto", provider: str = "auto", use_cache: bool = True,
) -> dict[str, Any]:
    """独立模块的同步识别门面，供路由/业务适配层调用。"""
    return get_pipeline().recognize_sync(
        ocr_text=ocr_text, file_name=file_name, content_base64=content_base64,
        engine=engine, scheme=scheme, provider=provider, use_cache=use_cache,
    )


async def recognize_inquiry_async(
    *, ocr_text: str = "", file_name: str = "", content_base64: str | None = None,
    engine: str | None = None, scheme: str = "auto", provider: str = "auto", use_cache: bool = True,
    ocr_provider=None,
) -> dict[str, Any]:
    return await get_pipeline().recognize_async(
        ocr_text=ocr_text, file_name=file_name, content_base64=content_base64,
        engine=engine, scheme=scheme, provider=provider, use_cache=use_cache, ocr_provider=ocr_provider,
    )


# 兼容导出，便于评测/实验直接构造自定义流水线
__all__ = [
    "BatchEmbedder", "InferenceCache", "LLMEngine", "MaterialKnowledgeBase", "RecognitionPipeline",
    "get_pipeline", "get_material_kb", "parse_input", "recognize_inquiry", "recognize_inquiry_async",
    "reset_pipeline",
]
