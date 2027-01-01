"""供应商比价多特征排序算法实验。

在既有“最低价 + 价差 + 报价数量 + 推荐供应商”基础上，对同一物料行的报价计算四维得分：
- 价格竞争力 price：组内最低价 / 当前报价，最低价为 1.0，报价越高按比例衰减；
- 交货周期 delivery：组内交期逆序 min-max，最短交期为 1.0、最长为 0，全部相同记 1.0；
- 历史质量 quality：批次合格率的贝叶斯平滑值，先验合格率 0.90、先验强度 5 批；
- 历史履约 fulfillment：0.8 × 按期交付率（平滑）+ 0.2 × (1 - 平均延期天数 / 15)，无历史时取中性先验 0.85。

默认权重（balanced）：价格 0.55、交期 0.20、质量 0.15、履约 0.10。
权重业务含义：采购成本仍是主导因素，但为交期、质量与履约稳定性保留合计 45% 的调节空间，
避免“唯最低价”选中低价但交期长/质量差/经常延期的供应商。

说明：默认策略仍是 lowest_price，保持既有比价与订单生成零回归；多特征排序通过
strategy="multi_feature" 显式启用，作为算法实验与可选业务策略。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("wms.ai_algo.ranking")

_HISTORY_FILE = Path(__file__).resolve().parent / "knowledge" / "supplier_history.json"

QUALITY_PRIOR = 0.90
QUALITY_PRIOR_BATCHES = 5.0
FULFILLMENT_PRIOR = 0.85
FULFILLMENT_PRIOR_ORDERS = 5.0
DELAY_HORIZON_DAYS = 15.0
DEFAULT_PROFILE = "balanced"

WEIGHT_PROFILES: dict[str, dict[str, float]] = {
    "balanced": {"price": 0.55, "delivery": 0.20, "quality": 0.15, "fulfillment": 0.10},
    "cost_first": {"price": 0.70, "delivery": 0.15, "quality": 0.10, "fulfillment": 0.05},
    "delivery_first": {"price": 0.40, "delivery": 0.35, "quality": 0.15, "fulfillment": 0.10},
    "quality_first": {"price": 0.35, "delivery": 0.15, "quality": 0.35, "fulfillment": 0.15},
}

WEIGHT_MEANINGS = {
    "price": "价格竞争力：采购成本仍是首要因素（最低价/报价，0~1），权重越高越偏向低价",
    "delivery": "交货周期：交期越短得分越高（组内逆序 min-max，0~1），权重越高越偏向快交付",
    "quality": "历史质量表现：供应商历史批次合格率的贝叶斯平滑值（0~1），降低低价低质风险",
    "fulfillment": "历史履约表现：按期交付率与平均延期天数综合（0~1），衡量长期交付稳定性",
}

NORMALIZATION = {
    "price": "priceScore = min_price / quote_price，截断到 (0, 1]；价格相同均为 1.0；对报价倍数变化稳定、不受极端高价拉偏",
    "delivery": "(max_lead_days - lead_days) / (max_lead_days - min_lead_days)；组内交期相同时均为 1.0；仅用于同一物料行内比较",
    "quality": "(batches_passed + 5 × 0.90) / (batches_total + 5)；小样本向 0.90 先验收缩，无历史时取 0.90",
    "fulfillment": "0.8 × [(on_time_orders + 5 × 0.85) / (orders_total + 5)] + 0.2 × max(0, 1 - avg_delay_days / 15)；无历史时取 0.85",
    "total": "totalScore = Σ(weight_i × score_i)，权重非负且和为 1；按 totalScore 降序，平局依次按报价低、交期短、quoteId 小",
}

TRAINING_ROADMAP = [
    {
        "stage": "数据积累（0~6 个月）",
        "actions": "把采购订单、入库验收、质检不合格记录、到货时间、退货/索赔、报价与成交结果按 supplier_id + goods_id + 时间落库；至少积累每供应商 30+ 笔成交与 100+ 批验收。",
        "label": "构造样本标签：成交选择（selected/not）、履约结果（按期、合格率、总拥有成本 TCO）、客户投诉/停线损失等。",
    },
    {
        "stage": "离线学习排序（6~12 个月）",
        "actions": "以“同一询价单同一物料行的多个报价”为组，训练 Learning-to-Rank（LambdaMART / ListNet）或 Pairwise RankNet；特征扩展为价格、交期、历史质量、历史履约、产能利用率、账期、距离/运费、物料品类专长、报价有效期、季节性。",
        "label": "以真实成交选择 + 履约结果（含延期/不合格惩罚）作为相关性标签，使用 NDCG@1、MRR、成交后履约合格率评估；按时间切分避免数据泄漏。",
    },
    {
        "stage": "在线校准与闭环（12 个月+）",
        "actions": "用逻辑回归/Platt 校准输出可解释概率，再与业务规则（单源/多源、框架协议、供应商配额）融合；A/B 或影子模式对比多特征加权基线，监控推荐变更率、采购降本率、按期交付率、来料合格率。",
        "label": "冷启动供应商使用先验/相似品类迁移，定期用新履约数据增量训练，防止供应商策略被历史偏见锁定。",
    },
]


@dataclass
class RankingConfig:
    strategy: str = "multi_feature"
    profile: str = DEFAULT_PROFILE
    weights: dict[str, float] | None = None


def validate_weights(weights: dict[str, float]) -> dict[str, float]:
    clean = {key: float(weights.get(key, 0.0)) for key in ("price", "delivery", "quality", "fulfillment")}
    if any(v < 0 for v in clean.values()):
        raise ValueError("权重不能为负数")
    total = sum(clean.values())
    if total <= 0 or abs(total - 1.0) > 1e-6:
        raise ValueError(f"权重之和必须为 1.0（当前 {total:.4f}）")
    return {key: round(v, 6) for key, v in clean.items()}


def resolve_weights(profile: str | None = None, weights: dict[str, float] | None = None) -> tuple[str, dict[str, float]]:
    """解析权重：显式 weights 优先（校验和为 1），否则按 profile（默认 balanced）。"""
    if weights is not None:
        return "custom", validate_weights(weights)
    name = (profile or DEFAULT_PROFILE).strip().lower()
    if name not in WEIGHT_PROFILES:
        raise ValueError(f"未知权重档位 {profile}（可选 {', '.join(WEIGHT_PROFILES)}）")
    return name, dict(WEIGHT_PROFILES[name])


def load_supplier_history(path: Path | str | None = None) -> dict[int, dict[str, Any]]:
    """加载供应商标量化历史数据，按 supplierId 索引；文件缺失返回空字典（走中性先验）。"""
    file = Path(path) if path else _HISTORY_FILE
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
        return {int(item["supplierId"]): dict(item) for item in raw.get("suppliers", [])}
    except Exception as exc:
        logger.warning("供应商历史数据加载失败，使用中性先验: %s", exc)
        return {}


def history_scores(supplier_id: int, history: dict[int, dict[str, Any]] | None) -> dict[str, Any]:
    """计算单个供应商的历史质量/履约得分及原始可解释指标。"""
    entry = (history or {}).get(int(supplier_id))
    if not entry:
        return {
            "hasHistory": False, "qualityScore": QUALITY_PRIOR, "fulfillmentScore": FULFILLMENT_PRIOR,
            "qualityPassRate": None, "onTimeRate": None, "avgDelayDays": None,
            "batchesTotal": 0, "ordersTotal": 0,
            "rawQualityPassRate": QUALITY_PRIOR, "rawOnTimeRate": FULFILLMENT_PRIOR,
        }
    batches_total = max(0, int(entry.get("batchesTotal") or 0))
    batches_passed = max(0, min(batches_total, int(entry.get("batchesPassed") or 0)))
    orders_total = max(0, int(entry.get("ordersTotal") or 0))
    on_time = max(0, min(orders_total, int(entry.get("onTimeOrders") or 0)))
    avg_delay = max(0.0, float(entry.get("avgDelayDays") or 0.0))
    quality = (batches_passed + QUALITY_PRIOR_BATCHES * QUALITY_PRIOR) / (batches_total + QUALITY_PRIOR_BATCHES)
    on_time_smoothed = (on_time + FULFILLMENT_PRIOR_ORDERS * FULFILLMENT_PRIOR) / (orders_total + FULFILLMENT_PRIOR_ORDERS)
    delay_penalty = max(0.0, 1.0 - min(avg_delay, DELAY_HORIZON_DAYS) / DELAY_HORIZON_DAYS)
    fulfillment = 0.8 * on_time_smoothed + 0.2 * delay_penalty
    return {
        "hasHistory": True,
        "qualityScore": round(max(0.0, min(1.0, quality)), 4),
        "fulfillmentScore": round(max(0.0, min(1.0, fulfillment)), 4),
        "qualityPassRate": round(batches_passed / batches_total, 4) if batches_total else None,
        "onTimeRate": round(on_time / orders_total, 4) if orders_total else None,
        "avgDelayDays": round(avg_delay, 2),
        "batchesTotal": batches_total,
        "ordersTotal": orders_total,
        "rawQualityPassRate": round(batches_passed / batches_total, 4) if batches_total else QUALITY_PRIOR,
        "rawOnTimeRate": round(on_time / orders_total, 4) if orders_total else FULFILLMENT_PRIOR,
    }


def _normalize_quote(q: dict[str, Any]) -> dict[str, Any]:
    return {
        "quoteId": int(q.get("quoteId") or q.get("quote_id") or 0),
        "supplierId": int(q.get("supplierId") or q.get("supplier_id")),
        "supplierName": str(q.get("supplierName") or q.get("supplier_name") or ""),
        "unitPrice": float(q.get("unitPrice") if q.get("unitPrice") is not None else q.get("unit_price")),
        "leadDays": int(q.get("leadDays") if q.get("leadDays") is not None else q.get("lead_days") or 0),
    }


def rank_quotes(
    quotes: list[dict[str, Any]],
    *,
    strategy: str = "multi_feature",
    profile: str | None = None,
    weights: dict[str, float] | None = None,
    history: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """对同一物料行的多条报价排序，返回推荐结果、得分明细与归因。"""
    if not quotes:
        raise ValueError("无报价可排序")
    normalized = [_normalize_quote(q) for q in quotes]
    if any(q["unitPrice"] <= 0 for q in normalized):
        raise ValueError("报价单价必须大于 0")
    profile_name, resolved_weights = resolve_weights(profile, weights)
    min_price = min(q["unitPrice"] for q in normalized)
    max_price = max(q["unitPrice"] for q in normalized)
    min_lead = min(q["leadDays"] for q in normalized)
    max_lead = max(q["leadDays"] for q in normalized)
    quote_pool = list(normalized)
    if strategy == "lowest_price":
        ranked_pool = sorted(quote_pool, key=lambda q: (q["unitPrice"], q["leadDays"], q["quoteId"]))
        for idx, q in enumerate(ranked_pool, start=1):
            q["rank"] = idx
            q["isRecommended"] = idx == 1
        best = ranked_pool[0]
        return {
            "strategy": "lowest_price", "profile": None, "weights": None,
            "normalization": None, "lowestPriceSupplierId": best["supplierId"], "lowestPrice": best["unitPrice"],
            "highestPrice": max_price, "priceSpread": round(max_price - min_price, 2),
            "recommendedSupplierId": best["supplierId"], "recommendedPrice": best["unitPrice"],
            "pricePremiumPctVsLowest": 0.0,
            "quotes": ranked_pool,
        }
    if strategy != "multi_feature":
        raise ValueError("strategy 仅支持 lowest_price 或 multi_feature")
    for q in quote_pool:
        price_score = max(0.0, min(1.0, min_price / q["unitPrice"]))
        if max_lead == min_lead:
            delivery_score = 1.0
        else:
            delivery_score = max(0.0, min(1.0, (max_lead - q["leadDays"]) / (max_lead - min_lead)))
        hist = history_scores(q["supplierId"], history)
        scores = {
            "price": round(price_score, 4),
            "delivery": round(delivery_score, 4),
            "quality": round(hist["qualityScore"], 4),
            "fulfillment": round(hist["fulfillmentScore"], 4),
        }
        weighted = {key: round(resolved_weights[key] * scores[key], 4) for key in scores}
        total = round(sum(weighted.values()), 4)
        q.update({
            "scores": scores, "weightedContributions": weighted, "totalScore": total, "totalScore100": round(total * 100, 2),
            "pricePremiumPctVsLowest": round((q["unitPrice"] - min_price) / min_price * 100, 2) if min_price else 0.0,
            "history": {
                "hasHistory": hist["hasHistory"], "qualityPassRate": hist["qualityPassRate"],
                "onTimeRate": hist["onTimeRate"], "avgDelayDays": hist["avgDelayDays"],
                "batchesTotal": hist["batchesTotal"], "ordersTotal": hist["ordersTotal"],
            },
        })
    ranked_pool = sorted(quote_pool, key=lambda q: (-q["totalScore"], q["unitPrice"], q["leadDays"], q["quoteId"]))
    for idx, q in enumerate(ranked_pool, start=1):
        q["rank"] = idx
        q["isRecommended"] = idx == 1
    best = ranked_pool[0]
    lowest_quote = min(normalized, key=lambda q: (q["unitPrice"], q["leadDays"], q["quoteId"]))
    return {
        "strategy": "multi_feature", "profile": profile_name, "weights": resolved_weights,
        "normalization": NORMALIZATION, "lowestPriceSupplierId": lowest_quote["supplierId"],
        "lowestPrice": lowest_quote["unitPrice"], "highestPrice": max_price,
        "priceSpread": round(max_price - min_price, 2),
        "recommendedSupplierId": best["supplierId"], "recommendedPrice": best["unitPrice"],
        "pricePremiumPctVsLowest": round((best["unitPrice"] - lowest_quote["unitPrice"]) / lowest_quote["unitPrice"] * 100, 2)
        if lowest_quote["unitPrice"] else 0.0,
        "quotes": ranked_pool,
    }


__all__ = [
    "DEFAULT_PROFILE", "NORMALIZATION", "TRAINING_ROADMAP", "WEIGHT_MEANINGS", "WEIGHT_PROFILES",
    "RankingConfig", "history_scores", "load_supplier_history", "rank_quotes", "resolve_weights", "validate_weights",
]
