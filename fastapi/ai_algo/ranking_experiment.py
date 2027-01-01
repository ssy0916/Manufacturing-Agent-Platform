"""供应商比价多特征排序实验：合成报价场景下对比最低价策略与四特征加权排序。

用法：
    python -m ai_algo.ranking_experiment

输出：
    ai_algo/reports/ranking_experiment.json
    ai_algo/reports/ranking_experiment.md

说明：供应商历史质量/履约数据为 ai_algo/knowledge/supplier_history.json 中的演示构造数据，
报价场景为可复现合成数据；结论用于验证算法行为与权重敏感性，不应表述为真实采购降本实绩。
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from ai_algo.ranking import (
    NORMALIZATION,
    TRAINING_ROADMAP,
    WEIGHT_MEANINGS,
    WEIGHT_PROFILES,
    history_scores,
    load_supplier_history,
    rank_quotes,
)

REPORT_DIR = Path(__file__).resolve().parent / "reports"
SEED = 20261231
SUPPLIER_IDS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]

GOODS_SCENARIOS = [
    {"goodsId": 20, "goodsName": "深沟球轴承 6204-2RS", "basePrice": 62.0, "qty": 200, "leadRange": (2, 9), "suppliers": [1, 4, 7, 9]},
    {"goodsId": 19, "goodsName": "封箱胶带 48mm*150m", "basePrice": 6.8, "qty": 500, "leadRange": (1, 7), "suppliers": [2, 4, 6, 8, 10]},
    {"goodsId": 18, "goodsName": "PE缠绕膜 50cm*300m", "basePrice": 28.0, "qty": 120, "leadRange": (1, 8), "suppliers": [2, 6, 8, 10]},
    {"goodsId": 16, "goodsName": "五层瓦楞纸箱 400*300*200", "basePrice": 8.5, "qty": 800, "leadRange": (1, 10), "suppliers": [2, 4, 6, 10]},
    {"goodsId": 4, "goodsName": "贴片电容 100nF 0603", "basePrice": 32.0, "qty": 60, "leadRange": (2, 12), "suppliers": [3, 4, 9]},
    {"goodsId": 6, "goodsName": "电解电容 470μF/25V", "basePrice": 1.6, "qty": 1500, "leadRange": (2, 12), "suppliers": [3, 4, 9]},
]


def _quote_rows(quotes: list[dict[str, Any]], history: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for q in sorted(quotes, key=lambda x: (x["unitPrice"], x["leadDays"], x["supplierId"])):
        hist = history_scores(q["supplierId"], history)
        rows.append({
            "supplierId": q["supplierId"], "supplierName": q["supplierName"],
            "unitPrice": q["unitPrice"], "leadDays": q["leadDays"],
            "historyQualityPassRate": round(hist["rawQualityPassRate"], 4),
            "historyOnTimeRate": round(hist["rawOnTimeRate"], 4),
            "historyAvgDelayDays": hist["avgDelayDays"],
        })
    return rows


def generate_scenarios(history: dict[int, dict[str, Any]], count: int = 72, seed: int = SEED) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    scenarios: list[dict[str, Any]] = []
    for idx in range(count):
        goods = GOODS_SCENARIOS[idx % len(GOODS_SCENARIOS)]
        candidates = [(sid, history[sid]["supplierName"]) for sid in goods["suppliers"] if sid in history]
        k = min(rng.choice([2, 3, 3, 4]), len(candidates))
        chosen = rng.sample(candidates, k)
        quotes = []
        for sid, name in chosen:
            price_factor = rng.uniform(0.84, 1.26)
            unit_price = round(goods["basePrice"] * price_factor, 2)
            lead = rng.randint(*goods["leadRange"])
            quotes.append({
                "quoteId": idx * 10 + sid, "supplierId": sid, "supplierName": name,
                "unitPrice": max(0.01, unit_price), "leadDays": lead,
            })
        scenarios.append({
            "scenarioId": f"SCN-{idx + 1:03d}", "goodsId": goods["goodsId"], "goodsName": goods["goodsName"],
            "qty": goods["qty"], "quotes": quotes,
        })
    return scenarios


def _metrics_for_strategy(
    scenarios: list[dict[str, Any]], history: dict[int, dict[str, Any]], strategy: str, profile: str | None = None,
) -> dict[str, Any]:
    changed = 0
    premiums, lead_deltas, lead_days, qualities, ontimes, quality_deltas, ontime_deltas = [], [], [], [], [], [], []
    examples: list[dict[str, Any]] = []
    for sc in scenarios:
        lowest = min(sc["quotes"], key=lambda q: (q["unitPrice"], q["leadDays"], q["quoteId"]))
        if strategy == "lowest_price":
            ranking = rank_quotes(sc["quotes"], strategy="lowest_price")
        else:
            ranking = rank_quotes(sc["quotes"], strategy="multi_feature", profile=profile, history=history)
        selected = ranking["quotes"][0]
        low_hist = history_scores(lowest["supplierId"], history)
        sel_hist = history_scores(selected["supplierId"], history)
        is_changed = selected["supplierId"] != lowest["supplierId"]
        premium = (selected["unitPrice"] - lowest["unitPrice"]) / lowest["unitPrice"] * 100
        lead_delta = selected["leadDays"] - lowest["leadDays"]
        q_delta = (sel_hist["rawQualityPassRate"] - low_hist["rawQualityPassRate"]) * 100
        o_delta = (sel_hist["rawOnTimeRate"] - low_hist["rawOnTimeRate"]) * 100
        changed += int(is_changed)
        premiums.append(premium)
        lead_deltas.append(lead_delta)
        lead_days.append(selected["leadDays"])
        qualities.append(sel_hist["rawQualityPassRate"])
        ontimes.append(sel_hist["rawOnTimeRate"])
        quality_deltas.append(q_delta)
        ontime_deltas.append(o_delta)
        if is_changed and len(examples) < 8:
            examples.append({
                "scenarioId": sc["scenarioId"], "goodsId": sc["goodsId"], "goodsName": sc["goodsName"],
                "lowestPriceSupplier": {"supplierId": lowest["supplierId"], "supplierName": lowest["supplierName"],
                                        "unitPrice": lowest["unitPrice"], "leadDays": lowest["leadDays"]},
                "selectedSupplier": {"supplierId": selected["supplierId"], "supplierName": selected["supplierName"],
                                     "unitPrice": selected["unitPrice"], "leadDays": selected["leadDays"],
                                     "totalScore": selected.get("totalScore"), "scores": selected.get("scores")},
                "pricePremiumPct": round(premium, 2), "leadDaysDelta": lead_delta,
                "qualityPassRateDeltaPct": round(q_delta, 2), "onTimeRateDeltaPct": round(o_delta, 2),
            })
    n = max(1, len(scenarios))

    def _avg(values: list[float]) -> float:
        return round(sum(values) / n, 3) if values else 0.0

    return {
        "strategy": strategy, "profile": profile, "scenarios": len(scenarios),
        "changedVsLowest": changed, "changedRate": round(changed / n, 4),
        "avgPricePremiumPct": _avg(premiums), "maxPricePremiumPct": round(max(premiums), 2) if premiums else 0.0,
        "avgSelectedLeadDays": _avg(lead_days), "avgLeadDaysDeltaVsLowest": _avg(lead_deltas),
        "avgSelectedQualityPassRate": round(_avg(qualities), 4),
        "avgSelectedOnTimeRate": round(_avg(ontimes), 4),
        "avgQualityDeltaPct": _avg(quality_deltas), "avgOnTimeDeltaPct": _avg(ontime_deltas),
        "examples": examples,
    }


def run_experiment(seed: int = SEED, scenarios_count: int = 72) -> dict[str, Any]:
    started = time.perf_counter()
    history = load_supplier_history()
    scenarios = generate_scenarios(history, count=scenarios_count, seed=seed)
    legacy = _metrics_for_strategy(scenarios, history, "lowest_price")
    by_profile = {}
    for name in WEIGHT_PROFILES:
        by_profile[name] = _metrics_for_strategy(scenarios, history, "multi_feature", name)
    balanced = by_profile["balanced"]
    seed_case = rank_quotes(
        [
            {"quoteId": 1, "supplierId": 4, "supplierName": "京诚五金机电批发部", "unitPrice": 65.00, "leadDays": 3},
            {"quoteId": 2, "supplierId": 7, "supplierName": "东莞市精工机械配件厂", "unitPrice": 62.50, "leadDays": 5},
        ],
        strategy="multi_feature", profile="balanced", history=history,
    )
    seed_case_legacy = rank_quotes(
        [
            {"quoteId": 1, "supplierId": 4, "supplierName": "京诚五金机电批发部", "unitPrice": 65.00, "leadDays": 3},
            {"quoteId": 2, "supplierId": 7, "supplierName": "东莞市精工机械配件厂", "unitPrice": 62.50, "leadDays": 5},
        ],
        strategy="lowest_price",
    )
    history_table = []
    for sid in SUPPLIER_IDS:
        if sid not in history:
            continue
        hist = history_scores(sid, history)
        history_table.append({
            "supplierId": sid, "supplierName": history[sid]["supplierName"],
            "batchesTotal": hist["batchesTotal"], "qualityPassRate": hist["qualityPassRate"],
            "qualityScore": hist["qualityScore"], "ordersTotal": hist["ordersTotal"],
            "onTimeRate": hist["onTimeRate"], "avgDelayDays": hist["avgDelayDays"],
            "fulfillmentScore": hist["fulfillmentScore"],
        })
    return {
        "reportType": "supplier_ranking_experiment",
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "elapsedSeconds": round(time.perf_counter() - started, 3),
        "seed": seed,
        "caveat": "报价为合成场景，供应商历史质量/履约为演示构造数据；用于算法行为与权重敏感性验证，不代表真实采购绩效。",
        "featureNormalization": NORMALIZATION,
        "weightBusinessMeaning": WEIGHT_MEANINGS,
        "defaultProfile": "balanced",
        "weightProfiles": WEIGHT_PROFILES,
        "decision": "multi_feature 为显式可选策略；比价接口默认仍为 lowest_price，避免改变既有推荐与订单生成结果。",
        "trainingRoadmap": TRAINING_ROADMAP,
        "experimentDesign": {
            "scenarios": len(scenarios), "goodsKinds": len(GOODS_SCENARIOS),
            "suppliers": len(history), "quotesPerScenario": "按物料品类限定 3~5 家候选供应商后随机 2~4 家",
            "priceGeneration": "基准价 × U(0.84, 1.26)", "leadDays": "见各物料区间随机",
            "selection": "固定随机种子 20261231 生成；历史数据演示构造",
        },
        "history": history_table,
        "summary": {"lowest_price": legacy, **by_profile},
        "seedInquiryCase": {
            "description": "演示询价单 XJ202612300001 的深沟球轴承 6204-2RS（200 个）两家报价",
            "lowestPrice": seed_case_legacy,
            "multiFeature": seed_case,
        },
        "scenarioPreview": scenarios[:3],
    }


def _money(value: float) -> str:
    return f"{value:.2f}"


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# 供应商比价多特征排序算法实验",
        "",
        f"- 生成时间：{report['generatedAt']}；随机种子：{report['seed']}",
        f"- 口径说明：{report['caveat']}",
        f"- 策略决策：{report['decision']}",
        "",
        "## 1. 特征归一化",
        "",
        "| 特征 | 归一化公式 | 业务含义 |",
        "| --- | --- | --- |",
        f"| 价格竞争力 | {report['featureNormalization']['price']} | {report['weightBusinessMeaning']['price']} |",
        f"| 交货周期 | {report['featureNormalization']['delivery']} | {report['weightBusinessMeaning']['delivery']} |",
        f"| 历史质量 | {report['featureNormalization']['quality']} | {report['weightBusinessMeaning']['quality']} |",
        f"| 历史履约 | {report['featureNormalization']['fulfillment']} | {report['weightBusinessMeaning']['fulfillment']} |",
        "",
        f"综合得分：`{report['featureNormalization']['total']}`",
        "",
        "## 2. 权重档位与业务含义",
        "",
        "| 档位 | 价格 | 交期 | 质量 | 履约 | 适用场景 |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    profile_desc = {
        "balanced": "默认：成本优先兼顾交付与质量稳定性",
        "cost_first": "降本导向：价格权重 70%，适合标准件、非关键物料",
        "delivery_first": "保交付：交期权重 35%，适合停线风险高/急单",
        "quality_first": "质量敏感：质量权重 35%，适合关键零部件/客诉敏感物料",
    }
    for name, w in report["weightProfiles"].items():
        lines.append(f"| {name} | {w['price']:.2f} | {w['delivery']:.2f} | {w['quality']:.2f} | {w['fulfillment']:.2f} | {profile_desc.get(name, '')} |")
    lines += [
        "",
        "## 3. 实验设计与结果",
        "",
        f"- 合成场景：{report['experimentDesign']['scenarios']} 个（{report['experimentDesign']['goodsKinds']} 类物料 × 随机 2~4 家供应商），"
        f"报价生成：{report['experimentDesign']['priceGeneration']}，交期随机区间。",
        f"- 历史数据：{report['experimentDesign']['suppliers']} 家演示供应商；质量得分为批次合格率贝叶斯平滑，履约得分为按期率与延期天数综合。",
        "",
        "| 策略 | 变更率(vs 最低价) | 平均价格溢价 | 平均交期(天) | 交期变化(vs 最低价) | 平均历史合格率 | 平均历史按期率 | 质量变化 | 按期率变化 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    labels = {"lowest_price": "最低价（基线）", "balanced": "多特征-balanced", "cost_first": "多特征-cost_first",
              "delivery_first": "多特征-delivery_first", "quality_first": "多特征-quality_first"}
    for key in ("lowest_price", "balanced", "cost_first", "delivery_first", "quality_first"):
        m = report["summary"][key]
        lines.append(
            f"| {labels.get(key, key)} | {m['changedRate']*100:.2f}% | {m['avgPricePremiumPct']:.2f}% | {m['avgSelectedLeadDays']:.2f} | "
            f"{m['avgLeadDaysDeltaVsLowest']:+.2f} | {m['avgSelectedQualityPassRate']*100:.2f}% | {m['avgSelectedOnTimeRate']*100:.2f}% | "
            f"{m['avgQualityDeltaPct']:+.2f}pp | {m['avgOnTimeDeltaPct']:+.2f}pp |"
        )
    lines += [
        "",
        "> 解读：balanced 多特征排序会在部分场景放弃最低价，换取更短交期与更高的历史质量/履约；"
        "cost_first 更接近最低价，delivery_first / quality_first 则在对应维度上获得更大改善。"
        "这些是“选择偏好”而非绝对优劣，需结合物料关键度与真实履约结果选档。",
        "",
        "## 4. 推荐变更示例（balanced）",
        "",
        "| 场景 | 物料 | 最低价供应商（价格/交期） | 多特征推荐（价格/交期/得分） | 价格溢价 | 交期变化 | 历史合格率变化 | 按期率变化 |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for ex in report["summary"]["balanced"]["examples"][:6]:
        low, sel = ex["lowestPriceSupplier"], ex["selectedSupplier"]
        lines.append(
            f"| {ex['scenarioId']} | {ex['goodsName']} | {low['supplierName']}（{_money(low['unitPrice'])}/{low['leadDays']}天） | "
            f"{sel['supplierName']}（{_money(sel['unitPrice'])}/{sel['leadDays']}天/{sel['totalScore']}） | "
            f"{ex['pricePremiumPct']:+.2f}% | {ex['leadDaysDelta']:+d}天 | {ex['qualityPassRateDeltaPct']:+.2f}pp | {ex['onTimeRateDeltaPct']:+.2f}pp |"
        )
    case = report["seedInquiryCase"]
    lines += [
        "",
        "### 演示询价单真实种子数据回放",
        "",
        f"- {case['description']}：最低价策略推荐 **{case['lowestPrice']['recommendedSupplierId']} 号供应商**（{_money(case['lowestPrice']['recommendedPrice'])} 元 / "
        f"{case['lowestPrice']['quotes'][0]['leadDays']} 天）；balanced 多特征推荐 **{case['multiFeature']['recommendedSupplierId']} 号供应商**（{_money(case['multiFeature']['recommendedPrice'])} 元 / "
        f"{case['multiFeature']['quotes'][0]['leadDays']} 天），价格溢价 {case['multiFeature']['pricePremiumPctVsLowest']:.2f}%，综合得分 {case['multiFeature']['quotes'][0]['totalScore']}。",
        "- 变更原因：7 号供应商虽便宜 2.50 元，但交期慢 2 天且历史质量/履约均低于 4 号，交期权重（0.20）与质量/履约权重合计抵消了 3.85% 的价差。",
        "",
        "## 5. 供应商历史数据（演示构造）",
        "",
        "| 供应商 | 验收批次 | 合格率 | 质量得分（平滑） | 订单数 | 按期率 | 平均延期(天) | 履约得分 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for h in report["history"]:
        lines.append(
            f"| {h['supplierName']} | {h['batchesTotal']} | {h['qualityPassRate']*100:.2f}% | {h['qualityScore']:.4f} | "
            f"{h['ordersTotal']} | {h['onTimeRate']*100:.2f}% | {h['avgDelayDays']:.1f} | {h['fulfillmentScore']:.4f} |"
        )
    lines += ["", "## 6. 后续真实历史数据训练排序模型扩展方向", ""]
    for stage in report["trainingRoadmap"]:
        lines.append(f"### {stage['stage']}")
        lines.append(f"- 数据与动作：{stage['actions']}")
        lines.append(f"- 标签与评估：{stage['label']}")
        lines.append("")
    lines += [
        "## 7. 复现与接口",
        "",
        "```bash",
        "cd fastapi",
        "PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.ranking_experiment",
        "# 默认最低价（兼容旧行为）",
        'curl -X POST http://localhost:8000/wms/comparison/1 -H "Authorization: Bearer <token>"',
        "# 多特征排序（显式启用）",
        'curl -X POST http://localhost:8000/wms/comparison/1 -H "Authorization: Bearer <token>" \\',
        "  -H 'Content-Type: application/json' -d '{\"strategy\":\"multi_feature\",\"profile\":\"balanced\"}'",
        "```",
        "",
    ]
    return "\n".join(lines)


def write_reports(report: dict[str, Any], out_dir: Path | str = REPORT_DIR) -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / "ranking_experiment.json"
    md_path = out / "ranking_experiment.md"
    csv_path = out / "ranking_experiment_summary.csv"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8-sig") as fp:
        writer = csv.writer(fp)
        writer.writerow(["strategy", "profile", "changedRate", "avgPricePremiumPct", "avgSelectedLeadDays",
                         "avgLeadDaysDeltaVsLowest", "avgSelectedQualityPassRate", "avgSelectedOnTimeRate"])
        for key, m in report["summary"].items():
            writer.writerow([m["strategy"], m["profile"] or "", m["changedRate"], m["avgPricePremiumPct"],
                             m["avgSelectedLeadDays"], m["avgLeadDaysDeltaVsLowest"],
                             m["avgSelectedQualityPassRate"], m["avgSelectedOnTimeRate"]])
    return {"json": str(json_path), "markdown": str(md_path), "csv": str(csv_path)}


def main() -> None:
    parser = argparse.ArgumentParser(description="供应商多特征排序算法实验")
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--scenarios", type=int, default=72)
    parser.add_argument("--out-dir", default=str(REPORT_DIR))
    args = parser.parse_args()
    report = run_experiment(seed=args.seed, scenarios_count=args.scenarios)
    paths = write_reports(report, args.out_dir)
    print("=== 供应商多特征排序实验摘要 ===")
    for key in ("lowest_price", "balanced", "cost_first", "delivery_first", "quality_first"):
        m = report["summary"][key]
        print(
            f"{key:<15} 变更率={m['changedRate']*100:5.1f}%  价格溢价={m['avgPricePremiumPct']:+5.2f}%  "
            f"交期={m['avgSelectedLeadDays']:.2f}天({m['avgLeadDaysDeltaVsLowest']:+.2f})  "
            f"合格率={m['avgSelectedQualityPassRate']*100:.1f}%  按期率={m['avgSelectedOnTimeRate']*100:.1f}%"
        )
    print(f"报告已写入：{paths['markdown']}\n           {paths['json']}")


if __name__ == "__main__":
    main()
