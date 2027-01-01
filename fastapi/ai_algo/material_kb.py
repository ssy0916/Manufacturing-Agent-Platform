"""物料知识库与 RAG 物料匹配。

知识库文档由商品主数据 + 人工别名 + 领域别名表构建，向量化支持：
- local：IDF 加权 n-gram 哈希向量（离线、确定、零依赖）；
- remote / auto：OpenAI 兼容 /embeddings 批量接口，失败自动回退 local；
- 可注入 remote_async_fn / remote_sync_fn 供测试与性能实验统计批量调用次数。

匹配时先做 RAG 向量召回 Top-K，再融合词法分（名称/别名/规格）与语义余弦分；
低于阈值或目录外物料保持未匹配并标记需人工确认，避免强行归一到错误商品。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from sqlalchemy import text

from agent.material_rules import extract_spec, normalize_material_name
from agent.rag.embeddings import LOCAL_DIM, build_idf, cosine, local_embedding
from core.config import settings
from core.database import ReadSessionLocal

logger = logging.getLogger("wms.ai_algo.material_kb")

_ALIAS_FILE = Path(__file__).resolve().parent / "knowledge" / "material_aliases.json"
MATCH_THRESHOLD = 0.56
DEFAULT_TOP_K = 6


@dataclass
class EmbeddingOutcome:
    vectors: list[list[float]]
    mode: str
    calls: int
    dimensions: int
    batches: int = 0
    latency_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "calls": self.calls,
            "batches": self.batches,
            "dimensions": self.dimensions,
            "latencyMs": self.latency_ms,
        }


class BatchEmbedder:
    """批量向量化服务：按 batch_size 分片，remote 失败在 auto 模式下回退 local。"""

    def __init__(
        self,
        *,
        mode: str | None = None,
        batch_size: int = 16,
        idf: dict[str, float] | None = None,
        dim: int = LOCAL_DIM,
        remote_async_fn: Callable[[list[str]], Awaitable[list[list[float]]]] | None = None,
        remote_sync_fn: Callable[[list[str]], list[list[float]]] | None = None,
        timeout_seconds: float = 8.0,
    ):
        self.mode = (mode or settings.rag_embedding_mode or "local").strip().lower()
        self.batch_size = max(1, int(batch_size))
        self.idf = idf
        self.dim = dim
        self.remote_async_fn = remote_async_fn
        self.remote_sync_fn = remote_sync_fn
        self.timeout_seconds = timeout_seconds
        # auto 模式下远程 Embedding 失败一次后进程内记住降级，避免每次检索都重复超时/404
        self._remote_disabled = False

    def _local(self, texts: list[str]) -> list[list[float]]:
        return [local_embedding(t, dim=self.dim, idf=self.idf) for t in texts]

    def _chunks(self, texts: list[str]) -> list[list[str]]:
        return [texts[i: i + self.batch_size] for i in range(0, len(texts), self.batch_size)]

    @property
    def _live_key(self) -> str:
        key = (settings.llm_api_key or "").strip()
        return key if key and key.isascii() and len(key) >= 8 else ""

    def embed_sync(self, texts: list[str]) -> EmbeddingOutcome:
        started = time.perf_counter()
        items = list(texts or [])
        if not items:
            return EmbeddingOutcome([], "local", 0, self.dim, 0, 0.0)
        want_remote = (
            self.mode in ("remote", "auto")
            and not (self.mode == "auto" and self._remote_disabled)
            and (self.remote_sync_fn is not None or bool(self._live_key))
        )
        if want_remote:
            try:
                vectors: list[list[float]] = []
                chunks = self._chunks(items)
                for chunk in chunks:
                    if self.remote_sync_fn is not None:
                        part = self.remote_sync_fn(chunk)
                    else:
                        part = self._remote_http_sync(chunk)
                    if len(part) != len(chunk):
                        raise ValueError("远程 embeddings 返回数量不匹配")
                    vectors.extend(part)
                return EmbeddingOutcome(
                    vectors, "remote", len(chunks), len(vectors[0]) if vectors else self.dim,
                    len(chunks), round((time.perf_counter() - started) * 1000, 3),
                )
            except Exception as exc:
                if self.mode == "remote":
                    raise
                self._remote_disabled = True
                logger.warning("远程 Embedding 批量计算失败，回退本地并记住降级: %s", exc)
        vectors = self._local(items)
        return EmbeddingOutcome(vectors, "local", 0, self.dim, 0, round((time.perf_counter() - started) * 1000, 3))

    async def embed_async(self, texts: list[str]) -> EmbeddingOutcome:
        started = time.perf_counter()
        items = list(texts or [])
        if not items:
            return EmbeddingOutcome([], "local", 0, self.dim, 0, 0.0)
        want_remote = (
            self.mode in ("remote", "auto")
            and not (self.mode == "auto" and self._remote_disabled)
            and (self.remote_async_fn is not None or bool(self._live_key))
        )
        if want_remote:
            try:
                vectors: list[list[float]] = []
                chunks = self._chunks(items)
                for chunk in chunks:
                    if self.remote_async_fn is not None:
                        part = await self.remote_async_fn(chunk)
                    else:
                        part = await self._remote_http_async(chunk)
                    if len(part) != len(chunk):
                        raise ValueError("远程 embeddings 返回数量不匹配")
                    vectors.extend(part)
                return EmbeddingOutcome(
                    vectors, "remote", len(chunks), len(vectors[0]) if vectors else self.dim,
                    len(chunks), round((time.perf_counter() - started) * 1000, 3),
                )
            except Exception as exc:
                if self.mode == "remote":
                    raise
                self._remote_disabled = True
                logger.warning("远程 Embedding 批量计算失败，回退本地并记住降级: %s", exc)
        vectors = await asyncio.to_thread(self._local, items)
        return EmbeddingOutcome(vectors, "local", 0, self.dim, 0, round((time.perf_counter() - started) * 1000, 3))

    def _remote_url_headers(self) -> tuple[str, dict[str, str]]:
        base = (settings.llm_api_base or "https://api.deepseek.com").rstrip("/")
        return base + "/embeddings", {"Authorization": f"Bearer {self._live_key}", "Content-Type": "application/json"}

    @staticmethod
    def _parse_remote(body: dict[str, Any]) -> list[list[float]]:
        rows = sorted(body.get("data", []), key=lambda item: int(item.get("index", 0)))
        return [[float(v) for v in row["embedding"]] for row in rows]

    def _remote_http_sync(self, chunk: list[str]) -> list[list[float]]:
        url, headers = self._remote_url_headers()
        with httpx.Client(timeout=self.timeout_seconds) as client:
            resp = client.post(url, headers=headers, json={"model": settings.rag_embedding_model, "input": chunk})
            resp.raise_for_status()
            return self._parse_remote(resp.json())

    async def _remote_http_async(self, chunk: list[str]) -> list[list[float]]:
        url, headers = self._remote_url_headers()
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(url, headers=headers, json={"model": settings.rag_embedding_model, "input": chunk})
            resp.raise_for_status()
            return self._parse_remote(resp.json())


@dataclass
class MaterialDoc:
    goods_id: int
    goods_name: str
    spec: str
    unit: str
    goods_code: str
    category: str
    aliases: list[str]
    content: str
    vector: list[float] = field(default_factory=list)


def _load_domain_aliases() -> dict[int, list[str]]:
    try:
        raw = json.loads(_ALIAS_FILE.read_text(encoding="utf-8"))
        return {int(k): [str(a) for a in v] for k, v in raw.items()}
    except Exception as exc:
        logger.warning("物料别名知识文件加载失败: %s", exc)
        return {}


def _normalize_spec_text(value: str) -> str:
    text = (value or "").strip().lower().replace("×", "*").replace("x", "*")
    text = re.sub(r"\s+", "", text).replace("uf", "μf").replace("kω", "kω")
    return text


def _spec_bonus(query_spec: str, goods_spec: str) -> float:
    q = _normalize_spec_text(query_spec)
    g = _normalize_spec_text(goods_spec)
    if q and g:
        if q == g or q in g or g in q:
            return 0.2
        q_extract, g_extract = _normalize_spec_text(extract_spec(q)), _normalize_spec_text(extract_spec(g))
        if q_extract and g_extract and q_extract == g_extract:
            return 0.2
        return -0.15
    if q:
        dim = _normalize_spec_text(extract_spec(q))
        if dim and dim in g:
            return 0.2
        # 规格文本可能带尺寸之外的型号，按关键 token 重合给部分加分
        tokens = [t for t in re.split(r"[/\s]+", q) if len(t) >= 3]
        if tokens and any(t in g for t in tokens):
            return 0.15
        return -0.05
    return 0.0


def _norm_key(value: str) -> str:
    """名称/规格比较键：归一化后去掉乘号与空白，避免 550ml*24瓶 与 550ml 24瓶 误判不等。"""
    return normalize_material_name(value).replace("*", "").replace("×", "")


def lexical_score(goods: MaterialDoc, material: str, spec: str) -> float:
    """名称/别名/规格词法分（0~1），不依赖向量，可解释。"""
    q_full = f"{material} {spec}".strip()
    qn = _norm_key(q_full)
    mn = _norm_key(material)
    gn = _norm_key(goods.goods_name)
    gn_plain = normalize_material_name(goods.goods_name)
    alias_names = [goods.goods_name, *goods.aliases]
    normalized_aliases = [_norm_key(a) for a in alias_names if a]
    score = 0.0
    if qn == gn or mn == gn_plain:
        score = 0.95
    elif any(a and (a == mn or a == qn) for a in normalized_aliases):
        score = 0.92
    elif any(a and len(a) >= 2 and (a in mn or a in qn) for a in normalized_aliases):
        score = 0.86
    elif qn and qn in _norm_key(goods.content):
        # 规格/型号 token 直接命中知识文档内容（如 “6204-2RS”）
        score = 0.8
    elif qn and (qn in gn or gn in qn):
        score = 0.8 if qn in gn else 0.75
    elif mn and (mn in gn_plain or gn_plain in mn):
        score = 0.78
    else:
        qset, gset = set(mn), set(gn_plain + "".join(_norm_key(a) for a in goods.aliases))
        coverage = len(qset & gset) / max(len(qset), 1)
        score = 0.45 * coverage if coverage >= 0.55 else 0.0
    bonus = _spec_bonus(spec, goods.spec)
    if bonus > 0:
        score = min(1.0, score + bonus)
    elif bonus < 0 and score > 0:
        score = max(0.0, score + bonus)
    return round(max(0.0, min(1.0, score)), 4)


class MaterialKnowledgeBase:
    """商品目录物料知识库：支持构建、检索与 RAG 物料匹配。"""

    def __init__(self, docs: list[MaterialDoc], embedder: BatchEmbedder, *, embedding_mode: str = "local", dimensions: int = LOCAL_DIM):
        self.docs = docs
        self.by_id = {doc.goods_id: doc for doc in docs}
        self.embedder = embedder
        self.embedding_mode = embedding_mode
        self.dimensions = dimensions
        self.built_at = time.time()

    @classmethod
    def from_database(cls, db, *, embedder: BatchEmbedder | None = None, batch_size: int = 16) -> "MaterialKnowledgeBase":
        goods_rows = db.execute(text("""
            SELECT g.goods_id, g.goods_code, g.goods_name, g.spec, g.unit,
                   COALESCE(c.category_name, '') AS category_name
            FROM goods g LEFT JOIN goods_category c ON g.category_id = c.category_id
            ORDER BY g.goods_id
        """)).mappings().all()
        alias_rows = db.execute(text("SELECT goods_id, alias_name FROM material_alias ORDER BY alias_id")).mappings().all()
        db_aliases: dict[int, list[str]] = {}
        for row in alias_rows:
            db_aliases.setdefault(int(row["goods_id"]), []).append(str(row["alias_name"]))
        domain_aliases = _load_domain_aliases()
        docs: list[MaterialDoc] = []
        for row in goods_rows:
            gid = int(row["goods_id"])
            aliases: list[str] = []
            for alias in [*db_aliases.get(gid, []), *domain_aliases.get(gid, [])]:
                if alias and alias not in aliases and alias != row["goods_name"]:
                    aliases.append(alias)
            content = " ".join(
                part for part in [
                    row["goods_name"], row["goods_code"], row["spec"] or "", row["category_name"] or "", " ".join(aliases),
                ] if part
            )
            docs.append(MaterialDoc(
                goods_id=gid, goods_name=str(row["goods_name"]), spec=str(row["spec"] or ""),
                unit=str(row["unit"] or ""), goods_code=str(row["goods_code"] or ""),
                category=str(row["category_name"] or ""), aliases=aliases, content=content,
            ))
        idf = build_idf([doc.content for doc in docs]) if docs else {}
        emb = embedder or BatchEmbedder(batch_size=batch_size, idf=idf)
        if emb.idf is None:
            emb = BatchEmbedder(
                mode=emb.mode, batch_size=emb.batch_size, idf=idf, dim=emb.dim,
                remote_async_fn=emb.remote_async_fn, remote_sync_fn=emb.remote_sync_fn,
                timeout_seconds=emb.timeout_seconds,
            )
        outcome = emb.embed_sync([doc.content for doc in docs])
        for doc, vector in zip(docs, outcome.vectors):
            doc.vector = vector
        return cls(docs, emb, embedding_mode=outcome.mode, dimensions=outcome.dimensions)

    def search_vector(self, query_vector: list[float], top_k: int = DEFAULT_TOP_K, min_score: float = 0.0) -> list[dict[str, Any]]:
        scored = []
        for doc in self.docs:
            semantic = cosine(query_vector, doc.vector)
            if semantic >= min_score:
                scored.append({
                    "goodsId": doc.goods_id, "goodsName": doc.goods_name, "spec": doc.spec,
                    "content": doc.content, "score": round(semantic, 4),
                })
        scored.sort(key=lambda item: (item["score"], item["goodsId"]), reverse=True)
        return scored[: max(1, top_k)]

    def search(self, query: str, top_k: int = DEFAULT_TOP_K) -> list[dict[str, Any]]:
        outcome = self.embedder.embed_sync([query])
        return self.search_vector(outcome.vectors[0], top_k=top_k)

    def match_one(self, item: dict[str, Any], query_vector: list[float], top_k: int = DEFAULT_TOP_K) -> dict[str, Any]:
        material = str(item.get("material") or "").strip()
        spec = str(item.get("spec") or "").strip()
        hits = self.search_vector(query_vector, top_k=top_k)
        candidates: list[dict[str, Any]] = []
        for hit in hits:
            doc = self.by_id[int(hit["goodsId"])]
            lex = lexical_score(doc, material, spec)
            semantic = float(hit["score"])
            combined = round(0.72 * lex + 0.28 * semantic, 4)
            candidates.append({
                "goodsId": doc.goods_id, "goodsName": doc.goods_name, "goodsCode": doc.goods_code,
                "spec": doc.spec, "unit": doc.unit, "confidence": combined,
                "lexicalScore": lex, "semanticScore": round(semantic, 4),
                "matchedBy": "alias" if any(normalize_material_name(a) == normalize_material_name(material) for a in doc.aliases) else (
                    "name" if normalize_material_name(material) in normalize_material_name(doc.goods_name) or
                    normalize_material_name(doc.goods_name) in normalize_material_name(material) else "rag"
                ),
            })
        candidates.sort(key=lambda c: (c["confidence"], c["lexicalScore"]), reverse=True)
        best = candidates[0] if candidates else None
        if best is None or best["confidence"] < MATCH_THRESHOLD:
            return {"match": None, "candidates": candidates[:3], "ragHits": hits[:3]}
        return {
            "match": {
                "goodsId": best["goodsId"], "goodsName": best["goodsName"], "spec": best["spec"],
                "unit": best["unit"], "confidence": best["confidence"], "matchedBy": best["matchedBy"],
                "lexicalScore": best["lexicalScore"], "semanticScore": best["semanticScore"],
            },
            "candidates": candidates[:3],
            "ragHits": hits[:3],
        }

    def query_texts(self, items: list[dict[str, Any]]) -> list[str]:
        return [f"{item.get('material') or ''} {item.get('spec') or ''}".strip() for item in items]

    def match_items_with_vectors(self, items: list[dict[str, Any]], vectors: list[list[float]], top_k: int = DEFAULT_TOP_K) -> list[dict[str, Any]]:
        results = []
        for item, vector in zip(items, vectors):
            results.append(self.match_one(item, vector, top_k=top_k))
        return results

    def match_items_sync(self, items: list[dict[str, Any]], top_k: int = DEFAULT_TOP_K) -> tuple[list[dict[str, Any]], EmbeddingOutcome]:
        if not items:
            return [], EmbeddingOutcome([], self.embedding_mode, 0, self.dimensions)
        outcome = self.embedder.embed_sync(self.query_texts(items))
        return self.match_items_with_vectors(items, outcome.vectors, top_k=top_k), outcome

    async def match_items_async(self, items: list[dict[str, Any]], top_k: int = DEFAULT_TOP_K) -> tuple[list[dict[str, Any]], EmbeddingOutcome]:
        if not items:
            return [], EmbeddingOutcome([], self.embedding_mode, 0, self.dimensions)
        outcome = await self.embedder.embed_async(self.query_texts(items))
        results = await asyncio.to_thread(self.match_items_with_vectors, items, outcome.vectors, top_k)
        return results, outcome

    def status(self) -> dict[str, Any]:
        return {
            "documents": len(self.docs), "embeddingMode": self.embedding_mode,
            "dimensions": self.dimensions, "embedderBatchSize": self.embedder.batch_size,
            "matchThreshold": MATCH_THRESHOLD,
        }


_MATERIAL_KB: MaterialKnowledgeBase | None = None


def get_material_kb(*, refresh: bool = False, embedder: BatchEmbedder | None = None) -> MaterialKnowledgeBase:
    """进程级物料知识库单例（按需从主库商品目录构建，refresh=True 强制重建）。"""
    global _MATERIAL_KB
    if _MATERIAL_KB is None or refresh or embedder is not None:
        with ReadSessionLocal() as db:
            _MATERIAL_KB = MaterialKnowledgeBase.from_database(db, embedder=embedder)
    return _MATERIAL_KB


def reset_material_kb() -> None:
    """清空进程级知识库缓存（测试/重建目录后使用）。"""
    global _MATERIAL_KB
    _MATERIAL_KB = None


def apply_match(item: dict[str, Any], match_result: dict[str, Any]) -> dict[str, Any]:
    """把 RAG 匹配结果写回明细：命中则规范化物料名/规格，未命中保留原文并置空 goodsId。"""
    original_material = str(item.get("material") or "")
    item["extractedMaterial"] = original_material
    item["extractedSpec"] = str(item.get("spec") or "")
    item["candidates"] = match_result.get("candidates", [])
    hits = match_result.get("ragHits") or []
    item["ragHits"] = [{"goodsId": h["goodsId"], "goodsName": h["goodsName"], "score": h["score"]} for h in hits]
    match = match_result.get("match")
    field_conf = dict(item.get("fieldConfidence") or {})
    if match:
        item["material"] = match["goodsName"]
        item["goodsName"] = match["goodsName"]
        if match.get("spec"):
            item["spec"] = match["spec"]
        if match.get("unit"):
            item["unit"] = match["unit"]
        item["goodsId"] = match["goodsId"]
        item["matchConfidence"] = match["confidence"]
        item["confidence"] = match["confidence"]
        item["matchedBy"] = match["matchedBy"]
        item["matchDetail"] = {
            "lexicalScore": match["lexicalScore"], "semanticScore": match["semanticScore"],
            "confidence": match["confidence"],
        }
        field_conf["match"] = match["confidence"]
        field_conf["material"] = round(max(field_conf.get("material", 0.8), match["confidence"]), 4)
        if match.get("spec"):
            field_conf["spec"] = round(max(field_conf.get("spec", 0.7), 0.85), 4)
    else:
        item["goodsId"] = None
        item["goodsName"] = original_material
        item["matchConfidence"] = 0.0
        item["matchedBy"] = "none"
        field_conf["match"] = 0.0
    item["fieldConfidence"] = field_conf
    return item


async def build_material_kb_async(embedder: BatchEmbedder | None = None) -> MaterialKnowledgeBase:
    """异步构建物料知识库（用于性能实验中 Embedding 批量计算对比）。"""
    return await asyncio.to_thread(get_material_kb, refresh=True, embedder=embedder)
