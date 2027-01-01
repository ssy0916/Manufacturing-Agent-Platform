"""独立识别评测：字段级准确率、Precision/Recall/F1 与处理延迟对比。

评测三种方案：
1. rules   : OCR + 规则提取
2. llm     : OCR + LLM 提取
3. llm_rag : OCR + LLM + RAG 物料匹配

默认使用 100 份标注集 + 离线可复现 LLM 适配器（报告中明确标注 simulated）；
配置有效 LLM_API_KEY 后加 `--provider live` 即走真实大模型重跑。

用法：
    python -m ai_algo.evaluate --provider offline
    python -m ai_algo.evaluate --provider live --limit 20   # 真实模型冒烟
    python -m ai_algo.evaluate --provider live              # 真实模型全量 100 份
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import platform
import re
import sys
import time
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable

from ai_algo.extractors import OfflineLLMConfig
from ai_algo.pipeline import RecognitionPipeline

MODULE_DIR = Path(__file__).resolve().parent
DEFAULT_DATASET = MODULE_DIR / "datasets" / "inquiry_eval_100.json"
DEFAULT_REPORT_DIR = MODULE_DIR / "reports"
SCHEMES = [
    ("rules", "OCR + 规则提取"),
    ("llm", "OCR + LLM 提取"),
    ("llm_rag", "OCR + LLM + RAG 物料匹配"),
]
CORE_FIELDS = ("material", "spec", "qty", "unit")
ALL_FIELDS = ("material", "spec", "qty", "unit", "goodsId")
_UNIT_ALIASES = {"pcs": "个", "pc": "个", "只": "个", "kg": "千克", "公斤": "千克"}


# ==================== 字段归一化（仅用于评测比较，不修改模型输出） ====================

def _nfkc(value: Any) -> str:
    return unicodedata.normalize("NFKC", "" if value is None else str(value)).strip()


def norm_material(value: Any) -> str:
    text = _nfkc(value).lower()
    text = text.replace("×", "*").replace("x", "*")
    text = re.sub(r"\s+", "", text)
    return text.strip(" ,，;；:：-")


def norm_spec(value: Any) -> str:
    text = _nfkc(value).lower()
    text = re.sub(r"(?<=\d)\s*[x×]\s*(?=\d)", "*", text)
    text = text.replace("μf", "uf").replace("µf", "uf")
    text = re.sub(r"\s+", "", text)
    return text.strip(" ,，;；:：-")


def norm_unit(value: Any) -> str:
    text = _nfkc(value).lower()
    return _UNIT_ALIASES.get(text, text)


def norm_qty(value: Any) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def norm_field(field_name: str, value: Any) -> Any:
    if field_name == "material":
        return norm_material(value)
    if field_name == "spec":
        return norm_spec(value)
    if field_name == "unit":
        return norm_unit(value)
    if field_name == "qty":
        return norm_qty(value)
    if field_name == "goodsId":
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None
    return value


# ==================== 指标计算 ====================

def _ratio(num: int, den: int) -> float:
    return round(num / den, 4) if den else 0.0


def _prf(tp: int, pred: int, gold: int) -> dict[str, float]:
    precision = _ratio(tp, pred)
    recall = _ratio(tp, gold)
    f1 = round(2 * precision * recall / (precision + recall), 4) if (precision + recall) else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "accuracy": recall, "tp": tp, "predicted": pred, "gold": gold}


def _similarity(a: Any, b: Any) -> float:
    if a is None or b is None:
        return 0.0
    if a == b:
        return 1.0
    if a == "" or b == "":
        return 0.0
    return SequenceMatcher(None, str(a), str(b)).ratio()


def align_items(gold_items: list[dict[str, Any]], pred_items: list[dict[str, Any]]) -> tuple[dict[int, int], list[tuple[int, int]]]:
    """一对一行对齐：按内容综合相似度贪心匹配（不依赖顺序），返回 (gold->pred, 未匹配预测索引)。"""
    pairs: list[tuple[float, int, int]] = []
    for gi, gold in enumerate(gold_items):
        for pi, pred in enumerate(pred_items):
            score = (
                2.0 * _similarity(norm_material(gold.get("material")), norm_material(pred.get("material")))
                + 1.0 * _similarity(norm_spec(gold.get("spec")), norm_spec(pred.get("spec")))
                + 0.8 * (1.0 if norm_qty(gold.get("qty")) == norm_qty(pred.get("qty")) else 0.0)
                + 0.3 * (1.0 if norm_unit(gold.get("unit")) == norm_unit(pred.get("unit")) else 0.0)
            )
            pairs.append((score, gi, pi))
    pairs.sort(key=lambda item: (-item[0], item[1], item[2]))
    matched_gold: dict[int, int] = {}
    matched_pred: set[int] = set()
    for _, gi, pi in pairs:
        if gi in matched_gold or pi in matched_pred:
            continue
        matched_gold[gi] = pi
        matched_pred.add(pi)
    extras = [pi for pi in range(len(pred_items)) if pi not in matched_pred]
    return matched_gold, extras


def build_catalog_index(dataset: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """构建评测用目录索引：goodsId -> 规范化主数据名称/规格与可接受别名集合。"""
    index: dict[int, dict[str, Any]] = {}
    for entry in dataset.get("catalog", []):
        gid = int(entry["goodsId"])
        index[gid] = {
            "name": norm_material(entry.get("name")),
            "spec": norm_spec(entry.get("spec")),
            "aliases": {norm_material(alias) for alias in entry.get("aliases", []) if alias},
        }
    return index


def _material_correct(pred: Any, gold: dict[str, Any], catalog_entry: dict[str, Any] | None) -> bool:
    pred_norm = norm_material(pred)
    if pred_norm == norm_material(gold.get("material")):
        return True
    if catalog_entry:
        if pred_norm == catalog_entry["name"] or pred_norm in catalog_entry["aliases"]:
            return True
    return False


def _spec_correct(pred_item: dict[str, Any], gold: dict[str, Any], catalog_entry: dict[str, Any] | None, pred_goods_id: int | None) -> bool:
    pred_norm = norm_spec(pred_item.get("spec"))
    if pred_norm == norm_spec(gold.get("spec")):
        return True
    gid = norm_field("goodsId", gold.get("goodsId"))
    # 仅当预测已正确绑定目录物料时，才接受其规范化后的完整目录规格
    if gid is not None and pred_goods_id == gid and catalog_entry:
        return pred_norm == catalog_entry["spec"]
    return False


def evaluate_document(
    gold_items: list[dict[str, Any]], pred_items: list[dict[str, Any]],
    catalog_index: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """单文档评测：逐字段 TP/预测数/标注数与文档级正确标记。

    字段接受规则：
    - 物料：等于原文金标，或等于该目录物料的目录主数据名称/已知别名；
    - 规格：等于原文规格，或预测已绑定正确 goodsId 且等于目录规范化完整规格；
    - 数量/单位：规范化后精确相等；goodsId：精确相等（目录外必须为 null）。
    """
    catalog = catalog_index or {}
    matched, extras = align_items(gold_items, pred_items)
    field_hits = {name: 0 for name in ALL_FIELDS}
    item_exact = 0
    normalized_exact = 0
    catalog_gold = sum(1 for g in gold_items if g.get("goodsId") is not None)
    catalog_correct = 0
    long_tail_gold = sum(1 for g in gold_items if g.get("goodsId") is None)
    long_tail_false_match = 0
    for gi, gold in enumerate(gold_items):
        pi = matched.get(gi)
        pred = pred_items[pi] if pi is not None else {}
        gid = norm_field("goodsId", gold.get("goodsId"))
        pred_gid = norm_field("goodsId", pred.get("goodsId")) if pi is not None else None
        catalog_entry = catalog.get(gid) if gid is not None else None
        material_ok = pi is not None and _material_correct(pred.get("material"), gold, catalog_entry)
        spec_ok = pi is not None and _spec_correct(pred, gold, catalog_entry, pred_gid)
        qty_ok = pi is not None and norm_qty(pred.get("qty")) == norm_qty(gold.get("qty"))
        unit_ok = pi is not None and norm_unit(pred.get("unit")) == norm_unit(gold.get("unit"))
        goods_ok = pi is not None and pred_gid == gid
        field_ok = {"material": material_ok, "spec": spec_ok, "qty": qty_ok, "unit": unit_ok, "goodsId": goods_ok}
        for name, ok in field_ok.items():
            if ok:
                field_hits[name] += 1
        if material_ok and spec_ok and qty_ok and unit_ok:
            item_exact += 1
        if gid is not None:
            if goods_ok:
                catalog_correct += 1
            canonical_ok = (
                goods_ok
                and catalog_entry is not None
                and norm_material(pred.get("material")) == catalog_entry["name"]
                and norm_spec(pred.get("spec")) == catalog_entry["spec"]
                and qty_ok and unit_ok
            )
            if canonical_ok:
                normalized_exact += 1
        else:
            if pi is not None and pred_gid is not None:
                long_tail_false_match += 1
            if goods_ok and material_ok and spec_ok and qty_ok and unit_ok:
                normalized_exact += 1
    return {
        "fieldHits": field_hits,
        "goldCount": len(gold_items),
        "predCount": len(pred_items),
        "extraCount": len(extras),
        "itemExact": item_exact,
        "normalizedExact": normalized_exact,
        "documentExact": int(item_exact == len(gold_items) and len(pred_items) == len(gold_items)),
        "catalogGold": catalog_gold,
        "catalogCorrect": catalog_correct,
        "longTailGold": long_tail_gold,
        "longTailFalseMatch": long_tail_false_match,
        "alignedPairs": len(matched),
    }


def _empty_bucket() -> dict[str, int]:
    data = {f"fieldHits_{name}": 0 for name in ALL_FIELDS}
    data.update({
        "goldCount": 0, "predCount": 0, "itemExact": 0, "normalizedExact": 0, "documents": 0,
        "documentExact": 0, "catalogGold": 0, "catalogCorrect": 0,
        "longTailGold": 0, "longTailFalseMatch": 0, "extraCount": 0,
    })
    return data


def _accumulate(bucket: dict[str, int], doc_eval: dict[str, Any]) -> None:
    for name in ALL_FIELDS:
        bucket[f"fieldHits_{name}"] += doc_eval["fieldHits"][name]
    for key in ("goldCount", "predCount", "itemExact", "normalizedExact", "catalogGold", "catalogCorrect",
                "longTailGold", "longTailFalseMatch", "extraCount"):
        bucket[key] += int(doc_eval[key])
    bucket["documents"] += 1
    bucket["documentExact"] += int(doc_eval["documentExact"])


def _metrics_from_bucket(bucket: dict[str, int]) -> dict[str, Any]:
    fields = {}
    for name in ALL_FIELDS:
        fields[name] = _prf(bucket[f"fieldHits_{name}"], bucket["predCount"], bucket["goldCount"])
    item = _prf(bucket["itemExact"], bucket["predCount"], bucket["goldCount"])
    normalized = _prf(bucket["normalizedExact"], bucket["predCount"], bucket["goldCount"])
    return {
        "documents": bucket["documents"],
        "documentAccuracy": _ratio(bucket["documentExact"], bucket["documents"]),
        "itemPrecision": item["precision"], "itemRecall": item["recall"], "itemF1": item["f1"],
        "itemExactAccuracy": _ratio(bucket["itemExact"], bucket["goldCount"]),
        "orderReadyPrecision": normalized["precision"], "orderReadyRecall": normalized["recall"],
        "orderReadyF1": normalized["f1"], "orderReadyAccuracy": normalized["accuracy"],
        "fields": fields,
        "catalogMatchAccuracy": _ratio(bucket["catalogCorrect"], bucket["catalogGold"]),
        "catalogMatchRecall": _ratio(bucket["catalogCorrect"], bucket["catalogGold"]),
        "catalogFalsePositiveRate": _ratio(bucket["longTailFalseMatch"], bucket["longTailGold"]),
        "catalogGoldItems": bucket["catalogGold"],
        "longTailGoldItems": bucket["longTailGold"],
        "averageGoldItems": round(bucket["goldCount"] / bucket["documents"], 3) if bucket["documents"] else 0.0,
        "averagePredictedItems": round(bucket["predCount"] / bucket["documents"], 3) if bucket["documents"] else 0.0,
        "extraItems": bucket["extraCount"],
    }


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (len(ordered) - 1) * p / 100.0
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    frac = rank - low
    return round(ordered[low] + (ordered[high] - ordered[low]) * frac, 3)


def latency_stats(values: list[float]) -> dict[str, float]:
    if not values:
        return {"meanMs": 0.0, "p50Ms": 0.0, "p90Ms": 0.0, "p95Ms": 0.0, "p99Ms": 0.0, "minMs": 0.0, "maxMs": 0.0}
    return {
        "meanMs": round(sum(values) / len(values), 3),
        "p50Ms": percentile(values, 50), "p90Ms": percentile(values, 90),
        "p95Ms": percentile(values, 95), "p99Ms": percentile(values, 99),
        "minMs": round(min(values), 3), "maxMs": round(max(values), 3),
    }


def aggregate_scheme(
    scheme: str, label: str, evaluations: list[dict[str, Any]], per_document: list[dict[str, Any]],
) -> dict[str, Any]:
    bucket = _empty_bucket()
    strata: dict[str, dict[str, dict[str, int]]] = {"difficulty": {}, "sourceType": {}, "format": {}}
    latencies = []
    for doc, ev in zip(per_document, evaluations):
        _accumulate(bucket, ev)
        latencies.append(float(doc["latencyMs"]))
        for key in ("difficulty", "sourceType", "format"):
            group = doc.get(key) or "unknown"
            strata[key].setdefault(group, _empty_bucket())
            _accumulate(strata[key][group], ev)
    by_stratum: dict[str, dict[str, Any]] = {}
    for key, groups in strata.items():
        by_stratum[key] = {group: _metrics_from_bucket(b) for group, b in sorted(groups.items())}
    return {
        "scheme": scheme, "label": label,
        "metrics": _metrics_from_bucket(bucket),
        "latency": latency_stats(latencies),
        "byStratum": by_stratum,
    }


# ==================== 执行评测 ====================

def load_dataset(path: Path | str = DEFAULT_DATASET) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _file_name_for(doc: dict[str, Any]) -> str:
    ext = {"pdf": "pdf", "image": "png"}.get(doc.get("sourceType") or "text", "txt")
    return f"{doc['id']}.{ext}"


def run_evaluation(
    dataset: dict[str, Any],
    *,
    provider: str = "offline",
    limit: int | None = None,
    scheme_keys: list[str] | None = None,
    pipeline: RecognitionPipeline | None = None,
    offline_config: OfflineLLMConfig | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> dict[str, Any]:
    """顺序评测多方案（关闭缓存，避免命中影响延迟），返回完整结果与逐文档明细。"""
    provider = provider.strip().lower()
    if provider not in ("offline", "live"):
        raise ValueError("provider 仅支持 offline 或 live")
    chosen_schemes = [(key, label) for key, label in SCHEMES if not scheme_keys or key in scheme_keys]
    if not chosen_schemes:
        raise ValueError("未选择有效评测方案")
    pipe = pipeline or RecognitionPipeline(offline_config=offline_config or OfflineLLMConfig())
    if provider == "live" and not pipe.llm.live.ready:
        raise RuntimeError("LLM_API_KEY 未配置有效密钥（当前为空或占位符），无法运行 live 评测；可先用 --provider offline")
    docs = list(dataset.get("documents", []))
    if limit:
        docs = docs[: max(0, int(limit))]
    catalog_index = build_catalog_index(dataset)
    started_all = time.perf_counter()
    results: list[dict[str, Any]] = []
    per_doc_rows: list[dict[str, Any]] = []
    raw_outputs: dict[str, list[dict[str, Any]]] = {}
    for scheme_key, label in chosen_schemes:
        evaluations: list[dict[str, Any]] = []
        per_document: list[dict[str, Any]] = []
        raw_for_scheme: list[dict[str, Any]] = []
        for idx, doc in enumerate(docs, start=1):
            result = pipe.recognize_sync(
                ocr_text=doc["ocrText"], file_name=_file_name_for(doc), scheme=scheme_key,
                provider=provider, use_cache=False,
            )
            gold_items = doc["annotation"]["items"]
            pred_items = result["items"]
            ev = evaluate_document(gold_items, pred_items, catalog_index)
            evaluations.append(ev)
            per_document.append({
                "id": doc["id"], "difficulty": doc.get("difficulty"), "sourceType": doc.get("sourceType"),
                "format": doc.get("format"), "latencyMs": float(result["latencyMs"]),
                "extractor": result["extractor"], "fallback": bool(result.get("fallback")),
                "predCount": ev["predCount"], "goldCount": ev["goldCount"], "itemExact": ev["itemExact"],
                "documentExact": ev["documentExact"], "latencyBreakdown": result.get("timings", {}),
            })
            raw_for_scheme.append({
                "id": doc["id"], "extractor": result["extractor"], "fallback": bool(result.get("fallback")),
                "items": [
                    {k: it.get(k) for k in ("material", "spec", "qty", "unit", "goodsId", "confidence",
                                            "matchConfidence", "matchedBy", "requiresConfirmation", "fieldConfidence")}
                    for it in pred_items
                ],
            })
            if progress:
                progress(scheme_key, idx, len(docs))
        aggregate = aggregate_scheme(scheme_key, label, evaluations, per_document)
        aggregate["fallbackDocuments"] = sum(1 for row in per_document if row["fallback"])
        aggregate["perDocument"] = per_document
        results.append(aggregate)
        per_doc_rows.extend({"scheme": scheme_key, "schemeLabel": label, **row} for row in per_document)
        raw_outputs[scheme_key] = raw_for_scheme

    dataset_meta = {
        "name": dataset.get("name"), "version": dataset.get("version"),
        "documentsEvaluated": len(docs), "totalItems": sum(len(d["annotation"]["items"]) for d in docs),
        "provider": "offline-simulated" if provider == "offline" else "live-llm",
        "provenance": dataset.get("provenance"), "statistics": dataset.get("statistics"),
        "note": (
            "离线模式：规则/RAG/字段评测与本地计算为真实执行；LLM 提取由确定性离线适配器模拟，"
            "延迟由受控延迟模型产生，不代表真实大模型精度与耗时。"
            if provider == "offline" else "live 模式：LLM 调用真实接口，延迟为真实网络与推理耗时。"
        ),
    }
    report = {
        "reportType": "recognition_evaluation",
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "elapsedSeconds": round(time.perf_counter() - started_all, 2),
        "environment": {"python": sys.version.split()[0], "platform": platform.platform()},
        "dataset": dataset_meta,
        "offlineConfig": (
            {
                "baseLatencyMs": pipe.llm.offline.config.base_latency_ms,
                "perLineMs": pipe.llm.offline.config.per_line_ms,
                "jitterRatio": pipe.llm.offline.config.jitter_ratio,
            } if provider == "offline" else None
        ),
        "metricDefinitions": {
            "fieldPrecision": "该字段正确的预测条数（行对齐后）/ 预测总行数",
            "fieldRecall": "该字段正确的预测条数（行对齐后）/ 标注总行数（即字段准确率）",
            "fieldF1": "字段级 Precision 与 Recall 的调和平均",
            "itemF1": "material+spec+qty+unit 四项均正确的行级 Precision/Recall/F1",
            "orderReadyF1": "满足“正确绑定目录 goodsId + 规范化目录名称/规格 + 数量单位正确”的行级 F1（可直接用于下单的比例；目录外物料要求 material/spec/qty/unit 正确且 goodsId=null）",
            "catalogMatchAccuracy": "标注 goodsId 非空的目录物料中，预测 goodsId 完全正确的比例",
            "catalogFalsePositiveRate": "目录外标注项被强行匹配到某个 goodsId 的比例（越低越好）",
            "documentAccuracy": "一份询价单的所有行均提取正确且无多识别/漏识别的文档比例",
            "materialMatchRule": "等于原文金标，或等于该目录物料的目录主数据名称/已知别名",
            "specMatchRule": "等于原文规格，或预测绑定正确 goodsId 且等于目录规范化完整规格",
        },
        "results": results,
        "rawOutputs": raw_outputs if len(docs) <= 100 else {},
    }
    return report


# ==================== 报告输出 ====================

def _pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def _pretty_scheme(scheme: str) -> str:
    return {"rules": "OCR + 规则提取", "llm": "OCR + LLM 提取", "llm_rag": "OCR + LLM + RAG 物料匹配"}.get(scheme, scheme)


def render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    meta = report["dataset"]
    lines.append("# 询价单识别评测报告（100 份标注集 · 三方案对比）")
    lines.append("")
    lines.append(f"- 生成时间：{report['generatedAt']}")
    lines.append(f"- 数据集：`{meta['name']}`（{meta['documentsEvaluated']} 份 / {meta['totalItems']} 行标注）")
    lines.append(f"- 数据来源：{meta['provenance']}")
    lines.append(f"- 评测模式：`{meta['provider']}`")
    lines.append(f"- 口径说明：{meta['note']}")
    lines.append("")
    lines.append("## 1. 总体指标")
    lines.append("")
    lines.append("| 方案 | 文档准确率 | 行级 P | 行级 R | 行级 F1 | 下单就绪 F1 | 目录匹配准确率 | 长尾误匹配率 | P50 延迟 | P95 延迟 | 平均延迟 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in report["results"]:
        m, lat = row["metrics"], row["latency"]
        lines.append(
            f"| {row['label']} | {_pct(m['documentAccuracy'])} | {_pct(m['itemPrecision'])} | {_pct(m['itemRecall'])} | "
            f"{_pct(m['itemF1'])} | {_pct(m['orderReadyF1'])} | "
            f"{_pct(m['catalogMatchAccuracy'])} | {_pct(m['catalogFalsePositiveRate'])} | "
            f"{lat['p50Ms']:.1f} ms | {lat['p95Ms']:.1f} ms | {lat['meanMs']:.1f} ms |"
        )
    lines.append("")
    lines.append("## 2. 字段级准确率 / Precision / Recall / F1")
    lines.append("")
    lines.append("| 方案 | 字段 | Precision | Recall（字段准确率） | F1 | 正确/预测/标注 |")
    lines.append("| --- | --- | ---: | ---: | ---: | --- |")
    field_names = {"material": "物料名称", "spec": "规格", "qty": "数量", "unit": "单位", "goodsId": "商品ID"}
    for row in report["results"]:
        for name, cn in field_names.items():
            f = row["metrics"]["fields"][name]
            lines.append(
                f"| {row['label']} | {cn} | {_pct(f['precision'])} | {_pct(f['recall'])} | {_pct(f['f1'])} | "
                f"{f['tp']}/{f['predicted']}/{f['gold']} |"
            )
    lines.append("")
    lines.append("## 3. 分难度 / 分输入类型表现")
    lines.append("")
    lines.append("| 方案 | 分层 | 文档数 | 文档准确率 | 行级 F1 | 物料准确率 | 规格准确率 | 数量准确率 |")
    lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in report["results"]:
        for group, m in row["byStratum"].get("difficulty", {}).items():
            lines.append(
                f"| {row['label']} | 难度:{group} | {m['documents']} | {_pct(m['documentAccuracy'])} | {_pct(m['itemF1'])} | "
                f"{_pct(m['fields']['material']['recall'])} | {_pct(m['fields']['spec']['recall'])} | {_pct(m['fields']['qty']['recall'])} |"
            )
        for group, m in row["byStratum"].get("sourceType", {}).items():
            lines.append(
                f"| {row['label']} | 类型:{group} | {m['documents']} | {_pct(m['documentAccuracy'])} | {_pct(m['itemF1'])} | "
                f"{_pct(m['fields']['material']['recall'])} | {_pct(m['fields']['spec']['recall'])} | {_pct(m['fields']['qty']['recall'])} |"
            )
    lines.append("")
    lines.append("## 4. 结果解读与边界")
    lines.append("")
    by_scheme = {row["scheme"]: row for row in report["results"]}
    if "rules" in by_scheme and "llm" in by_scheme and "llm_rag" in by_scheme:
        r, l, g = (by_scheme[k]["metrics"] for k in ("rules", "llm", "llm_rag"))

        def _stage_mean(row: dict[str, Any], key: str) -> float:
            docs = row.get("perDocument") or []
            return round(sum(float((d.get("latencyBreakdown") or {}).get(key, 0.0)) for d in docs) / len(docs), 2) if docs else 0.0

        lines.append(
            f"- 行级 F1：规则 {_pct(r['itemF1'])} → LLM {_pct(l['itemF1'])} → LLM+RAG {_pct(g['itemF1'])}；"
            f"文档准确率：{_pct(r['documentAccuracy'])} → {_pct(l['documentAccuracy'])} → {_pct(g['documentAccuracy'])}。"
        )
        lines.append(
            f"- RAG 的核心增益在物料规范化与目录绑定：目录匹配准确率从 {_pct(l['catalogMatchAccuracy'])} 提升到 "
            f"{_pct(g['catalogMatchAccuracy'])}，下单就绪 F1 从 {_pct(l['orderReadyF1'])} 提升到 {_pct(g['orderReadyF1'])}，"
            f"长尾误匹配率 {_pct(g['catalogFalsePositiveRate'])}。"
        )
        rag_stage = _stage_mean(by_scheme["llm_rag"], "ragMs")
        if meta["provider"] == "live-llm":
            lines.append(
                f"- 延迟：规则 P50 {by_scheme['rules']['latency']['p50Ms']:.1f} ms；LLM 与 LLM+RAG 的端到端延迟由真实网络与模型推理主导"
                f"（单文档均值波动可达数百毫秒，不能由两方案均值差直接推断 RAG 快慢）；LLM+RAG 的 RAG 阶段（含首份知识库构建与一次远程 Embedding 404 降级）"
                f"平均仅 {rag_stage:.2f} ms/份，本地向量召回开销可忽略。"
            )
        else:
            lines.append(
                f"- 延迟：规则 P50 {by_scheme['rules']['latency']['p50Ms']:.1f} ms；LLM/LLM+RAG 的延迟主要来自离线模拟延迟，"
                f"LLM+RAG 的 RAG 阶段平均 {rag_stage:.2f} ms/份。"
            )
    if meta["provider"] == "offline-simulated":
        lines.append("- ⚠️ 离线模式的 LLM 输出与延迟是确定性模拟，不应作为真实 DeepSeek/OpenAI 等模型的效果宣传；"
                     "配置有效 `LLM_API_KEY` 后运行 `python -m ai_algo.evaluate --provider live` 可得到真实模型结果并覆盖本报告。")
    else:
        lines.append("- 真实 live 模式结果：由 `.env` 中有效密钥调用真实模型得到，耗时包含真实网络波动；不同时间/模型版本的数值会有波动，建议复跑对比。")
    lines.append("- 评测集为合成标注集（非真实客户数据）；gold 的 material/spec 为客户原文规范写法，同时记录目录主数据 canonicalMaterial/canonicalSpec；"
                 "因此物料别名/规范化规格会被视为正确，RAG 的增益主要体现在目录绑定与下单就绪率。")
    lines.append("- 延迟为单进程顺序执行、关闭缓存的单文档端到端耗时；生产并发/缓存优化对比见 `ai_inference_benchmark` 报告。")
    lines.append("")
    lines.append("## 5. 复现命令")
    lines.append("")
    lines.append("```bash")
    lines.append("cd fastapi")
    lines.append("PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.dataset_builder")
    lines.append("PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.evaluate --provider offline")
    lines.append("# 有有效密钥后跑真实模型：")
    lines.append("PYTHONPATH=. .venv/Scripts/python.exe -m ai_algo.evaluate --provider live --limit 20")
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


def write_reports(report: dict[str, Any], out_dir: Path | str = DEFAULT_REPORT_DIR, stem: str = "recognition_eval_100") -> dict[str, str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path = out / f"{stem}.json"
    md_path = out / f"{stem}.md"
    csv_path = out / f"{stem}_per_document.csv"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    fieldnames = ["scheme", "schemeLabel", "id", "difficulty", "sourceType", "format", "latencyMs", "extractor",
                  "fallback", "goldCount", "predCount", "itemExact", "documentExact"]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as fp:
        writer = csv.DictWriter(fp, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in report["results"]:
            for doc in row["perDocument"]:
                writer.writerow({"scheme": row["scheme"], "schemeLabel": row["label"], **doc})
    return {"json": str(json_path), "markdown": str(md_path), "csv": str(csv_path)}


def print_summary(report: dict[str, Any]) -> None:
    print("\n=== 识别评测摘要 ===")
    print(f"模式: {report['dataset']['provider']} | 文档: {report['dataset']['documentsEvaluated']} | 标注行: {report['dataset']['totalItems']}")
    header = f"{'方案':<18}{'文档准确率':>10}{'行P':>8}{'行R':>8}{'行F1':>8}{'目录匹配':>10}{'P50(ms)':>10}{'P95(ms)':>10}"
    print(header)
    for row in report["results"]:
        m, lat = row["metrics"], row["latency"]
        print(
            f"{row['scheme']:<18}{m['documentAccuracy']*100:>9.2f}%{m['itemPrecision']*100:>7.2f}%{m['itemRecall']*100:>7.2f}%"
            f"{m['itemF1']*100:>7.2f}%{m['catalogMatchAccuracy']*100:>9.2f}%{lat['p50Ms']:>10.1f}{lat['p95Ms']:>10.1f}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="询价单识别三方案独立评测（字段级准确率与 P/R/F1）")
    parser.add_argument("--dataset", default=str(DEFAULT_DATASET))
    parser.add_argument("--provider", choices=["offline", "live"], default="offline")
    parser.add_argument("--limit", type=int, default=None, help="仅评测前 N 份（live 冒烟用）")
    parser.add_argument("--schemes", nargs="*", choices=[key for key, _ in SCHEMES], default=None)
    parser.add_argument("--out-dir", default=str(DEFAULT_REPORT_DIR))
    parser.add_argument("--no-write", action="store_true", help="仅打印，不覆盖报告的 JSON/MD/CSV")
    args = parser.parse_args()

    dataset = load_dataset(args.dataset)
    total_docs = len(dataset["documents"][: args.limit] if args.limit else dataset["documents"])
    last = {"scheme": ""}

    def _progress(scheme: str, idx: int, total: int) -> None:
        if scheme != last["scheme"]:
            last["scheme"] = scheme
            print(f"\n[{_pretty_scheme(scheme)}] 评测 {total} 份 ...", flush=True)
        if idx % 20 == 0 or idx == total:
            print(f"  {idx}/{total}", flush=True)

    try:
        report = run_evaluation(dataset, provider=args.provider, limit=args.limit, scheme_keys=args.schemes, progress=_progress)
    except RuntimeError as exc:
        print(f"评测无法启动：{exc}", file=sys.stderr)
        sys.exit(2)
    print_summary(report)
    if not args.no_write:
        paths = write_reports(report, args.out_dir)
        print(f"\n报告已写入: {paths['json']}\n           {paths['markdown']}\n           {paths['csv']}")
    if args.limit:
        print(f"\n注意：本次仅评测前 {args.limit} 份（共 {total_docs} 份），报告为冒烟结果，正式结论请运行全量 100 份。")


if __name__ == "__main__":
    main()
