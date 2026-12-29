"""
Agent 与工具的展示元信息注册表：为编排、接口和前端提供同一份职责描述。

==================== 为什么需要注册表 ====================
同一个 Agent 的名称会出现在三个地方：
1. agents.py 动态拼接主管 system_prompt，让模型知道可以调度哪些专家；
2. GET /agent/agents 返回团队清单，供前端展示专家徽章；
3. SSE 步骤事件把内部标识转换成中文名称，供执行时间线展示。

如果这些文案分别硬编码，新增或调整专家时容易出现“模型看到的职责”和“用户看到的职责”
不一致。本文件用 AGENTS/AGENT_MAP/TOOL_LABELS 作为单一事实来源（Single Source of Truth）。

==================== name、label、desc 的不同作用 ====================
- name：稳定的机器标识，也是主管调用专家时使用的工具名，不应随意修改；
- label：面向用户的中文名称，只用于展示；
- desc：既是展示文案，也是主管判断分派对象的重要上下文，应准确描述能力边界。

TOOL_LABELS 只影响时间线展示，不参与工具权限判断；真正的工具权限在 permissions.py。
当前实际工具数为 16 个：库存 4 + 单据 6 + 预警 2 + 统计 4。
"""

# Agent元信息: name(标识) / label(中文名) / desc(职责描述)
AGENTS: list[dict] = [
    {
        "name": "main_agent",  # 调度主管(唯一入口, 把子Agent包装为工具调用)
        "label": "调度主管",
        "desc": "理解用户意图, 分派专家任务, 整合最终答案",
    },
    {
        "name": "inventory_agent",  # 库存查询专家
        "label": "库存查询专家",
        "desc": "查实时库存、库存流水、仓库库位结构",
    },
    {
        "name": "order_agent",  # 单据管理专家
        "label": "单据管理专家",
        "desc": "查各类单据、代理入库/出库单草稿",
    },
    {
        "name": "analysis_agent",  # 预警分析专家
        "label": "预警分析专家",
        "desc": "低库存预警与补货建议",
    },
    {
        "name": "stats_agent",  # 统计分析专家(与 agents.SUB_AGENTS 的工具名一致)
        "label": "统计分析专家",
        "desc": "出入库存趋势、库存接口、单据状态统计",
    },
    {
        "name": "enterprise_supervisor",  # 阶段 4 企业跨域协同主管
        "label": "企业协同主管",
        "desc": "协调库存不足 → 补货/采购建议 → 评估对生产计划的影响",
    },
    {
        "name": "procurement_agent",  # 阶段 4 采购域专家
        "label": "采购协同专家",
        "desc": "查询采购补货建议、采购订单与供应商交付，仅建 status=0 草稿",
    },
    {
        "name": "production_agent",  # 阶段 4 生产域专家
        "label": "生产协同专家",
        "desc": "查询生产工单、产能建议与领料需求，仅建 status=0 草稿",
    },
]

# 按name快速取出元信息的派生映射(供SSE事件构建/Agent组装时查中文名)
AGENT_MAP: dict[str, dict] = {a["name"]: a for a in AGENTS}

# 数据工具名 -> 中文动作名映射(SSE tool 事件把工具名转换成中文展示)
TOOL_LABELS: dict[str, str] = {
    # 库存查询专家
    "search_goods": "搜索商品",
    "query_inventory": "查询实时库存",
    "query_inventory_log": "查询库存流水",
    "query_warehouse_structure": "查询仓库结构",
    # ---- 单据管理专家 ----
    "query_stock_in": "查询入库单",
    "query_stock_out": "查询出库单",
    "query_other_orders": "查询其他单据",
    "get_order_detail": "查询单据明细",
    "create_stock_in_draft": "创建入库单草稿",
    "create_stock_out_draft": "创建出库单草稿",
    # ---- 预警分析专家 ----
    "query_low_stock": "低库存预警",

    "generate_replenishment_advice": "补货建议",
    # ---- 统计分析专家 ----
    "stats_in_out_trend": "出入库趋势",
    "stats_warehouse_stock": "仓库库存分布",
    "stats_order_status": "单据状态统计",
    "stats_inventory_structure": "库存结构",
    # 阶段 4 采购/生产远程工具
    "query_procurement_suggestions": "采购补货建议",
    "query_purchase_orders": "查询采购订单",
    "query_production_orders": "查询生产工单",
    "query_capacity_advice": "产能影响评估",
    "create_purchase_order_draft": "创建采购订单草稿",
    "create_production_order_draft": "创建生产工单草稿",
}