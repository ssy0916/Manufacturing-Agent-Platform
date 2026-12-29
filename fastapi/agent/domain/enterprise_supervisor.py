"""
Enterprise Supervisor：阶段 4 跨领域协同编排。

典型链路（与整合方案一致）：
    「库存不足 → 补货/采购建议 → 评估对生产计划的影响」

边界纪律：
- 仓储负责实际库存真相，采购负责订单与供应商交付，生产负责工单与领料需求；
- Enterprise Supervisor 只做只读分析与 status=0 草稿建议，不直接改库存；
- 远程业务后端未切流时，低库存与补货建议回退到本地 SQLite 数据，生产域因数据
  落在 PostgreSQL 而明确标注不可用，不编造生产计划数据。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from agent.context import AgentActor, require_actor
from core.backend_adapter import BackendUnavailableError, call_domain

STEP_LABEL = "企业协同主管"


def _emit(events: asyncio.Queue | None, step: dict) -> None:
    if events is not None:
        events.put_nowait({"type": "step", "step": step})


def _step(key: str, text: str, status: str, *, result: str = "", duration: float = 0.0) -> dict:
    return {
        "type": "dispatch", "agent": "enterprise_supervisor", "label": STEP_LABEL,
        "text": text, "status": status, "from": "enterprise_supervisor",
        "key": key, "result": result, "duration": duration,
    }


class EnterpriseSupervisor:
    """跨域只读协同分析器，输出统一 SSE 步骤事件与中文结论。"""

    async def analyze_shortage_impact(
        self,
        question: str,
        events: asyncio.Queue | None = None,
        actor: AgentActor | None = None,
    ) -> dict[str, Any]:
        if actor is None:
            require_actor()  # 身份来自服务端 ContextVar，禁止请求体注入
        sources: list[str] = []
        low_stock: list[dict] = []
        purchase_advice: list[dict] = []
        production_impact: list[dict] = []

        # ---------- 步骤 1：库存不足识别 ----------
        k1 = "enterprise:low_stock"
        t1 = time.perf_counter()
        _emit(events, _step(k1, "识别低库存与缺口", "running"))
        try:
            resp = await call_domain("warehouse", "GET", "/inventory")
            rows = resp.data if isinstance(resp.data, list) else []
            low_stock = [r for r in rows if r.get("lowStock") in (1, True)]
            sources.append("springboot:warehouse")
        except BackendUnavailableError:
            low_stock = self._local_low_stock()
            sources.append("sqlite:warehouse")
        _emit(events, _step(k1, "识别低库存与缺口", "done",
                            result=f"发现 {len(low_stock)} 项低库存",
                            duration=round(time.perf_counter() - t1, 2)))

        # ---------- 步骤 2：采购补货建议 ----------
        k2 = "enterprise:procurement"
        t2 = time.perf_counter()
        _emit(events, _step(k2, "生成采购补货建议", "running"))
        try:
            resp = await call_domain("procurement", "GET", "/suggestions")
            purchase_advice = resp.data if isinstance(resp.data, list) else []
            sources.append("springboot:procurement")
        except BackendUnavailableError:
            purchase_advice = [
                {
                    "goodsId": r.get("goodsId"),
                    "goodsName": r.get("goodsName"),
                    "availableQty": r.get("availableQty"),
                    "suggestedQty": max(0, 2 * int(r.get("safetyStock") or 0) - int(r.get("availableQty") or 0)),
                }
                for r in low_stock
            ]
            sources.append("sqlite:procurement")
        _emit(events, _step(k2, "生成采购补货建议", "done",
                            result=f"生成 {len(purchase_advice)} 条采购建议",
                            duration=round(time.perf_counter() - t2, 2)))

        # ---------- 步骤 3：评估对生产计划的影响 ----------
        k3 = "enterprise:production"
        t3 = time.perf_counter()
        _emit(events, _step(k3, "评估对生产计划的影响", "running"))
        try:
            resp = await call_domain("production", "GET", "/capacity-advice")
            production_impact = resp.data if isinstance(resp.data, list) else []
            sources.append("springboot:production")
        except BackendUnavailableError:
            production_impact = [{
                "productGoodsId": None,
                "suggestion": "生产计划与产能数据由 SpringBoot/PostgreSQL 承载，当前未切流，无法评估明细影响；请启用 BACKEND_MODE=remote 后重试。",
            }]
            sources.append("unavailable:production")
        _emit(events, _step(k3, "评估对生产计划的影响", "done",
                            result=f"返回 {len(production_impact)} 条产能评估",
                            duration=round(time.perf_counter() - t3, 2)))

        answer = self._markdown(question, low_stock, purchase_advice, production_impact)
        k4 = "enterprise:summary"
        _emit(events, _step(k4, "汇总跨域协同结论", "done", result="已汇总", duration=0.0))
        return {
            "answer": answer,
            "lowStock": low_stock,
            "purchaseAdvice": purchase_advice,
            "productionImpact": production_impact,
            "sources": sources,
        }

    @staticmethod
    def _local_low_stock() -> list[dict]:
        """防腐层本地模式下的只读回退：复用现有 query_low_stock 工具。"""
        from agent.tools import query_low_stock

        raw = query_low_stock.func()
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            return []
        return data if isinstance(data, list) else data.get("items", [])

    @staticmethod
    def _markdown(question: str, low_stock: list[dict], purchase: list[dict], production: list[dict]) -> str:
        lines = ["## 跨领域协同分析（库存 → 采购 → 生产）", "", f"**问题**：{question}", ""]
        lines.append("### 1. 库存不足识别")
        if low_stock:
            lines.append("| 商品 | 仓库 | 可用量 | 安全库存 |")
            lines.append("| --- | --- | ---: | ---: |")
            for r in low_stock[:10]:
                lines.append(f"| {r.get('goodsName') or r.get('goodsId')} | {r.get('warehouseId', '—')} "
                             f"| {r.get('availableQty', r.get('qty', '—'))} | {r.get('safetyStock', '—')} |")
        else:
            lines.append("当前未发现低于安全库存的物料。")
        lines.append("")
        lines.append("### 2. 采购补货建议")
        if purchase:
            lines.append("| 商品 | 建议采购量 |")
            lines.append("| --- | ---: |")
            for r in purchase[:10]:
                lines.append(f"| {r.get('goodsName') or r.get('goodsId')} | {r.get('suggestedQty', '—')} |")
        else:
            lines.append("暂无采购建议。")
        lines.append("")
        lines.append("### 3. 对生产计划的影响")
        for r in production[:10]:
            lines.append(f"- {r.get('productName') or r.get('productGoodsId') or '生产域'}：{r.get('suggestion', '—')}")
        lines.extend(["", "> 边界说明：采购订单与生产工单仅可创建 status=0 草稿；实际库存变动由仓储域审核执行单据后经唯一库存服务完成。"])
        return "\n".join(lines)


_supervisor = EnterpriseSupervisor()


def get_enterprise_supervisor() -> EnterpriseSupervisor:
    return _supervisor
