"""RAG 知识检索与图片 OCR 验收测试（离线可跑，保持既有识单契约）。"""

from __future__ import annotations

import base64

from agent.ocr import OcrEngineError, decode_image, extract_text_from_image
from agent.rag.embeddings import cosine, local_embedding
from agent.rag.retriever import retrieve, status, sync_knowledge
from core.config import settings

# 1x1 透明 PNG，用于图片载荷校验
PNG_B64 = base64.b64encode(
    base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
).decode("ascii")


def test_local_embedding_and_cosine():
    a = local_embedding("仓储单据状态机 草稿 待审核 已审核")
    b = local_embedding("仓储单据状态机 草稿 待审核 已审核")
    c = local_embedding("供应商评估与采购订单交付")
    assert cosine(a, b) > 0.99
    assert cosine(a, c) < 0.5
    assert cosine(a, []) == 0.0


def test_sync_and_retrieve_knowledge(monkeypatch, tmp_path):
    """离线本地向量同步幂等，检索命中业务规则块。"""
    monkeypatch.setattr(settings, "rag_db_path", str(tmp_path / "ai_rag.db"))
    monkeypatch.setattr(settings, "rag_embedding_mode", "local")
    monkeypatch.setattr(settings, "rag_enabled", True)

    first = sync_knowledge()
    assert first["inserted"] == first["total"] >= 8
    second = sync_knowledge()
    assert second["inserted"] == 0 and second["skipped"] == first["total"]
    assert status()["chunks"] == first["total"]

    hits = retrieve("单据状态机 草稿 审核 执行", top_k=2)
    assert hits and "仓储单据状态机" in hits[0]["title"]
    assert hits[0]["score"] > 0
    assert retrieve("") == []


def test_rag_routes(monkeypatch, client, admin_headers, tmp_path):
    monkeypatch.setattr(settings, "rag_db_path", str(tmp_path / "ai_rag.db"))
    monkeypatch.setattr(settings, "rag_embedding_mode", "local")

    assert client.get("/agent/rag/status", headers=admin_headers).json()["code"] == 200
    reindex = client.post("/agent/rag/reindex", headers=admin_headers).json()
    assert reindex["code"] == 200 and reindex["data"]["inserted"] >= 8
    search = client.get("/agent/rag/search", params={"q": "冻结库存不可出库"}, headers=admin_headers).json()
    assert search["code"] == 200 and search["data"]["hits"]
    assert client.get("/agent/rag/search", headers=admin_headers).json()["code"] == 400


def test_ocr_decode_and_engine_selection(monkeypatch):
    assert decode_image(PNG_B64).startswith(b"\x89PNG")
    try:
        decode_image("!!!not-base64!!!")
    except OcrEngineError:
        pass
    else:
        raise AssertionError("非法 base64 应拒绝")

    monkeypatch.setattr(settings, "ocr_engine", "none")
    try:
        extract_text_from_image(PNG_B64)
    except OcrEngineError as exc:
        assert "禁用" in str(exc)
    else:
        raise AssertionError("none 引擎应拒绝识别")

    monkeypatch.setattr(settings, "ocr_engine", "vision")
    monkeypatch.setattr("agent.ocr.vision_ocr", lambda raw: "螺丝;螺母")
    assert extract_text_from_image(PNG_B64) == ("螺丝;螺母", "vision")


def test_recognize_with_image_ocr_keeps_contract(monkeypatch, client, admin_headers):
    """传 imageBase64 且无 ocrText 时走视觉 OCR，候选与确认令牌契约不变。"""
    monkeypatch.setattr(settings, "ocr_engine", "vision")
    monkeypatch.setattr("agent.ocr.vision_ocr", lambda raw: "不锈钢螺丝")

    resp = client.post(
        "/agent/document/recognize",
        json={"imageBase64": PNG_B64},
        headers=admin_headers,
    ).json()
    assert resp["code"] == 200
    assert resp["data"]["ocrEngine"] == "vision"
    assert resp["data"]["items"][0]["rawText"] == "不锈钢螺丝"
    assert resp["data"]["confirmToken"]
    assert resp["data"]["recognitionPayload"]["imageHash"]


def test_recognize_ocr_failure_returns_business_error(monkeypatch, client, admin_headers):
    monkeypatch.setattr(settings, "ocr_engine", "vision")
    monkeypatch.setattr("agent.ocr.vision_ocr", lambda raw: (_ for _ in ()).throw(OcrEngineError("模型不支持视觉")))
    resp = client.post(
        "/agent/document/recognize",
        json={"imageBase64": PNG_B64},
        headers=admin_headers,
    ).json()
    assert resp["code"] == 400
    assert "模型不支持视觉" in resp["msg"]
