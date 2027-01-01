"""独立 AI 算法应用模块路由（/ai-algo）：识别、反馈、准确率、评测/实验报告读取。

与业务路由解耦：本路由不直接建单、不改库存；识别只返回候选与字段级置信度。
- 读取类接口：任意登录用户；
- 识别 / 反馈 / 重建知识库：仅管理员；
- 依赖外部大模型的识别在密钥缺失时显式回退规则并返回 warning，不静默使用离线模拟。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query
from pydantic import BaseModel, Field

from agent.document_parser import DocumentParseError
from ai_algo import service
from ai_algo.pipeline import recognize_inquiry
from core.deps import LoginUserDep
from core.response import fail, ok

router = APIRouter(prefix="/ai-algo", tags=["AI 算法应用"])


def _require_admin(login_user) -> str:
    if login_user.role != "admin":
        from core.exceptions import ForbiddenError

        raise ForbiddenError("AI 算法识别、反馈与知识库重建仅管理员可用")
    return str(login_user.userId)


class RecognizeBody(BaseModel):
    ocrText: str = Field(default="", max_length=20000)
    fileName: str = Field(default="", max_length=255)
    contentBase64: str | None = Field(default=None, description="PDF 或图片 base64")
    pdfBase64: str | None = Field(default=None, description="PDF base64（contentBase64 别名）")
    engine: str | None = Field(default=None, max_length=32, description="图片 OCR 引擎 vision / tesseract / none")
    scheme: str = Field(default="auto", pattern="^(auto|rules|llm|llm_rag)$")
    provider: str = Field(default="auto", pattern="^(auto|live|offline)$", description="offline 仅用于离线演示/实验，会显式告警")
    useCache: bool = True


@router.get("/status")
def ai_algo_status(_: LoginUserDep):
    """模块能力、模型就绪状态、物料知识库、缓存与最新评测摘要。"""
    return ok(service.module_status())


@router.post("/recognize")
def ai_algo_recognize(body: RecognizeBody, login_user: LoginUserDep):
    """独立识单入口：解析 → 规则/LLM 提取 → 可选 RAG 物料匹配 → 字段级置信度。"""
    _require_admin(login_user)
    try:
        result = recognize_inquiry(
            ocr_text=body.ocrText, file_name=body.fileName,
            content_base64=body.contentBase64 or body.pdfBase64, engine=body.engine,
            scheme=body.scheme, provider=body.provider, use_cache=body.useCache,
        )
    except DocumentParseError as exc:
        return fail(400, f"询价单解析失败: {exc}")
    except Exception as exc:
        return fail(400, f"询价单识别失败: {exc}")
    return ok(result, "识别完成，请人工核对候选与置信度")


class FeedbackBody(BaseModel):
    source: str = Field(default="ai_algo", max_length=32)
    engine: str = Field(default="unknown", max_length=32)
    rawText: str = Field(min_length=1, max_length=20000)
    parsedItems: list[dict[str, Any]] = Field(default_factory=list)
    feedback: str = Field(pattern="^(accepted|corrected)$")
    correctedItems: list[dict[str, Any]] | None = None
    accuracyScore: float | None = Field(default=None, ge=0, le=1)


@router.post("/feedback")
def ai_algo_feedback(body: FeedbackBody, login_user: LoginUserDep):
    """人工反馈（接受/修正）；未传 accuracyScore 时按修正前后字段一致率自动计算。"""
    actor = _require_admin(login_user)
    if body.feedback == "corrected" and body.correctedItems is None:
        return fail(400, "corrected 反馈需提供 correctedItems 以便计算准确率")
    data = service.record_feedback(
        source=body.source, engine_name=body.engine, raw_text=body.rawText,
        parsed_items=body.parsedItems, feedback=body.feedback,
        corrected_items=body.correctedItems, accuracy_score=body.accuracyScore, actor=actor,
    )
    return ok(data, "识单反馈已记录")


@router.get("/accuracy")
def ai_algo_accuracy(source: str | None = None, _: LoginUserDep = None):
    """人工反馈准确率 + 最新独立评测报告摘要。"""
    return ok(service.accuracy_summary(source), "识单准确率统计")


@router.get("/evaluation/latest")
def ai_algo_evaluation_latest(_: LoginUserDep):
    """读取最新 100 份标注集三方案评测报告（JSON）。"""
    report = service.read_report("recognition")
    if not report:
        return fail(404, "尚无识别评测报告，请运行 python -m ai_algo.evaluate")
    return ok(report)


@router.get("/ranking/latest")
def ai_algo_ranking_latest(_: LoginUserDep):
    """读取最新供应商多特征排序实验报告（JSON）。"""
    report = service.read_report("ranking")
    if not report:
        return fail(404, "尚无排序实验报告，请运行 python -m ai_algo.ranking")
    return ok(report)


@router.get("/performance/latest")
def ai_algo_performance_latest(_: LoginUserDep):
    """读取最新 AI 推理性能优化实验报告（JSON）。"""
    report = service.read_report("performance")
    if not report:
        return fail(404, "尚无性能实验报告，请运行 python -m experiments.ai_inference_benchmark")
    return ok(report)


@router.get("/material-kb/search")
def ai_algo_material_search(
    q: str = Query(default="", max_length=300, description="物料名称或规格"),
    topK: int = Query(default=5, ge=1, le=10),
    _: LoginUserDep = None,
):
    """调试/展示用：检索物料知识库 Top-K 文档及语义分。"""
    if not q.strip():
        return fail(400, "请输入检索词")
    return ok(service.material_kb_search(q.strip(), top_k=topK))


@router.post("/material-kb/reindex")
def ai_algo_material_reindex(login_user: LoginUserDep):
    """管理员重建物料知识库向量（商品/别名变更后调用）。"""
    _require_admin(login_user)
    return ok(service.refresh_material_kb(), "物料知识库已重建")
