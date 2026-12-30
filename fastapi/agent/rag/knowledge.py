"""WMS 业务知识库：作为 RAG 检索的权威语料，口径与源码/契约保持一致。

每条知识独立成块，带 source/title/content；知识库只用于回答业务规则与口径问题，
绝不替代实时数据库查询，也不能覆盖工具返回的真实库存/单据数据。
"""

from __future__ import annotations

KNOWLEDGE_DOCS: list[dict[str, str]] = [
    {
        "source": "document_state_machine",
        "title": "仓储单据状态机",
        "content": (
            "仓储单据状态：0=草稿、1=待审核、2=已审核、3=已完成、4=已作废、9=已取消。"
            "流转顺序为 草稿→提交(1)→审核(2)→执行(3)；取消可从 0/1/2 流转为 9。"
            "单据执行通过唯一库存服务变更库存，且必须满足 version 乐观锁；重复提交同一 request_id 返回首次结果。"
        ),
    },
    {
        "source": "inventory_rules",
        "title": "唯一库存与冻结规则",
        "content": (
            "仓库级库存真相为 warehouse_inventory(warehouse_id, goods_id, location_id, batch_no) 唯一键。"
            "扣减使用条件更新 UPDATE ... WHERE qty - frozen_qty + delta >= 0，冻结库存不可出库，并发下绝不超卖；"
            "增加使用 INSERT ... ON CONFLICT DO UPDATE 原子累加；写事务以 BEGIN IMMEDIATE 开始，"
            "库存与流水在同一事务内提交，任一条明细失败整体回滚。台账口径：期初 + 入库 - 出库 + 其他变动 = 期末。"
        ),
    },
    {
        "source": "ai_permission_matrix",
        "title": "AI 权限矩阵与草稿边界",
        "content": (
            "Agent 只能执行低风险查询与创建 status=0 草稿（create_stock_in_draft / create_stock_out_draft）；"
            "审核、执行、删除、直接库存变更等高风险动作不注册为工具。"
            "所有工具调用按服务端 JWT 解析出的真实用户身份审计，模型参数与请求体不能注入 user_id/role。"
        ),
    },
    {
        "source": "approval_flow",
        "title": "草稿人工确认弹窗闭环",
        "content": (
            "触发草稿意图时 SSE 推送 approval 帧，包含服务端一次性确认令牌、草稿摘要、风险提示与过期时间。"
            "前端弹窗展示后携带 confirmations + resume 确认或取消；确认令牌核销后置 1，取消置 2，"
            "过期、越权、重复确认一律拒绝并给出中文提示。LangGraph 通过 interrupt() 挂起，resume 后继续汇总。"
        ),
    },
    {
        "source": "procurement_boundary",
        "title": "采购域职责边界",
        "content": (
            "采购域（SpringBoot /procurement）负责供应商、采购申请、采购订单、到货预约、供应商评估与补货建议；"
            "采购域不维护库存副本。到货验收只生成 status=0 仓储入库草稿，库存增加由仓储审核执行时完成。"
        ),
    },
    {
        "source": "production_boundary",
        "title": "生产域职责边界",
        "content": (
            "生产域（SpringBoot /production）负责 BOM、生产计划、生产工单、领料、完工入库与产能建议；"
            "领料与完工只生成 status=0 仓储草稿，实际库存扣减/增加由唯一库存服务在仓储执行时完成。"
        ),
    },
    {
        "source": "backend_routing",
        "title": "按域切流与后端适配",
        "content": (
            "BACKEND_MODE 默认 local，全部业务走 FastAPI 本地 SQLite，演示行为零回归。"
            "设置 BACKEND_MODE=remote 且 BACKEND_REMOTE_DOMAINS=warehouse,procurement,production 时，"
            "命中域经防腐层与契约适配调用 SpringBoot；未命中域、/auth、/agent、/system/menu 及未登记契约映射的端点继续本地处理。"
            "上游不可达默认返回 A1005/503，BACKEND_FALLBACK_TO_LOCAL=true 时仅无请求体 GET 可降级，写请求永不降级以防双写。"
        ),
    },
    {
        "source": "idempotency",
        "title": "幂等与并发控制",
        "content": (
            "写接口支持 X-Request-ID 或 body.requestId 幂等键，数据库唯一约束 + 事务保证重试不重复建单，"
            "已处理请求返回首次结果；version 乐观锁冲突返回 409 且不覆盖。"
        ),
    },
    {
        "source": "document_recognition",
        "title": "识单两阶段流程",
        "content": (
            "POST /agent/document/recognize 接收 OCR 文本或图片，执行物料归一化、别名匹配与候选评分，"
            "只返回候选、置信度与确认令牌，不创建单据、不修改库存；"
            "POST /agent/document/confirm 由管理员人工核对后携带一次性令牌幂等生成 status=0 草稿。"
        ),
    },
    {
        "source": "observability",
        "title": "监控与执行审计",
        "content": (
            "管理员可通过 GET /agent/observability/summary 查看成功率、引擎分布与权限拒绝统计，"
            "通过 GET /agent/observability/traces/{trace_id} 复现单轮轨迹与步骤时间线。"
        ),
    },
]


def chunk_documents() -> list[dict[str, str]]:
    """生成稳定 chunk_id 的知识块列表（同内容重复同步幂等）。"""
    import hashlib

    chunks = []
    for doc in KNOWLEDGE_DOCS:
        digest = hashlib.sha256(doc["content"].encode("utf-8")).hexdigest()[:16]
        chunks.append({
            "chunkId": f"{doc['source']}-{digest}",
            "source": doc["source"],
            "title": doc["title"],
            "content": doc["content"],
        })
    return chunks
