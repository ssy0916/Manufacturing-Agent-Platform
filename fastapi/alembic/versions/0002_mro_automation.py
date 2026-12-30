"""0002_mro_automation：企微端 AI 自动化业务域（CRM/询价比价/销售采购/应收应付/对账）

Revision ID: 0002
Revises: 0001

说明：
- 仅新增本修订声明的业务表，checkfirst=True 保证已有库重复执行不破坏存量数据；
- 库存域既有表结构与唯一库存服务保持不动。
"""

from alembic import op

from core.database import Base
from models import automation as _automation  # noqa: F401

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# 只处理本修订新增的表，避免误操作 0001 基线中的库存/认证表
_TABLES = [table for table in Base.metadata.sorted_tables if table.name in {
    "wecom_message", "crm_customer", "crm_contact", "crm_follow_up",
    "inquiry_order", "inquiry_item", "supplier_inquiry", "supplier_quote",
    "comparison_result", "sales_order", "sales_order_item",
    "trade_purchase_order", "trade_purchase_order_item",
    "receivable", "payable", "settlement_record", "account_statement",
    "recognition_feedback",
}]


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind(), tables=_TABLES, checkfirst=True)


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_table(table.name, if_exists=True)
