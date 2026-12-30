"""RAG 知识检索接口：状态查询、知识库重建与语义检索（需登录）。"""

from __future__ import annotations

from fastapi import APIRouter, Query

from agent.rag import retrieve, status, sync_knowledge
from core.deps import AdminDep, LoginUserDep
from core.response import fail, ok

router = APIRouter(prefix="/agent/rag", tags=["AI 知识检索"])


@router.get("/status")
def rag_status(_: LoginUserDep):
    """查询知识库块数、向量模式与存储位置。"""
    return ok(status())


@router.post("/reindex")
def rag_reindex(_: AdminDep):
    """管理员重建/同步内置业务知识向量库（幂等）。"""
    try:
        return ok(sync_knowledge(force=True), "知识库已同步")
    except Exception as exc:
        return fail(500, f"知识库同步失败: {exc}")


@router.get("/search")
def rag_search(
    _: LoginUserDep,
    q: str = Query(default="", max_length=500, description="检索问题"),
    topK: int = Query(default=3, ge=1, le=10),
):
    """按向量相似度返回 Top-K 业务规则片段（只读，不改写业务数据）。"""
    if not q.strip():
        return fail(400, "请输入检索问题")
    return ok({"query": q, "hits": retrieve(q, top_k=topK)})
