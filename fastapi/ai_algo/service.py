"""AI 算法应用服务层：状态、人工反馈、准确率与最新实验报告读取。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import text

from ai_algo.material_kb import get_material_kb, reset_material_kb
from ai_algo.pipeline import get_pipeline
from core.database import engine

REPORTS_DIR = Path(__file__).resolve().parent / "reports"

REPORT_FILES = {
    "recognition": "recognition_eval_100.json",
    "ranking": "ranking_experiment.json",
    "performance": "ai_inference_benchmark.json",
}


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def read_report(kind: str) -> dict[str, Any] | None:
    filename = REPORT_FILES.get(kind)
    if not filename:
        return None
    return _read_json(REPORTS_DIR / filename)


def _evaluation_brief(report: dict[str, Any] | None) -> dict[str, Any] | None:
    """评测报告摘要（不向前端返回 100 份逐文档明细，避免状态接口响应过大）。"""
    if not report:
        return None
    return {
        "dataset": (report.get("dataset") or {}).get("name"),
        "provider": (report.get("dataset") or {}).get("provider"),
        "generatedAt": report.get("generatedAt"),
        "schemes": [
            {"scheme": row.get("scheme"), "label": row.get("label"),
             "metrics": row.get("metrics"), "latency": row.get("latency")}
            for row in report.get("results", [])
        ],
    }


def module_status() -> dict[str, Any]:
    """模块状态：方案、LLM 提供方就绪情况、物料知识库与缓存统计、最新评测摘要。"""
    pipeline = get_pipeline()
    try:
        kb = get_material_kb()
        kb_status = kb.status()
    except Exception as exc:
        kb_status = {"documents": 0, "error": str(exc)}
    live_ready = pipeline.llm.live.ready
    latest_eval = _evaluation_brief(read_report("recognition")) or {}

    return {
        "name": "ai_algo",
        "version": "1.0.0",
        "schemes": [
            {"key": "rules", "name": "OCR + 规则提取", "description": "确定性正则解析，无外部依赖"},
            {"key": "llm", "name": "OCR + LLM 提取", "description": "OpenAI 兼容大模型 JSON 结构化提取，失败回退规则"},
            {"key": "llm_rag", "name": "OCR + LLM + RAG 物料匹配", "description": "在 LLM 提取上叠加物料知识库召回与目录规范化"},
        ],
        "providers": {
            "auto": "live 可用则用 live，否则回退规则提取（不会静默使用离线模拟）",
            "live": "真实大模型调用",
            "offline": "仅用于离线评测/演示的确定性适配器，响应中会显式告警",
            "liveReady": live_ready,
            "offlineSimulated": True,
        },
        "materialKnowledgeBase": kb_status,
        "cache": pipeline.cache_stats(),
        "latestEvaluation": latest_eval,
    }


def refresh_material_kb() -> dict[str, Any]:
    reset_material_kb()
    status = get_material_kb(refresh=True).status()
    get_pipeline().cache.clear()
    return status


def feedback_accuracy_score(parsed_items: list[dict[str, Any]], corrected_items: list[dict[str, Any]] | None, feedback: str) -> float:
    """基于人工修正计算 0~1 准确率：按行对齐比较 material/spec/qty/unit/goodsId 五个字段。"""
    if feedback == "accepted" and not corrected_items:
        return 1.0
    corrected = corrected_items or []
    if not parsed_items and not corrected:
        return 1.0 if feedback == "accepted" else 0.0
    total_fields = max(len(parsed_items), len(corrected)) * 5
    if total_fields == 0:
        return 1.0
    correct = 0
    for idx in range(max(len(parsed_items), len(corrected))):
        pred = parsed_items[idx] if idx < len(parsed_items) else {}
        gold = corrected[idx] if idx < len(corrected) else {}
        for field in ("material", "spec", "qty", "unit", "goodsId"):
            if str(pred.get(field) if pred.get(field) is not None else "").strip().lower() == str(
                gold.get(field) if gold.get(field) is not None else ""
            ).strip().lower():
                correct += 1
    return round(correct / total_fields, 4)


def record_feedback(
    *,
    source: str = "ai_algo",
    engine_name: str = "unknown",
    raw_text: str,
    parsed_items: list[dict[str, Any]],
    feedback: str,
    corrected_items: list[dict[str, Any]] | None = None,
    accuracy_score: float | None = None,
    actor: str = "admin",
) -> dict[str, Any]:
    score = accuracy_score if accuracy_score is not None else feedback_accuracy_score(parsed_items, corrected_items, feedback)
    with engine.begin() as conn:
        result = conn.execute(
            text("""
                INSERT INTO recognition_feedback
                    (source, engine, raw_text, parsed_json, confidence, feedback,
                     corrected_json, accuracy_score, create_by)
                VALUES (:src, :eng, :raw, :parsed, :conf, :fb, :corr, :score, :actor)
            """),
            {
                "src": source[:32], "eng": engine_name[:32], "raw": raw_text[:10000],
                "parsed": json.dumps(parsed_items, ensure_ascii=False, default=str)[:60000],
                "conf": 0.85 if feedback == "accepted" else 0.5,
                "fb": feedback,
                "corr": json.dumps(corrected_items, ensure_ascii=False, default=str)[:60000] if corrected_items else None,
                "score": float(score), "actor": actor[:64],
            },
        )
        feedback_id = int(result.lastrowid)
    return {"feedbackId": feedback_id, "accuracyScore": round(float(score), 4), "feedback": feedback}


def accuracy_summary(source: str | None = None) -> dict[str, Any]:
    sql = """
        SELECT source, engine, COUNT(*) AS total,
               SUM(CASE WHEN feedback = 'accepted' THEN 1 ELSE 0 END) AS accepted,
               SUM(CASE WHEN feedback = 'corrected' THEN 1 ELSE 0 END) AS corrected,
               ROUND(AVG(accuracy_score), 4) AS accuracy_rate
        FROM recognition_feedback WHERE 1=1
    """
    params: dict[str, Any] = {}
    if source:
        sql += " AND source = :src"
        params["src"] = source
    sql += " GROUP BY source, engine ORDER BY total DESC"
    with engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), params).fetchall()]
    total = sum(int(r["total"]) for r in rows)
    accepted = sum(int(r["accepted"]) for r in rows)
    weighted = sum(float(r["accuracy_rate"] or 0) * int(r["total"]) for r in rows)
    feedback_data = {
        "total": total, "accepted": accepted, "corrected": total - accepted,
        "accuracyRate": round(weighted / total, 4) if total else 0.0,
        "acceptedRate": round(accepted / total, 4) if total else 0.0,
        "byEngine": rows,
    }
    report = read_report("recognition") or {}
    return {"feedback": feedback_data, "latestEvaluation": _evaluation_brief(report) or None}


def material_kb_search(query: str, top_k: int = 5) -> dict[str, Any]:
    kb = get_material_kb()
    hits = kb.search(query, top_k=max(1, min(top_k, 10)))
    return {"query": query, "hits": hits, "knowledgeBase": kb.status()}


__all__ = [
    "REPORTS_DIR", "REPORT_FILES", "accuracy_summary", "feedback_accuracy_score",
    "material_kb_search", "module_status", "read_report", "record_feedback", "refresh_material_kb",
]
