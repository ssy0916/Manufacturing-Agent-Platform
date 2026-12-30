"""
业务后台路由：CRM 客户档案/联系人/跟进、销售订单、采购订单、应收应付、挂账核销与对账台账。

设计边界：
- 复用既有 customer / supplier / goods / warehouse 基础资料，不破坏原有 16 个路由契约；
- 销售订单确认/采购订单下达时自动生成应收/应付挂账单，实际出入库仍走既有人工审核与库存原子服务；
- 所有 /wms/* 由 rbac_middleware 统一鉴权（写操作仅管理员），写操作事务内条件更新防重复核销。
"""

from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Body, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from core.automation import build_statement, exists_row, next_biz_no, settle_bill
from core.database import engine
from core.deps import LoginUserDep
from core.exceptions import ForbiddenError
from core.response import fail, ok, table

router = APIRouter(tags=["CRM 与销售/采购/财务后台"])


def _require_admin(login_user) -> str:
    if login_user.role != "admin":
        raise ForbiddenError("业务后台写操作仅管理员可用")
    return str(login_user.userId)


# ==================== CRM 客户档案 ====================
class CrmProfileRequest(BaseModel):
    customerId: int
    customerCode: str = Field(min_length=1, max_length=50)
    industry: str | None = Field(default=None, max_length=64)
    level: str = Field(default="C", pattern="^[ABC]$")
    creditLimit: float = Field(default=0, ge=0)
    settlementDays: int = Field(default=0, ge=0, le=365)
    owner: str | None = Field(default=None, max_length=64)
    status: int = Field(default=1, ge=0, le=1)


@router.get("/wms/crm/customers")
def list_crm_customers(keyword: str | None = None, _: LoginUserDep = None):
    """CRM 客户档案列表（含应收余额与未核销金额）。"""
    sql = """
        SELECT c.customer_id AS customerId, c.customer_name AS customerName,
               c.contact, c.phone, c.address,
               p.customer_code AS customerCode, p.industry, p.level,
               p.credit_limit AS creditLimit, p.settlement_days AS settlementDays,
               p.owner, p.status, c.remark,
               COALESCE((SELECT SUM(r.amount - r.settled_amount) FROM receivable r
                         WHERE r.customer_id = c.customer_id AND r.status != 2), 0) AS receivableBalance
        FROM customer c LEFT JOIN crm_customer p ON c.customer_id = p.customer_id
        WHERE 1=1
    """
    params: dict[str, Any] = {}
    if keyword:
        sql += " AND (c.customer_name LIKE :kw OR c.contact LIKE :kw)"
        params["kw"] = f"%{keyword}%"
    sql += " ORDER BY c.customer_id LIMIT 500"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


@router.post("/wms/crm/customers")
def upsert_crm_customer(body: CrmProfileRequest, login_user: LoginUserDep):
    """新建或更新 CRM 客户档案（行业/等级/授信/账期/负责人）。"""
    _require_admin(login_user)
    with engine.begin() as conn:
        if not exists_row(conn, "customer", "customer_id", body.customerId):
            return fail(400, "客户不存在")
        try:
            conn.execute(
                text("""
                    INSERT INTO crm_customer
                        (customer_id, customer_code, industry, level, credit_limit, settlement_days, owner, status)
                    VALUES (:cid, :code, :ind, :lvl, :limit, :days, :owner, :st)
                    ON CONFLICT(customer_id) DO UPDATE SET
                        customer_code = excluded.customer_code, industry = excluded.industry,
                        level = excluded.level, credit_limit = excluded.credit_limit,
                        settlement_days = excluded.settlement_days, owner = excluded.owner,
                        status = excluded.status
                """),
                {"cid": body.customerId, "code": body.customerCode, "ind": body.industry,
                 "lvl": body.level, "limit": float(body.creditLimit),
                 "days": body.settlementDays, "owner": body.owner, "st": body.status},
            )
        except IntegrityError:
            return fail(409, "客户编码已存在")
    return ok(msg="CRM 客户档案已保存")


class CrmContactRequest(BaseModel):
    customerId: int
    name: str = Field(min_length=1, max_length=64)
    title: str | None = Field(default=None, max_length=64)
    phone: str | None = Field(default=None, max_length=32)
    email: str | None = Field(default=None, max_length=100)
    wecomExternalUserId: str | None = Field(default=None, max_length=64)
    isPrimary: int = Field(default=0, ge=0, le=1)


@router.get("/wms/crm/contacts")
def list_crm_contacts(customerId: int | None = None, _: LoginUserDep = None):
    """查询 CRM 联系人（含企微外部联系人 ID）。"""
    sql = """
        SELECT contact_id AS contactId, customer_id AS customerId, name, title, phone, email,
               wecom_external_user_id AS wecomExternalUserId, is_primary AS isPrimary
        FROM crm_contact WHERE 1=1
    """
    params: dict[str, Any] = {}
    if customerId is not None:
        sql += " AND customer_id = :cid"
        params["cid"] = customerId
    sql += " ORDER BY contact_id DESC LIMIT 300"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


@router.post("/wms/crm/contacts")
def add_crm_contact(body: CrmContactRequest, login_user: LoginUserDep):
    """新增 CRM 联系人，用于企微外部联系人反查客户。"""
    _require_admin(login_user)
    with engine.begin() as conn:
        if not exists_row(conn, "customer", "customer_id", body.customerId):
            return fail(400, "客户不存在")
        cid = int(conn.execute(
            text("""
                INSERT INTO crm_contact
                    (customer_id, name, title, phone, email, wecom_external_user_id, is_primary)
                VALUES (:cid, :name, :title, :phone, :email, :ext, :primary)
            """),
            {"cid": body.customerId, "name": body.name, "title": body.title,
             "phone": body.phone, "email": body.email, "ext": body.wecomExternalUserId,
             "primary": body.isPrimary},
        ).lastrowid)
    return ok({"contactId": cid}, "联系人已保存")


class CrmFollowUpRequest(BaseModel):
    customerId: int
    channel: str = Field(default="wecom", pattern="^(wecom|phone|visit|other)$")
    content: str = Field(min_length=1, max_length=2000)
    nextTime: date | None = None


@router.get("/wms/crm/follow-ups")
def list_follow_ups(customerId: int | None = None, _: LoginUserDep = None):
    """查询客户跟进记录。"""
    sql = """
        SELECT follow_id AS followId, customer_id AS customerId, channel, content,
               next_time AS nextTime, create_by AS createBy, create_time AS createTime
        FROM crm_follow_up WHERE 1=1
    """
    params: dict[str, Any] = {}
    if customerId is not None:
        sql += " AND customer_id = :cid"
        params["cid"] = customerId
    sql += " ORDER BY follow_id DESC LIMIT 300"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


@router.post("/wms/crm/follow-ups")
def add_follow_up(body: CrmFollowUpRequest, login_user: LoginUserDep):
    """新增客户跟进记录。"""
    actor = _require_admin(login_user)
    with engine.begin() as conn:
        if not exists_row(conn, "customer", "customer_id", body.customerId):
            return fail(400, "客户不存在")
        fid = int(conn.execute(
            text("""
                INSERT INTO crm_follow_up (customer_id, channel, content, next_time, create_by)
                VALUES (:cid, :ch, :content, :next, :actor)
            """),
            {"cid": body.customerId, "ch": body.channel, "content": body.content,
             "next": body.nextTime, "actor": actor},
        ).lastrowid)
    return ok({"followId": fid}, "跟进记录已保存")


# ==================== 销售订单 ====================
class OrderItem(BaseModel):
    goodsId: int
    qty: int = Field(gt=0)
    unitPrice: float = Field(gt=0)


class SalesOrderRequest(BaseModel):
    customerId: int
    warehouseId: int = 1
    inquiryId: int | None = None
    itemList: list[OrderItem] = Field(min_length=1, max_length=50)
    creditDays: int = Field(default=15, ge=0, le=365)
    remark: str | None = Field(default=None, max_length=500)


@router.get("/wms/salesOrder/list")
def list_sales_orders(status: int | None = None, _: LoginUserDep = None):
    """销售订单列表。"""
    sql = """
        SELECT so.sales_order_id AS salesOrderId, so.sales_order_no AS salesOrderNo,
               so.inquiry_id AS inquiryId, so.customer_id AS customerId,
               c.customer_name AS customerName, so.warehouse_id AS warehouseId,
               w.warehouse_name AS warehouseName, so.total_amount AS totalAmount,
               so.status, so.create_by AS createBy, so.create_time AS createTime
        FROM sales_order so
        LEFT JOIN customer c ON so.customer_id = c.customer_id
        LEFT JOIN warehouse w ON so.warehouse_id = w.warehouse_id
        WHERE 1=1
    """
    params: dict[str, Any] = {}
    if status is not None:
        sql += " AND so.status = :st"
        params["st"] = status
    sql += " ORDER BY so.sales_order_id DESC LIMIT 500"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


@router.get("/wms/salesOrder/{sales_order_id}")
def get_sales_order(sales_order_id: int, _: LoginUserDep = None):
    """销售订单详情（含明细与关联应收单）。"""
    with engine.connect() as conn:
        head = conn.execute(text("""
            SELECT so.*, c.customer_name AS customerName
            FROM sales_order so LEFT JOIN customer c ON so.customer_id = c.customer_id
            WHERE so.sales_order_id = :id
        """), {"id": sales_order_id}).first()
        if not head:
            return fail(404, "销售订单不存在")
        items = conn.execute(text("""
            SELECT i.item_id AS itemId, i.goods_id AS goodsId, g.goods_name AS goodsName,
                   g.spec, i.qty, i.unit_price AS unitPrice, i.amount
            FROM sales_order_item i LEFT JOIN goods g ON i.goods_id = g.goods_id
            WHERE i.sales_order_id = :id ORDER BY i.item_id
        """), {"id": sales_order_id}).fetchall()
        ar = conn.execute(text("""
            SELECT ar_id AS arId, ar_no AS arNo, amount, settled_amount AS settledAmount, status
            FROM receivable WHERE source_type = 'sales_order' AND source_id = :id
        """), {"id": sales_order_id}).fetchall()
    return ok({"order": dict(head._mapping), "items": [dict(r._mapping) for r in items],
               "receivables": [dict(r._mapping) for r in ar]})


@router.post("/wms/salesOrder/create")
def create_sales_order(body: SalesOrderRequest, login_user: LoginUserDep):
    """创建销售订单并确认挂账应收（库存出库仍走既有出库单审核流程）。"""
    actor = _require_admin(login_user)
    with engine.begin() as conn:
        if not exists_row(conn, "customer", "customer_id", body.customerId):
            return fail(400, "客户不存在")
        if not exists_row(conn, "warehouse", "warehouse_id", body.warehouseId):
            return fail(400, "仓库不存在")
        for item in body.itemList:
            if not exists_row(conn, "goods", "goods_id", item.goodsId):
                return fail(400, f"商品 {item.goodsId} 不存在")
        total = sum((Decimal(str(i.unitPrice)) * i.qty for i in body.itemList), Decimal("0"))
        no = next_biz_no(conn, "XS")
        so_id = int(conn.execute(
            text("""
                INSERT INTO sales_order
                    (sales_order_no, inquiry_id, customer_id, warehouse_id, total_amount,
                     status, create_by, remark)
                VALUES (:no, :iid, :cid, :wid, :total, 1, :actor, :remark)
            """),
            {"no": no, "iid": body.inquiryId, "cid": body.customerId, "wid": body.warehouseId,
             "total": float(total), "actor": actor, "remark": body.remark},
        ).lastrowid)
        for item in body.itemList:
            conn.execute(
                text("""INSERT INTO sales_order_item (sales_order_id, goods_id, qty, unit_price, amount)
                        VALUES (:so, :gid, :qty, :price, :amount)"""),
                {"so": so_id, "gid": item.goodsId, "qty": item.qty,
                 "price": float(item.unitPrice),
                 "amount": float(Decimal(str(item.unitPrice)) * item.qty)},
            )
        ar_no = next_biz_no(conn, "YS")
        from datetime import timedelta
        due = (date.today() + timedelta(days=body.creditDays)).isoformat()
        conn.execute(
            text("""
                INSERT INTO receivable (ar_no, customer_id, source_type, source_id, source_no,
                                        amount, settled_amount, due_date, status)
                VALUES (:no, :cid, 'sales_order', :sid, :sno, :amount, 0, :due, 0)
            """),
            {"no": ar_no, "cid": body.customerId, "sid": so_id, "sno": no,
             "amount": float(total), "due": due},
        )
    return ok({"salesOrderId": so_id, "salesOrderNo": no, "receivableNo": ar_no,
               "totalAmount": float(total)}, "销售订单已确认并生成应收单")


@router.put("/wms/salesOrder/cancel/{sales_order_id}")
def cancel_sales_order(sales_order_id: int, login_user: LoginUserDep):
    """取消未核销的销售订单（已核销不允许取消）。"""
    _require_admin(login_user)
    with engine.begin() as conn:
        row = conn.execute(
            text("SELECT settled_amount FROM receivable WHERE source_type = 'sales_order' AND source_id = :id"),
            {"id": sales_order_id},
        ).first()
        if row and Decimal(str(row[0])) > 0:
            return fail(409, "销售订单已有收款核销，不可取消")
        conn.execute(text("UPDATE sales_order SET status = 2 WHERE sales_order_id = :id AND status = 1"),
                     {"id": sales_order_id})
    return ok(msg="销售订单已取消")


# ==================== 采购订单 ====================
class PurchaseOrderRequest(BaseModel):
    supplierId: int
    warehouseId: int = 1
    inquiryId: int | None = None
    salesOrderId: int | None = None
    itemList: list[OrderItem] = Field(min_length=1, max_length=50)
    creditDays: int = Field(default=30, ge=0, le=365)


@router.get("/wms/purchaseOrder/list")
def list_purchase_orders(status: int | None = None, _: LoginUserDep = None):
    """采购订单列表。"""
    sql = """
        SELECT po.po_id AS poId, po.po_no AS poNo, po.inquiry_id AS inquiryId,
               po.sales_order_id AS salesOrderId, po.supplier_id AS supplierId,
               s.supplier_name AS supplierName, po.warehouse_id AS warehouseId,
               po.total_amount AS totalAmount, po.status, po.create_by AS createBy,
               po.create_time AS createTime
        FROM trade_purchase_order po JOIN supplier s ON po.supplier_id = s.supplier_id
        WHERE 1=1
    """
    params: dict[str, Any] = {}
    if status is not None:
        sql += " AND po.status = :st"
        params["st"] = status
    sql += " ORDER BY po.po_id DESC LIMIT 500"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


@router.get("/wms/purchaseOrder/{po_id}")
def get_purchase_order(po_id: int, _: LoginUserDep = None):
    """采购订单详情（含明细与关联应付单）。"""
    with engine.connect() as conn:
        head = conn.execute(text("""
            SELECT po.*, s.supplier_name AS supplierName
            FROM trade_purchase_order po JOIN supplier s ON po.supplier_id = s.supplier_id
            WHERE po.po_id = :id
        """), {"id": po_id}).first()
        if not head:
            return fail(404, "采购订单不存在")
        items = conn.execute(text("""
            SELECT i.item_id AS itemId, i.goods_id AS goodsId, g.goods_name AS goodsName,
                   i.qty, i.unit_price AS unitPrice, i.amount
            FROM trade_purchase_order_item i LEFT JOIN goods g ON i.goods_id = g.goods_id
            WHERE i.po_id = :id ORDER BY i.item_id
        """), {"id": po_id}).fetchall()
        ap = conn.execute(text("""
            SELECT ap_id AS apId, ap_no AS apNo, amount, settled_amount AS settledAmount, status
            FROM payable WHERE source_type = 'trade_purchase_order' AND source_id = :id
        """), {"id": po_id}).fetchall()
    return ok({"order": dict(head._mapping), "items": [dict(r._mapping) for r in items],
               "payables": [dict(r._mapping) for r in ap]})


@router.post("/wms/purchaseOrder/create")
def create_purchase_order(body: PurchaseOrderRequest, login_user: LoginUserDep):
    """创建采购订单并生成应付挂账（入库仍走既有入库单审核流程）。"""
    actor = _require_admin(login_user)
    with engine.begin() as conn:
        if not exists_row(conn, "supplier", "supplier_id", body.supplierId):
            return fail(400, "供应商不存在")
        if not exists_row(conn, "warehouse", "warehouse_id", body.warehouseId):
            return fail(400, "仓库不存在")
        for item in body.itemList:
            if not exists_row(conn, "goods", "goods_id", item.goodsId):
                return fail(400, f"商品 {item.goodsId} 不存在")
        total = sum((Decimal(str(i.unitPrice)) * i.qty for i in body.itemList), Decimal("0"))
        no = next_biz_no(conn, "CG")
        po_id = int(conn.execute(
            text("""
                INSERT INTO trade_purchase_order
                    (po_no, inquiry_id, sales_order_id, supplier_id, warehouse_id,
                     total_amount, status, create_by)
                VALUES (:no, :iid, :so, :sid, :wid, :total, 1, :actor)
            """),
            {"no": no, "iid": body.inquiryId, "so": body.salesOrderId,
             "sid": body.supplierId, "wid": body.warehouseId, "total": float(total), "actor": actor},
        ).lastrowid)
        for item in body.itemList:
            conn.execute(
                text("""INSERT INTO trade_purchase_order_item (po_id, goods_id, qty, unit_price, amount)
                        VALUES (:po, :gid, :qty, :price, :amount)"""),
                {"po": po_id, "gid": item.goodsId, "qty": item.qty,
                 "price": float(item.unitPrice),
                 "amount": float(Decimal(str(item.unitPrice)) * item.qty)},
            )
        ap_no = next_biz_no(conn, "YF")
        from datetime import timedelta
        due = (date.today() + timedelta(days=body.creditDays)).isoformat()
        conn.execute(
            text("""
                INSERT INTO payable (ap_no, supplier_id, source_type, source_id, source_no,
                                     amount, settled_amount, due_date, status)
                VALUES (:no, :sid, 'trade_purchase_order', :pid, :pno, :amount, 0, :due, 0)
            """),
            {"no": ap_no, "sid": body.supplierId, "pid": po_id, "pno": no,
             "amount": float(total), "due": due},
        )
    return ok({"poId": po_id, "poNo": no, "payableNo": ap_no, "totalAmount": float(total)},
              "采购订单已下达并生成应付单")


# ==================== 应收应付 / 核销 / 对账台账 ====================
@router.get("/wms/finance/bills")
def list_bills(side: str = Query(default="receivable", pattern="^(receivable|payable)$"),
               status: int | None = None, _: LoginUserDep = None):
    """应收/应付单据列表（含未核销余额）。"""
    if side == "receivable":
        sql = """
            SELECT r.ar_id AS billId, r.ar_no AS billNo, r.customer_id AS partnerId,
                   c.customer_name AS partnerName, r.source_type AS sourceType,
                   r.source_id AS sourceId, r.source_no AS sourceNo, r.amount,
                   r.settled_amount AS settledAmount, (r.amount - r.settled_amount) AS balance,
                   r.due_date AS dueDate, r.status, r.create_time AS createTime
            FROM receivable r JOIN customer c ON r.customer_id = c.customer_id WHERE 1=1
        """
    else:
        sql = """
            SELECT p.ap_id AS billId, p.ap_no AS billNo, p.supplier_id AS partnerId,
                   s.supplier_name AS partnerName, p.source_type AS sourceType,
                   p.source_id AS sourceId, p.source_no AS sourceNo, p.amount,
                   p.settled_amount AS settledAmount, (p.amount - p.settled_amount) AS balance,
                   p.due_date AS dueDate, p.status, p.create_time AS createTime
            FROM payable p JOIN supplier s ON p.supplier_id = s.supplier_id WHERE 1=1
        """
    params: dict[str, Any] = {}
    if status is not None:
        sql += " AND status = :st"
        params["st"] = status
    sql += " ORDER BY billId DESC LIMIT 500"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


class SettleRequest(BaseModel):
    side: str = Field(pattern="^(receivable|payable)$")
    billId: int
    amount: float = Field(gt=0)
    method: str = Field(default="transfer", pattern="^(transfer|wecom|cash|offset)$")
    referenceNo: str | None = Field(default=None, max_length=100)


@router.post("/wms/finance/settle")
def settle(body: SettleRequest, login_user: LoginUserDep):
    """收款/付款核销（部分或全额，超额核销被拒绝）。"""
    actor = _require_admin(login_user)
    try:
        with engine.begin() as conn:
            result = settle_bill(conn, body.side, body.billId, Decimal(str(body.amount)),
                                 body.method, body.referenceNo, actor)
    except ValueError as exc:
        return fail(400, str(exc))
    return ok(result, "核销成功")


class StatementRequest(BaseModel):
    side: str = Field(pattern="^(receivable|payable)$")
    partnerId: int
    periodStart: date
    periodEnd: date


@router.post("/wms/finance/statement")
def create_statement(body: StatementRequest, login_user: LoginUserDep):
    """按客户/供应商与期间生成挂账对账单。"""
    _require_admin(login_user)
    if body.periodStart > body.periodEnd:
        return fail(400, "期间开始日期不能晚于结束日期")
    with engine.begin() as conn:
        try:
            result = build_statement(conn, body.side, body.partnerId, body.periodStart, body.periodEnd)
        except ValueError as exc:
            return fail(400, str(exc))
    return ok(result, "对账单已生成")


@router.get("/wms/finance/statement")
def list_statements(side: str | None = None, _: LoginUserDep = None):
    """查询挂账对账单列表。"""
    sql = """
        SELECT s.statement_id AS statementId, s.statement_no AS statementNo, s.side,
               s.partner_type AS partnerType, s.partner_id AS partnerId,
               COALESCE(c.customer_name, sup.supplier_name) AS partnerName,
               s.period_start AS periodStart, s.period_end AS periodEnd,
               s.total_amount AS totalAmount, s.settled_amount AS settledAmount,
               s.balance, s.status, s.create_time AS createTime
        FROM account_statement s
        LEFT JOIN customer c ON s.side = 'receivable' AND c.customer_id = s.partner_id
        LEFT JOIN supplier sup ON s.side = 'payable' AND sup.supplier_id = s.partner_id
        WHERE 1=1
    """
    params: dict[str, Any] = {}
    if side:
        sql += " AND s.side = :side"
        params["side"] = side
    sql += " ORDER BY s.statement_id DESC LIMIT 300"
    with engine.connect() as conn:
        rows = conn.execute(text(sql), params).fetchall()
    return table([dict(r._mapping) for r in rows])


@router.get("/wms/finance/ledger")
def finance_ledger(side: str = Query(default="receivable", pattern="^(receivable|payable)$"),
                   partnerId: int | None = None, _: LoginUserDep = None):
    """应收/应付台账：单据发生额与收付款核销流水的合并时间线。"""
    if side == "receivable":
        bill_sql = """
            SELECT r.ar_no AS billNo, r.customer_id AS partnerId, c.customer_name AS partnerName,
                   r.amount, r.settled_amount AS settledAmount, r.due_date AS dueDate,
                   r.status, r.create_time AS createTime
            FROM receivable r JOIN customer c ON r.customer_id = c.customer_id WHERE 1=1
        """
        partner_col = "r.customer_id"
    else:
        bill_sql = """
            SELECT p.ap_no AS billNo, p.supplier_id AS partnerId, s.supplier_name AS partnerName,
                   p.amount, p.settled_amount AS settledAmount, p.due_date AS dueDate,
                   p.status, p.create_time AS createTime
            FROM payable p JOIN supplier s ON p.supplier_id = s.supplier_id WHERE 1=1
        """
        partner_col = "p.supplier_id"
    params: dict[str, Any] = {"side": side}
    if partnerId is not None:
        bill_sql += f" AND {partner_col} = :pid"
        params["pid"] = partnerId
    with engine.connect() as conn:
        bills = [dict(r._mapping) for r in conn.execute(text(bill_sql), params).fetchall()]
        settle_sql = """
            SELECT sr.settle_no AS settleNo, sr.bill_id AS billId, sr.amount, sr.method,
                   sr.reference_no AS referenceNo, sr.create_by AS createBy,
                   sr.create_time AS createTime
            FROM settlement_record sr WHERE sr.side = :side ORDER BY sr.settle_id DESC LIMIT 500
        """
        settlements = [dict(r._mapping) for r in conn.execute(text(settle_sql), {"side": side}).fetchall()]
    return ok({"bills": bills, "settlements": settlements}, "台账查询成功")
