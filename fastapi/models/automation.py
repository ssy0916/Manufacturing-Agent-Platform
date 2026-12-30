"""
企微端 AI 自动化业务域 ORM 模型（询价捕获 / CRM / 供应商比价 / 销售订单 / 采购订单 / 应收应付 / 对账台账 / 识别反馈）

与存量库存域（models/wms.py）的分工：
- 库存数量真相仍由 warehouse_inventory / inventory / inventory_log 与 core/stock.py 唯一维护；
- 本模块只承载「客户询价 → AI 识单 → 供应商自动询价与比价 → 销售/采购订单 → 应收应付与挂账对账」的
  业务流转数据，订单确认/出库/入库仍沿用既有人工审核与库存原子服务，不改变任何既有接口契约；
- 所有写接口支持 request_id 幂等，所有单据状态流转在事务内条件更新。
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger, CheckConstraint, Date, DateTime, Index, Integer,
    Numeric, SmallInteger, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from core.database import LOCAL_NOW, Base

# SQLite 下 BigInteger 主键必须退化为 INTEGER 才能自增
_PK_TYPE = BigInteger().with_variant(Integer, "sqlite")


class WecomMessage(Base):
    """企微外部客户消息捕获记录（原始报文留存，供识单与审计追溯）。"""

    __tablename__ = "wecom_message"
    __table_args__ = (
        Index("idx_wecom_msg_external", "external_user_id", "create_time"),
        Index("idx_wecom_msg_status", "status"),
    )

    msg_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    external_user_id: Mapped[str | None] = mapped_column(String(64), default=None)
    customer_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    msg_type: Mapped[str] = mapped_column(String(32))  # text/image/file/link/event
    content: Mapped[str | None] = mapped_column(Text, default=None)
    media_id: Mapped[str | None] = mapped_column(String(128), default=None)
    file_name: Mapped[str | None] = mapped_column(String(255), default=None)
    inquiry_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    status: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")  # 0已捕获 1已识别 2已忽略
    raw_json: Mapped[str | None] = mapped_column(Text, default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)


class CrmCustomer(Base):
    """CRM 客户档案（扩展既有 customer 表，沉淀行业/等级/授信/账期/负责人）。"""

    __tablename__ = "crm_customer"
    __table_args__ = (
        UniqueConstraint("customer_code", name="uk_crm_customer_code"),
    )

    customer_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True)  # 关联 customer.customer_id
    customer_code: Mapped[str] = mapped_column(String(50))
    industry: Mapped[str | None] = mapped_column(String(64), default=None)  # 行业（如 MRO 工业品/机电）
    level: Mapped[str] = mapped_column(String(8), default="C", server_default="C")  # 客户等级 A/B/C
    credit_limit: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    settlement_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # 账期天数
    owner: Mapped[str | None] = mapped_column(String(64), default=None)  # 客户负责人
    status: Mapped[int] = mapped_column(SmallInteger, default=1, server_default="1")  # 0停用 1正常
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)
    update_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW, onupdate=LOCAL_NOW)


class CrmContact(Base):
    """CRM 客户联系人（支持企微外部联系人 ID 绑定）。"""

    __tablename__ = "crm_contact"
    __table_args__ = (
        Index("idx_crm_contact_customer", "customer_id"),
    )

    contact_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(64))
    title: Mapped[str | None] = mapped_column(String(64), default=None)
    phone: Mapped[str | None] = mapped_column(String(32), default=None)
    email: Mapped[str | None] = mapped_column(String(100), default=None)
    wecom_external_user_id: Mapped[str | None] = mapped_column(String(64), default=None)
    is_primary: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)


class CrmFollowUp(Base):
    """CRM 跟进记录（企微/电话/拜访，串联客户沟通上下文）。"""

    __tablename__ = "crm_follow_up"
    __table_args__ = (
        Index("idx_crm_follow_customer", "customer_id", "create_time"),
    )

    follow_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    customer_id: Mapped[int] = mapped_column(BigInteger)
    channel: Mapped[str] = mapped_column(String(32), default="wecom", server_default="wecom")
    content: Mapped[str] = mapped_column(Text)
    next_time: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    create_by: Mapped[str | None] = mapped_column(String(64), default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)


class InquiryOrder(Base):
    """客户询价单（企微消息自动捕获或手工录入，驱动后续识单与比价）。"""

    __tablename__ = "inquiry_order"
    __table_args__ = (
        UniqueConstraint("inquiry_no", name="uk_inquiry_no"),
        UniqueConstraint("request_id", name="uk_inquiry_request_id"),
        Index("idx_inquiry_customer", "customer_id", "create_time"),
    )

    inquiry_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    inquiry_no: Mapped[str] = mapped_column(String(50))
    source: Mapped[str] = mapped_column(String(32), default="manual", server_default="manual")  # wecom/manual
    customer_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    external_user_id: Mapped[str | None] = mapped_column(String(64), default=None)
    wecom_msg_id: Mapped[str | None] = mapped_column(String(128), default=None)
    raw_text: Mapped[str | None] = mapped_column(Text, default=None)
    file_name: Mapped[str | None] = mapped_column(String(255), default=None)
    file_type: Mapped[str | None] = mapped_column(String(16), default=None)  # text/image/pdf
    status: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")
    # 0待识别 1已识别 2已询价 3已比价 4已转销售订单 5已取消
    request_id: Mapped[str | None] = mapped_column(String(64), default=None)
    create_by: Mapped[str | None] = mapped_column(String(64), default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)
    update_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW, onupdate=LOCAL_NOW)


class InquiryItem(Base):
    """询价明细（AI 结构化提取的物料/规格/数量/单位及匹配置信度）。"""

    __tablename__ = "inquiry_item"
    __table_args__ = (
        Index("idx_inquiry_item_order", "inquiry_id"),
    )

    item_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    inquiry_id: Mapped[int] = mapped_column(BigInteger)
    line_no: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    raw_text: Mapped[str] = mapped_column(String(500))
    goods_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    goods_name: Mapped[str | None] = mapped_column(String(150), default=None)
    spec: Mapped[str | None] = mapped_column(String(150), default=None)
    qty: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    unit: Mapped[str | None] = mapped_column(String(20), default=None)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), default=0, server_default="0")


class SupplierInquiry(Base):
    """自动发起给供应商的询价邀请（企微应用消息/模拟渠道可插拔）。"""

    __tablename__ = "supplier_inquiry"
    __table_args__ = (
        UniqueConstraint("si_no", name="uk_supplier_inquiry_no"),
        Index("idx_supplier_inquiry_order", "inquiry_id"),
    )

    si_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    si_no: Mapped[str] = mapped_column(String(50))
    inquiry_id: Mapped[int] = mapped_column(BigInteger)
    supplier_id: Mapped[int] = mapped_column(BigInteger)
    channel: Mapped[str] = mapped_column(String(32), default="mock", server_default="mock")  # wecom/mock
    status: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")  # 0待发送 1已发送 2已报价 3已关闭
    send_payload: Mapped[str | None] = mapped_column(Text, default=None)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)


class SupplierQuote(Base):
    """供应商报价（收集后用于按物料行自动比价）。"""

    __tablename__ = "supplier_quote"
    __table_args__ = (
        UniqueConstraint("request_id", name="uk_supplier_quote_request_id"),
        Index("idx_quote_inquiry_goods", "inquiry_id", "goods_id"),
    )

    quote_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    supplier_inquiry_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    inquiry_id: Mapped[int] = mapped_column(BigInteger)
    supplier_id: Mapped[int] = mapped_column(BigInteger)
    goods_id: Mapped[int] = mapped_column(BigInteger)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    qty: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    lead_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")  # 交货天数
    valid_until: Mapped[date | None] = mapped_column(Date, default=None)
    remark: Mapped[str | None] = mapped_column(String(255), default=None)
    request_id: Mapped[str | None] = mapped_column(String(64), default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)


class ComparisonResult(Base):
    """比价结果：按物料行汇总各供应商报价，输出最低价、价差与推荐供应商。"""

    __tablename__ = "comparison_result"
    __table_args__ = (
        Index("idx_comparison_inquiry", "inquiry_id"),
    )

    result_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    inquiry_id: Mapped[int] = mapped_column(BigInteger)
    goods_id: Mapped[int] = mapped_column(BigInteger)
    recommended_supplier_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    recommended_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), default=None)
    lowest_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), default=None)
    highest_price: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), default=None)
    price_spread: Mapped[Decimal | None] = mapped_column(Numeric(12, 2), default=None)
    quote_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    detail_json: Mapped[str | None] = mapped_column(Text, default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)


class SalesOrder(Base):
    """销售订单（由询价单/比价结果生成；确认后自动生成应收单，出库仍走既有出库流程）。"""

    __tablename__ = "sales_order"
    __table_args__ = (
        UniqueConstraint("sales_order_no", name="uk_sales_order_no"),
        UniqueConstraint("request_id", name="uk_sales_order_request_id"),
        Index("idx_sales_order_customer", "customer_id", "create_time"),
    )

    sales_order_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    sales_order_no: Mapped[str] = mapped_column(String(50))
    inquiry_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    customer_id: Mapped[int] = mapped_column(BigInteger)
    warehouse_id: Mapped[int] = mapped_column(BigInteger)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    status: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")  # 0草稿 1已确认 2已取消
    request_id: Mapped[str | None] = mapped_column(String(64), default=None)
    create_by: Mapped[str | None] = mapped_column(String(64), default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)
    update_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW, onupdate=LOCAL_NOW)


class SalesOrderItem(Base):
    """销售订单明细。"""

    __tablename__ = "sales_order_item"
    __table_args__ = (Index("idx_sales_order_item_so", "sales_order_id"),)

    item_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    sales_order_id: Mapped[int] = mapped_column(BigInteger)
    goods_id: Mapped[int] = mapped_column(BigInteger)
    qty: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))


class TradePurchaseOrder(Base):
    """采购订单（按比价推荐供应商生成，确认后自动生成应付单，入库仍走既有入库流程）。"""

    __tablename__ = "trade_purchase_order"
    __table_args__ = (
        UniqueConstraint("po_no", name="uk_trade_po_no"),
        UniqueConstraint("request_id", name="uk_trade_po_request_id"),
        Index("idx_trade_po_supplier", "supplier_id", "create_time"),
    )

    po_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    po_no: Mapped[str] = mapped_column(String(50))
    inquiry_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    sales_order_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    supplier_id: Mapped[int] = mapped_column(BigInteger)
    warehouse_id: Mapped[int] = mapped_column(BigInteger)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    status: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")  # 0草稿 1已下达 2已取消
    request_id: Mapped[str | None] = mapped_column(String(64), default=None)
    create_by: Mapped[str | None] = mapped_column(String(64), default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)
    update_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW, onupdate=LOCAL_NOW)


class TradePurchaseOrderItem(Base):
    """采购订单明细。"""

    __tablename__ = "trade_purchase_order_item"
    __table_args__ = (Index("idx_trade_po_item", "po_id"),)

    item_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    po_id: Mapped[int] = mapped_column(BigInteger)
    goods_id: Mapped[int] = mapped_column(BigInteger)
    qty: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))


class Receivable(Base):
    """应收单（销售订单确认时自动生成，支持挂账与核销）。"""

    __tablename__ = "receivable"
    __table_args__ = (
        UniqueConstraint("ar_no", name="uk_receivable_no"),
        UniqueConstraint("source_type", "source_id", name="uk_receivable_source"),
        CheckConstraint("settled_amount <= amount", name="chk_ar_settled_le_amount"),
        Index("idx_receivable_customer", "customer_id", "status"),
    )

    ar_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    ar_no: Mapped[str] = mapped_column(String(50))
    customer_id: Mapped[int] = mapped_column(BigInteger)
    source_type: Mapped[str] = mapped_column(String(32), default="sales_order", server_default="sales_order")
    source_id: Mapped[int] = mapped_column(BigInteger)
    source_no: Mapped[str] = mapped_column(String(50))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    settled_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    due_date: Mapped[date | None] = mapped_column(Date, default=None)
    status: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")  # 0未核销 1部分核销 2已核销
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)
    update_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW, onupdate=LOCAL_NOW)


class Payable(Base):
    """应付单（采购订单下达时自动生成，支持挂账与核销）。"""

    __tablename__ = "payable"
    __table_args__ = (
        UniqueConstraint("ap_no", name="uk_payable_no"),
        UniqueConstraint("source_type", "source_id", name="uk_payable_source"),
        CheckConstraint("settled_amount <= amount", name="chk_ap_settled_le_amount"),
        Index("idx_payable_supplier", "supplier_id", "status"),
    )

    ap_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    ap_no: Mapped[str] = mapped_column(String(50))
    supplier_id: Mapped[int] = mapped_column(BigInteger)
    source_type: Mapped[str] = mapped_column(String(32), default="trade_purchase_order", server_default="trade_purchase_order")
    source_id: Mapped[int] = mapped_column(BigInteger)
    source_no: Mapped[str] = mapped_column(String(50))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    settled_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    due_date: Mapped[date | None] = mapped_column(Date, default=None)
    status: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")  # 0未核销 1部分核销 2已核销
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)
    update_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW, onupdate=LOCAL_NOW)


class SettlementRecord(Base):
    """收付款/挂账核销流水（收款核销应收、付款核销应付）。"""

    __tablename__ = "settlement_record"
    __table_args__ = (
        UniqueConstraint("settle_no", name="uk_settlement_no"),
        Index("idx_settlement_bill", "side", "bill_id"),
    )

    settle_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    settle_no: Mapped[str] = mapped_column(String(50))
    side: Mapped[str] = mapped_column(String(16))  # receivable / payable
    bill_id: Mapped[int] = mapped_column(BigInteger)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    method: Mapped[str] = mapped_column(String(32), default="transfer", server_default="transfer")  # transfer/wecom/cash
    reference_no: Mapped[str | None] = mapped_column(String(100), default=None)
    create_by: Mapped[str | None] = mapped_column(String(64), default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)


class AccountStatement(Base):
    """挂账对账单（按客户/供应商 + 期间汇总应收应付发生额、已核销额与余额）。"""

    __tablename__ = "account_statement"
    __table_args__ = (
        UniqueConstraint("statement_no", name="uk_account_statement_no"),
        Index("idx_statement_partner", "side", "partner_id", "period_start", "period_end"),
    )

    statement_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    statement_no: Mapped[str] = mapped_column(String(50))
    side: Mapped[str] = mapped_column(String(16))  # receivable / payable
    partner_type: Mapped[str] = mapped_column(String(16))  # customer / supplier
    partner_id: Mapped[int] = mapped_column(BigInteger)
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    settled_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0, server_default="0")
    status: Mapped[int] = mapped_column(SmallInteger, default=0, server_default="0")  # 0待确认 1已确认
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)


class RecognitionFeedback(Base):
    """识单反馈与准确率统计（人工修正后落库，支撑识别规则/知识库迭代优化）。"""

    __tablename__ = "recognition_feedback"
    __table_args__ = (
        Index("idx_feedback_source_time", "source", "create_time"),
    )

    feedback_id: Mapped[int] = mapped_column(_PK_TYPE, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(32))  # inquiry / document
    engine: Mapped[str] = mapped_column(String(32))
    raw_text: Mapped[str] = mapped_column(Text)
    parsed_json: Mapped[str | None] = mapped_column(Text, default=None)
    confidence: Mapped[Decimal] = mapped_column(Numeric(5, 4), default=0, server_default="0")
    feedback: Mapped[str] = mapped_column(String(16))  # accepted / corrected
    corrected_json: Mapped[str | None] = mapped_column(Text, default=None)
    accuracy_score: Mapped[Decimal] = mapped_column(Numeric(5, 4), default=1, server_default="1")
    create_by: Mapped[str | None] = mapped_column(String(64), default=None)
    create_time: Mapped[datetime | None] = mapped_column(DateTime, server_default=LOCAL_NOW)
