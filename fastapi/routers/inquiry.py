"""
询价单与供应商比价路由：AI 识别 → 自动询价 → 报价收集 → 比价 → 生成销售/采购订单与应收应付。

所有接口沿用既有 {code,msg,data} / {code,msg,rows,total} 契约；
/wms/* 由 rbac_middleware 统一鉴权（GET 任意登录用户，写操作仅管理员）；
写操作在事务内执行，支持 request_id 幂等，不直接改动库存数量。
"""

from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Body, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from core.automation import (
    bind_materials,
    compare_quotes,
    dispatch_supplier_inquiries,
    exists_row,
    generate_orders_from_comparison,
    next_biz_no,
    parse_and_bind,
)
from core.database import engine
from core.deps import LoginUserDep
from core.exceptions import ForbiddenError
from core.response import fail, ok, table
from core.idempotency import pick_request_id

router = APIRouter(tags=["询价与供应商比价"])


def _require_admin(login_user) -> str:
    if login_user.role != "admin":
        raise ForbiddenError("询价、比价与订单生成仅管理员可用")
    return str(login_user.userId)


class ParseRequest(BaseModel):
    ocrText: str = Field(default="", max_length=20000)
    fileName: str = Field(default="", max_length=255)
    contentBase64: str | None = Field(default=None, description="PDF 或图片的 base64 内容")
    pdfBase64: str | None = Field(default=None, description="PDF base64（contentBase64 的别名）")
    engine: str | None = Field(default=None, description="vision / tesseract / none")


@router.post("/agent/inquiry/parse")
def parse_inquiry(body: ParseRequest, login_user: LoginUserDep):
    """解析 PDF/图片/文字询价单，自动提取物料、规格、数量并匹配商品目录（不建单）。"""
    _require_admin(login_user)
    try:
        parsed = parse_and_bind(
            ocr_text=body.ocrText, file_name=body.fileName,
            content_base64=body.contentBase64 or body.pdfBase64, engine=body.engine,
        )
    except Exception as exc:
        return fail(400, f"询价单解析失败: {exc}")
    return ok({
        "fileType": parsed["fileType"],
        "engine": parsed["engine"],
        "extractor": parsed["extractor"],
        "text": parsed["text"][:4000],
        "items": parsed["items"],
    }, "解析完成，请人工核对候选物料")


class CreateInquiryRequest(BaseModel):
    customerId: int | None = None
    externalUserId: str | None = Field(default=None, max_length=64)
    rawText: str = Field(default="", max_length=10000)
    fileName: str | None = Field(default=None, max_length=255)
    contentBase64: str | None = None
    ocrText: str = Field(default="", max_length=10000)
    requestId: str | None = Field(default=None, max_length=64)


@router.get("/wms/inquiry/list")
def list_inquiries(_: LoginUserDep, customerId: int | None = None, status: int | None = None,
                   limit: int = Query(default=100, ge=1, le=500)):
    """询价单列表（含物料行数与报价数）。"""
    sql = """
        SELECT io.inquiry_id AS inquiryId, io.inquiry_no AS inquiryNo, io.source,
               io.customer_id AS customerId, c.customer_name AS customerName,
               io.file_name AS fileName, io.file_type AS fileType, io.status,
               io.create_by AS createBy, io.create_time AS createTime,
               (SELECT COUNT(*) FROM inquiry_item ii WHERE ii.inquiry_id = io.inquiry_id) AS itemCount,
               (SELECT COUNT(*) FROM supplier_quote q WHERE q.inquiry_id = io.inquiry_id) AS quoteCount
        FROM inquiry_order io LEFT JOIN customer c ON io.customer_id = c.customer_id
        WHERE 1=1
    """
    params: dict[str, Any] = {"limit": limit}
    if customerId is not None:
        sql += " AND io.customer_id = :cid"
        params["cid"] = customerId
    if status is not None:
        sql += " AND io.status = :st"
        params["st"] = status
    sql += " ORDER BY io.inquiry_id DESC LIMIT :limit"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


@router.get("/wms/inquiry/{inquiry_id}")
def get_inquiry(inquiry_id: int, _: LoginUserDep):
    """询价单详情：明细、供应商询价邀请、报价与比价结果。"""
    with engine.connect() as conn:
        head = conn.execute(text("""
            SELECT io.*, c.customer_name AS customerName
            FROM inquiry_order io LEFT JOIN customer c ON io.customer_id = c.customer_id
            WHERE io.inquiry_id = :id
        """), {"id": inquiry_id}).first()
        if not head:
            return fail(404, "询价单不存在")
        items = conn.execute(text("""
            SELECT item_id AS itemId, line_no AS lineNo, raw_text AS rawText,
                   goods_id AS goodsId, goods_name AS goodsName, spec, qty, unit, confidence
            FROM inquiry_item WHERE inquiry_id = :id ORDER BY line_no
        """), {"id": inquiry_id}).fetchall()
        si = conn.execute(text("""
            SELECT si.si_id AS siId, si.si_no AS siNo, si.supplier_id AS supplierId,
                   s.supplier_name AS supplierName, si.channel, si.status, si.sent_at AS sentAt
            FROM supplier_inquiry si JOIN supplier s ON si.supplier_id = s.supplier_id
            WHERE si.inquiry_id = :id ORDER BY si.si_id
        """), {"id": inquiry_id}).fetchall()
        quotes = conn.execute(text("""
            SELECT q.quote_id AS quoteId, q.supplier_id AS supplierId, s.supplier_name AS supplierName,
                   q.goods_id AS goodsId, g.goods_name AS goodsName, q.unit_price AS unitPrice,
                   q.qty, q.lead_days AS leadDays, q.create_time AS createTime
            FROM supplier_quote q
            JOIN supplier s ON q.supplier_id = s.supplier_id
            LEFT JOIN goods g ON q.goods_id = g.goods_id
            WHERE q.inquiry_id = :id ORDER BY q.quote_id
        """), {"id": inquiry_id}).fetchall()
        comparison = conn.execute(text("""
            SELECT c.*, s.supplier_name AS recommendedSupplierName
            FROM comparison_result c LEFT JOIN supplier s ON c.recommended_supplier_id = s.supplier_id
            WHERE c.inquiry_id = :id ORDER BY c.goods_id
        """), {"id": inquiry_id}).fetchall()
    return ok({
        "inquiry": dict(head._mapping),
        "items": [dict(r._mapping) for r in items],
        "supplierInquiries": [dict(r._mapping) for r in si],
        "quotes": [dict(r._mapping) for r in quotes],
        "comparison": [dict(r._mapping) for r in comparison],
    })


@router.post("/wms/inquiry/create")
def create_inquiry(body: CreateInquiryRequest, request: Request, login_user: LoginUserDep):
    """手工录入询价单（与企微捕获同表），可选立即执行 AI 物料提取。"""
    actor = _require_admin(login_user)
    request_id = body.requestId or pick_request_id(request, body.model_dump())
    try:
        with engine.begin() as conn:
            try:
                no = next_biz_no(conn, "XJ")
                res = conn.execute(
                    text("""
                        INSERT INTO inquiry_order
                            (inquiry_no, source, customer_id, external_user_id, raw_text,
                             file_name, status, request_id, create_by)
                        VALUES (:no, 'manual', :cid, :ext, :raw, :fname, 0, :rid, :actor)
                    """),
                    {"no": no, "cid": body.customerId, "ext": body.externalUserId,
                     "raw": (body.ocrText or body.rawText)[:10000], "fname": body.fileName,
                     "rid": request_id, "actor": actor},
                )
            except IntegrityError:
                return fail(409, "重复的 requestId，询价单已存在")
            inquiry_id = int(res.lastrowid)
            parsed = None
            parsed_text = body.ocrText or body.rawText
            if parsed_text or body.contentBase64 or body.fileName:
                try:
                    parsed = parse_and_bind(
                        ocr_text=parsed_text, file_name=body.fileName or "",
                        content_base64=body.contentBase64,
                    )
                    for line_no, item in enumerate(parsed["items"], start=1):
                        conn.execute(
                            text("""
                                INSERT INTO inquiry_item
                                    (inquiry_id, line_no, raw_text, goods_id, goods_name, spec, qty, unit, confidence)
                                VALUES (:iid, :ln, :raw, :gid, :gname, :spec, :qty, :unit, :conf)
                            """),
                            {"iid": inquiry_id, "ln": line_no,
                             "raw": str(item.get("rawText") or "")[:500], "gid": item.get("goodsId"),
                             "gname": str(item.get("goodsName") or "")[:150],
                             "spec": str(item.get("spec") or "")[:150], "qty": int(item.get("qty") or 1),
                             "unit": str(item.get("unit") or "")[:20],
                             "conf": float(item.get("confidence") or 0)},
                        )
                    conn.execute(text("UPDATE inquiry_order SET status = 1 WHERE inquiry_id = :iid"),
                                 {"iid": inquiry_id})
                except Exception:
                    parsed = None
    except Exception as exc:
        return fail(400, f"创建询价单失败: {exc}")
    return ok({"inquiryId": inquiry_id, "inquiryNo": no, "parsed": parsed}, "询价单已创建")


@router.post("/wms/inquiry/{inquiry_id}/recognize")
def recognize_inquiry(inquiry_id: int, body: ParseRequest = Body(default=ParseRequest()),
                      login_user: LoginUserDep = None):
    """重跑 AI 识别（可补充图片/PDF/OCR 文本），覆盖未询价前的物料明细。"""
    _require_admin(login_user)
    with engine.begin() as conn:
        row = conn.execute(text("SELECT raw_text, file_name, status FROM inquiry_order WHERE inquiry_id = :id"),
                           {"id": inquiry_id}).first()
        if not row:
            return fail(404, "询价单不存在")
        if row["status"] >= 2:
            return fail(409, "询价单已发起供应商询价，不可覆盖识别结果")
        try:
            parsed = parse_and_bind(
                ocr_text=body.ocrText or row["raw_text"] or "",
                file_name=body.fileName or row["file_name"] or "",
                content_base64=body.contentBase64,
                engine=body.engine,
            )
        except Exception as exc:
            return fail(400, f"识别失败: {exc}")
        conn.execute(text("DELETE FROM inquiry_item WHERE inquiry_id = :id"), {"id": inquiry_id})
        for line_no, item in enumerate(parsed["items"], start=1):
            conn.execute(
                text("""
                    INSERT INTO inquiry_item
                        (inquiry_id, line_no, raw_text, goods_id, goods_name, spec, qty, unit, confidence)
                    VALUES (:iid, :ln, :raw, :gid, :gname, :spec, :qty, :unit, :conf)
                """),
                {"iid": inquiry_id, "ln": line_no, "raw": str(item.get("rawText") or "")[:500],
                 "gid": item.get("goodsId"), "gname": str(item.get("goodsName") or "")[:150],
                 "spec": str(item.get("spec") or "")[:150], "qty": int(item.get("qty") or 1),
                 "unit": str(item.get("unit") or "")[:20], "conf": float(item.get("confidence") or 0)},
            )
        conn.execute(text("UPDATE inquiry_order SET status = 1 WHERE inquiry_id = :id"), {"id": inquiry_id})
    return ok({"inquiryId": inquiry_id, "items": parsed["items"], "engine": parsed["engine"],
               "extractor": parsed["extractor"]}, "AI 识别完成")


class DispatchRequest(BaseModel):
    supplierIds: list[int] = Field(min_length=1, max_length=20)
    channel: str = Field(default="mock", pattern="^(mock|wecom)$")


@router.post("/wms/inquiry/{inquiry_id}/send")
def send_inquiries(inquiry_id: int, body: DispatchRequest, login_user: LoginUserDep):
    """自动向供应商发起询价（wecom 走企微开放 API，mock 仅落发送载荷）。"""
    _require_admin(login_user)
    try:
        with engine.begin() as conn:
            results = dispatch_supplier_inquiries(conn, inquiry_id, body.supplierIds, body.channel)
    except ValueError as exc:
        return fail(400, str(exc))
    except Exception as exc:
        return fail(400, f"发起供应商询价失败: {exc}")
    return ok(results, "询价邀请已生成")


class QuoteRequest(BaseModel):
    inquiryId: int
    supplierInquiryId: int | None = None
    supplierId: int
    goodsId: int
    unitPrice: float = Field(gt=0)
    qty: int = Field(gt=0, default=1)
    leadDays: int = Field(ge=0, default=0)
    validUntil: date | None = None
    remark: str | None = Field(default=None, max_length=255)
    requestId: str | None = Field(default=None, max_length=64)


@router.post("/wms/quotation/submit")
def submit_quote(body: QuoteRequest, request: Request, login_user: LoginUserDep):
    """收集供应商报价（支持 request_id 幂等，重复提交返回 409）。"""
    _require_admin(login_user)
    request_id = body.requestId or pick_request_id(request, body.model_dump())
    with engine.begin() as conn:
        if not exists_row(conn, "supplier", "supplier_id", body.supplierId):
            return fail(400, "供应商不存在")
        if not exists_row(conn, "goods", "goods_id", body.goodsId):
            return fail(400, "商品不存在")
        if not exists_row(conn, "inquiry_order", "inquiry_id", body.inquiryId):
            return fail(400, "询价单不存在")
        try:
            quote_id = int(conn.execute(
                text("""
                    INSERT INTO supplier_quote
                        (supplier_inquiry_id, inquiry_id, supplier_id, goods_id,
                         unit_price, qty, lead_days, valid_until, remark, request_id)
                    VALUES (:si, :iid, :sid, :gid, :price, :qty, :days, :valid, :remark, :rid)
                """),
                {"si": body.supplierInquiryId, "iid": body.inquiryId, "sid": body.supplierId,
                 "gid": body.goodsId, "price": float(body.unitPrice), "qty": body.qty,
                 "days": body.leadDays, "valid": body.validUntil, "remark": body.remark, "rid": request_id},
            ).lastrowid)
        except IntegrityError:
            return fail(409, "重复的 requestId，报价已收集")
        conn.execute(
            text("UPDATE supplier_inquiry SET status = 2 WHERE inquiry_id = :iid AND supplier_id = :sid"),
            {"iid": body.inquiryId, "sid": body.supplierId},
        )
    return ok({"quoteId": quote_id}, "报价已收集")


@router.get("/wms/quotation/list")
def list_quotes(inquiryId: int | None = None, _: LoginUserDep = None):
    """查询供应商报价列表。"""
    sql = """
        SELECT q.quote_id AS quoteId, q.inquiry_id AS inquiryId, q.supplier_inquiry_id AS supplierInquiryId,
               q.supplier_id AS supplierId, s.supplier_name AS supplierName, q.goods_id AS goodsId,
               g.goods_name AS goodsName, q.unit_price AS unitPrice, q.qty,
               q.lead_days AS leadDays, q.valid_until AS validUntil, q.create_time AS createTime
        FROM supplier_quote q
        JOIN supplier s ON q.supplier_id = s.supplier_id
        LEFT JOIN goods g ON q.goods_id = g.goods_id
        WHERE 1=1
    """
    params: dict[str, Any] = {}
    if inquiryId is not None:
        sql += " AND q.inquiry_id = :iid"
        params["iid"] = inquiryId
    sql += " ORDER BY q.quote_id DESC LIMIT 500"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


class ComparisonRequest(BaseModel):
    """比价策略：默认 lowest_price 保持既有行为；multi_feature 启用四特征加权排序实验。"""

    strategy: str = Field(default="lowest_price", pattern="^(lowest_price|multi_feature)$")
    profile: str | None = Field(default=None, pattern="^(balanced|cost_first|delivery_first|quality_first)$")
    weights: dict[str, float] | None = Field(
        default=None, description="自定义权重 {price, delivery, quality, fulfillment}，非负且和为 1；提供时覆盖 profile",
    )


@router.post("/wms/comparison/{inquiry_id}")
def run_comparison(
    inquiry_id: int,
    login_user: LoginUserDep,
    body: ComparisonRequest | None = Body(default=None),
):
    """按物料行执行比价，输出最低价、价差与推荐供应商；可选多特征排序。"""
    _require_admin(login_user)
    request = body or ComparisonRequest()
    try:
        with engine.begin() as conn:
            results = compare_quotes(
                conn, inquiry_id, strategy=request.strategy, profile=request.profile, weights=request.weights,
            )
    except ValueError as exc:
        return fail(400, str(exc))
    message = "比价完成（多特征排序）" if request.strategy == "multi_feature" else "比价完成"
    return ok(results, message)


@router.get("/wms/comparison/list")
def list_comparison(inquiryId: int | None = None, _: LoginUserDep = None):
    """查询比价结果。"""
    sql = """
        SELECT c.*, s.supplier_name AS recommendedSupplierName, g.goods_name AS goodsName,
               io.inquiry_no AS inquiryNo
        FROM comparison_result c
        JOIN inquiry_order io ON c.inquiry_id = io.inquiry_id
        LEFT JOIN supplier s ON c.recommended_supplier_id = s.supplier_id
        LEFT JOIN goods g ON c.goods_id = g.goods_id
        WHERE 1=1
    """
    params: dict[str, Any] = {}
    if inquiryId is not None:
        sql += " AND c.inquiry_id = :iid"
        params["iid"] = inquiryId
    sql += " ORDER BY c.result_id DESC LIMIT 500"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


class GenerateOrdersRequest(BaseModel):
    customerId: int
    warehouseId: int = 1
    salePrices: dict[str, float] = Field(description="按 goodsId 指定的销售单价，用于生成销售订单与应收单")
    creditDays: int = Field(default=15, ge=0, le=365)


@router.post("/wms/inquiry/{inquiry_id}/orders")
def generate_orders(inquiry_id: int, body: GenerateOrdersRequest, login_user: LoginUserDep):
    """由比价结果生成销售订单 + 采购订单 + 应收/应付挂账单（不直接改库存）。"""
    actor = _require_admin(login_user)
    try:
        prices = {int(k): v for k, v in body.salePrices.items()}
        with engine.begin() as conn:
            result = generate_orders_from_comparison(
                conn, inquiry_id, customer_id=body.customerId, warehouse_id=body.warehouseId,
                sale_prices=prices, operator=actor, credit_days=body.creditDays,
            )
    except ValueError as exc:
        return fail(400, str(exc))
    return ok(result, "销售订单、采购订单与应收应付已生成")


class FeedbackRequest(BaseModel):
    source: str = Field(default="inquiry", pattern="^(inquiry|document)$")
    engine: str = Field(default="unknown", max_length=32)
    rawText: str
    parsedItems: list[dict[str, Any]] = Field(default_factory=list)
    feedback: str = Field(pattern="^(accepted|corrected)$")
    correctedItems: list[dict[str, Any]] | None = None
    accuracyScore: float | None = Field(default=None, ge=0, le=1)


@router.post("/agent/inquiry/feedback")
def submit_feedback(body: FeedbackRequest, login_user: LoginUserDep):
    """提交识单人工反馈（accepted/corrected），用于统计识别准确率并迭代规则/知识库。"""
    actor = _require_admin(login_user)
    score = body.accuracyScore
    if score is None:
        score = 1.0 if body.feedback == "accepted" else 0.0
    import json
    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO recognition_feedback
                    (source, engine, raw_text, parsed_json, confidence, feedback,
                     corrected_json, accuracy_score, create_by)
                VALUES (:src, :eng, :raw, :parsed, :conf, :fb, :corr, :score, :actor)
            """),
            {"src": body.source, "eng": body.engine, "raw": body.rawText[:10000],
             "parsed": json.dumps(body.parsedItems, ensure_ascii=False),
             "conf": 0.85 if body.feedback == "accepted" else 0.5,
             "fb": body.feedback,
             "corr": json.dumps(body.correctedItems, ensure_ascii=False) if body.correctedItems else None,
             "score": float(score), "actor": actor},
        )
    return ok(msg="识单反馈已记录")


@router.get("/agent/inquiry/accuracy")
def accuracy_stats(source: str | None = None, _: LoginUserDep = None):
    """识别准确率统计（基于人工反馈，无反馈时明确返回 0 样本，不伪造准确率）。"""
    sql = """
        SELECT source, engine,
               COUNT(*) AS total,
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
    rate = round(accepted / total, 4) if total else 0.0
    return ok({"total": total, "accepted": accepted, "accuracyRate": rate, "byEngine": rows},
              "识别准确率统计（基于人工反馈）")
