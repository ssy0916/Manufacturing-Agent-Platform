"""RAG 知识库同步与检索：独立 SQLite 存储，幂等写入，向量相似度排序。

独立库 data/ai_rag.db 与 ai_checkpoint.db 同属 AI 运行时，不争抢主库 data/wms.db 写锁；
检索失败（如磁盘只读）一律降级为空结果，不阻断 /agent/chat 主链路。
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from agent.rag.embeddings import build_idf, cosine, embedding, set_default_idf
from agent.rag.knowledge import KNOWLEDGE_DOCS, chunk_documents
from core.config import settings
from core.database import BASE_DIR

logger = logging.getLogger("wms.rag")
set_default_idf(build_idf([f"{d['title']} {d['content']}" for d in KNOWLEDGE_DOCS]))


def rag_db_path() -> Path:
    path = Path(settings.rag_db_path) if settings.rag_db_path else BASE_DIR / "data" / "ai_rag.db"
    if not path.is_absolute():
        path = BASE_DIR / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(rag_db_path()), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rag_chunk (
            chunk_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            embedding_mode TEXT NOT NULL,
            dimensions INTEGER NOT NULL,
            embedding TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    return conn


def sync_knowledge(force: bool = False) -> dict:
    """把内置业务知识幂等同步到向量库；返回同步统计。"""
    chunks = chunk_documents()
    inserted = updated = skipped = 0
    with _connect() as conn:
        existing = {r["chunk_id"]: r for r in conn.execute("SELECT * FROM rag_chunk")}
        for chunk in chunks:
            vec, mode, dims = embedding(f"{chunk['title']} {chunk['content']}")
            row = existing.get(chunk["chunkId"])
            if row and not force and row["embedding_mode"] == mode and row["dimensions"] == dims:
                skipped += 1
                continue
            conn.execute("""
                INSERT INTO rag_chunk
                    (chunk_id, source, title, content, embedding_mode, dimensions, embedding, updated_at)
                VALUES (:id, :source, :title, :content, :mode, :dims, :vec, :now)
                ON CONFLICT(chunk_id) DO UPDATE SET
                    source=excluded.source, title=excluded.title, content=excluded.content,
                    embedding_mode=excluded.embedding_mode, dimensions=excluded.dimensions,
                    embedding=excluded.embedding, updated_at=excluded.updated_at
            """, {
                "id": chunk["chunkId"], "source": chunk["source"],
                "title": chunk["title"], "content": chunk["content"],
                "mode": mode, "dims": dims, "vec": json.dumps(vec),
                "now": datetime.now().isoformat(timespec="seconds"),
            })
            if row:
                updated += 1
            else:
                inserted += 1
    return {"inserted": inserted, "updated": updated, "skipped": skipped, "total": len(chunks)}


def retrieve(query: str, top_k: int | None = None, min_score: float = 0.06) -> list[dict]:
    """按余弦相似度检索 Top-K 知识片段；结果含 score/title/content/source。"""
    if not (settings.rag_enabled):
        return []
    query = (query or "").strip()
    if not query:
        return []
    k = max(1, min(top_k or settings.rag_top_k, 10))
    try:
        qvec, mode, dims = embedding(query)
        with _connect() as conn:
            rows = conn.execute(
                "SELECT * FROM rag_chunk WHERE embedding_mode = ? AND dimensions = ?",
                (mode, dims),
            ).fetchall()
        scored = []
        for row in rows:
            vec = json.loads(row["embedding"])
            score = cosine(qvec, vec)
            if score >= min_score:
                scored.append({
                    "chunkId": row["chunk_id"], "source": row["source"],
                    "title": row["title"], "content": row["content"],
                    "score": round(score, 4),
                })
        scored.sort(key=lambda item: item["score"], reverse=True)
        return scored[:k]
    except Exception as exc:
        logger.warning("RAG 检索失败，降级为空上下文: %s", exc)
        return []


def status() -> dict:
    """返回知识库状态（块数、向量模式、维度分布）。"""
    try:
        with _connect() as conn:
            rows = conn.execute("SELECT embedding_mode, dimensions, COUNT(*) AS cnt FROM rag_chunk GROUP BY 1, 2").fetchall()
        return {
            "enabled": bool(settings.rag_enabled),
            "embeddingMode": settings.rag_embedding_mode,
            "dbPath": str(rag_db_path()),
            "chunks": sum(int(r["cnt"]) for r in rows),
            "modes": [{"mode": r["embedding_mode"], "dimensions": r["dimensions"], "count": r["cnt"]} for r in rows],
        }
    except Exception as exc:
        logger.warning("RAG 状态读取失败: %s", exc)
        return {"enabled": False, "error": str(exc), "chunks": 0}


def knowledge_context(query: str) -> str:
    """把检索结果压成可注入主管 system_prompt 的简洁上下文。"""
    hits = retrieve(query)
    if not hits:
        return ""
    return "\n".join(f"[{h['title']}] {h['content']}" for h in hits)
