"""RAG 向量化：远程 OpenAI 兼容 Embeddings + 纯标准库本地回退。

==================== 为什么保留本地向量 ====================
演示环境与离线测试没有外部向量服务 API Key；本地字符 n-gram + IDF 哈希向量无第三方依赖、
结果确定、可解释且零网络开销，保证 RAG 功能在任何环境都能运行。
配置 rag_embedding_mode=remote 时优先调用 OpenAI 兼容 /embeddings，
失败自动降级 local 并在知识库元数据中标注实际模式，不阻断主链路。
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

import httpx

from core.config import settings

LOCAL_DIM = 256
_PUNCT = re.compile(r"[\s，。、；：！？（）()\[\]{}<>/\\|,.;:!?\"'`~@#$%^&*_=+—\-]+")
_REMOTE_UNAVAILABLE = False  # auto 模式下远程失败后进程内禁用，避免每轮对话重复超时
_DEFAULT_IDF: dict[str, float] | None = None


class RemoteEmbeddingError(RuntimeError):
    """远程向量服务不可用或返回格式异常。"""


def _normalize(text: str) -> str:
    return _PUNCT.sub("", (text or "").lower())


def extract_grams(text: str) -> list[tuple[str, float]]:
    """提取字符 1/2/3-gram 并附基础权重。"""
    clean = _normalize(text)
    grams: list[tuple[str, float]] = []
    for ch in clean:
        grams.append((ch, 0.2))
    for i in range(len(clean) - 1):
        grams.append((clean[i:i + 2], 1.0))
    for i in range(len(clean) - 2):
        grams.append((clean[i:i + 3], 1.3))
    return grams


def build_idf(docs: list[str]) -> dict[str, float]:
    """基于知识库语料计算 n-gram 的 IDF，抑制通用词噪声。"""
    df: Counter[str] = Counter()
    for doc in docs:
        for gram, _ in set(extract_grams(doc)):
            df[gram] += 1
    n = max(len(docs), 1)
    return {gram: math.log((n + 1) / (count + 1)) + 1.0 for gram, count in df.items()}


def set_default_idf(idf: dict[str, float]) -> None:
    global _DEFAULT_IDF
    _DEFAULT_IDF = idf


def local_embedding(text: str, dim: int = LOCAL_DIM, idf: dict[str, float] | None = None) -> list[float]:
    """确定性 IDF 加权 n-gram 哈希向量（双哈希分散碰撞，L2 归一化）。"""
    weights = idf if idf is not None else _DEFAULT_IDF
    fallback_idf = max(weights.values()) if weights else 2.0
    vec = [0.0] * dim
    seen: dict[str, float] = {}
    for gram, base in extract_grams(text):
        seen[gram] = seen.get(gram, 0.0) + base * (weights.get(gram, fallback_idf) if weights else 1.0)
    for gram, weight in seen.items():
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=4).digest()
        h1 = int.from_bytes(digest[:2], "big")
        h2 = int.from_bytes(digest[2:], "big")
        vec[h1 % dim] += weight
        vec[h2 % dim] += weight * 0.5
    norm = math.sqrt(sum(v * v for v in vec))
    return [round(v / norm, 6) for v in vec] if norm else vec


def remote_embedding(text: str) -> list[float]:
    """调用 OpenAI 兼容 /embeddings 接口。"""
    key = (settings.llm_api_key or "").strip()
    if not key:
        raise RemoteEmbeddingError("未配置 LLM_API_KEY，无法使用远程向量模型")
    base = (settings.llm_api_base or "https://api.deepseek.com").rstrip("/")
    url = base + "/embeddings"
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.post(
                url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": settings.rag_embedding_model, "input": text},
            )
            resp.raise_for_status()
            body = resp.json()
        values = body["data"][0]["embedding"]
        if not isinstance(values, list) or not values:
            raise ValueError("empty embedding")
        return [float(v) for v in values]
    except Exception as exc:
        raise RemoteEmbeddingError(str(exc)) from exc


def embedding(text: str) -> tuple[list[float], str, int]:
    """返回 (向量, 实际模式, 维度)；remote 失败自动回退 local。"""
    global _REMOTE_UNAVAILABLE
    mode = (settings.rag_embedding_mode or "auto").strip().lower()
    want_remote = mode == "remote" or (
        mode == "auto" and not _REMOTE_UNAVAILABLE and bool((settings.llm_api_key or "").strip())
    )
    if want_remote:
        try:
            vec = remote_embedding(text)
            return vec, "remote", len(vec)
        except RemoteEmbeddingError:
            if mode == "auto":
                _REMOTE_UNAVAILABLE = True
    return local_embedding(text), "local", LOCAL_DIM


def cosine(a: list[float], b: list[float]) -> float:
    """余弦相似度；维度不一致时返回 0（避免混入不同模型的向量）。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0
