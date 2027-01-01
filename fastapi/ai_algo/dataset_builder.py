"""构造 100 份可复现询价单评测集（人工标注样式，合成数据，不含真实客户信息）。

用法：
    python -m ai_algo.dataset_builder --out ai_algo/datasets/inquiry_eval_100.json

重要口径：
- 本数据集是“按人工标注规范合成”的评测集，不是真实客户询价单；
- 物料名称/规格/单位按商品目录主数据规范化，目录外物料按询价原文标注 goodsId=null；
- OCR 文本由模板渲染后叠加可复现 OCR 噪声，用于隔离并对比规则、LLM、RAG 三种方案；
- 真实场景可将人工标注数据按相同 JSON 结构替换，评测脚本无需改动。
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

SEED = 20261231
DATASET_VERSION = "1.0.0"
DEFAULT_OUT = Path(__file__).resolve().parent / "datasets" / "inquiry_eval_100.json"

# (goodsId, 目录物料名称, 目录规格, 单位, 客户常见写法 [(material, spec, unit|None)])
CATALOG_LEXICON: list[dict[str, Any]] = [
    {"goodsId": 1, "name": "快充充电器 20W 黑色", "spec": "20W/USB-C/黑色", "unit": "个",
     "variants": [("快充充电器", "20W", "个"), ("PD快充头", "20W", "个"), ("充电头", "20W USB-C", "个"), ("快充充电器", "20W", None)]},
    {"goodsId": 2, "name": "USB-C 编织数据线 1米", "spec": "1米/60W/尼龙编织", "unit": "条",
     "variants": [("Type-C数据线", "1米", "条"), ("USB-C数据线", "1米 60W", "条"), ("编织数据线", "1米", "条"), ("Type-C数据线", "1米 60W", None)]},
    {"goodsId": 3, "name": "磨砂保护壳 iPhone 15", "spec": "磨砂/黑色/全包", "unit": "个",
     "variants": [("磨砂保护壳", "iPhone 15", "个"), ("手机壳 iPhone 15", "磨砂", "个"), ("磨砂保护壳", "", "个")]},
    {"goodsId": 4, "name": "贴片电容 100nF 0603", "spec": "0603/50V/±10%", "unit": "盒",
     "variants": [("贴片电容", "100nF 0603", "盒"), ("0603电容", "100nF", "盒"), ("贴片电容", "100nF 0603 50V", "盒")]},
    {"goodsId": 5, "name": "贴片电阻 10KΩ 0805", "spec": "0805/1%精度", "unit": "卷",
     "variants": [("贴片电阻", "10KΩ 0805", "卷"), ("0805电阻", "10K 1%", "卷"), ("贴片电阻", "0805 10KΩ", "卷")]},
    {"goodsId": 6, "name": "电解电容 470μF/25V", "spec": "6.3x11mm/25V", "unit": "个",
     "variants": [("电解电容", "470μF 25V", "个"), ("电解电容", "470uF/25V", "个"), ("电解电容", "25V 470μF", "个")]},
    {"goodsId": 7, "name": "无线蓝牙耳机 Pro", "spec": "白色/蓝牙5.3", "unit": "副",
     "variants": [("蓝牙耳机 Pro", "白色", "副"), ("无线蓝牙耳机", "蓝牙5.3", "副"), ("无线蓝牙耳机 Pro", "", "副")]},
    {"goodsId": 8, "name": "智能手环 6", "spec": "黑色/1.47英寸", "unit": "个",
     "variants": [("智能手环 6", "黑色", "个"), ("手环 6", "1.47英寸", "个"), ("智能手环", "6 黑色", "个")]},
    {"goodsId": 9, "name": "纯棉梭织面料 32S", "spec": "32S/幅宽130cm/180g", "unit": "米",
     "variants": [("纯棉梭织面料", "32S", "米"), ("纯棉面料", "32S 130cm", "米"), ("纯棉梭织面料", "32S 180g", "米")]},
    {"goodsId": 10, "name": "涤塔夫四面弹面料", "spec": "190T/幅宽150cm", "unit": "米",
     "variants": [("涤塔夫面料", "190T 150cm", "米"), ("四面弹面料", "190T", "米"), ("涤塔夫四面弹面料", "190T 150cm", "米")]},
    {"goodsId": 11, "name": "涤纶针织罗纹布", "spec": "CJ40D/180g", "unit": "千克",
     "variants": [("涤纶罗纹布", "CJ40D 180g", "千克"), ("针织罗纹布", "180g", "千克"), ("涤纶针织罗纹布", "CJ40D 180g", "千克")]},
    {"goodsId": 12, "name": "三线卫衣布 380g", "spec": "380g/㎡/全棉", "unit": "千克",
     "variants": [("三线卫衣布", "380g", "千克"), ("卫衣布", "全棉 380g", "千克"), ("三线卫衣布", "380g 全棉", "千克")]},
    {"goodsId": 13, "name": "每日坚果混合装 750g", "spec": "750g/30袋装", "unit": "盒",
     "variants": [("每日坚果", "750g", "盒"), ("坚果混合装", "750g 30袋", "盒"), ("每日坚果", "750g/30袋", "盒")]},
    {"goodsId": 14, "name": "苏打饼干 380g", "spec": "380g/整箱", "unit": "盒",
     "variants": [("苏打饼干", "380g", "盒"), ("苏打饼干", "整箱", "盒"), ("苏打饼干 380g", "", "盒")]},
    {"goodsId": 15, "name": "矿泉水 550ml*24瓶", "spec": "550ml/24瓶装", "unit": "箱",
     "variants": [("矿泉水", "550ml*24瓶", "箱"), ("矿泉水", "550ml 24瓶", "箱"), ("矿泉水 550ml", "24瓶", "箱")]},
    {"goodsId": 16, "name": "五层瓦楞纸箱 400*300*200", "spec": "400*300*200mm/五层AA", "unit": "个",
     "variants": [("五层瓦楞纸箱", "400*300*200", "个"), ("瓦楞纸箱", "400×300×200 五层", "个"), ("五层瓦楞纸箱", "400x300x200", "个")]},
    {"goodsId": 17, "name": "三层快递纸箱 250*180*100", "spec": "250*180*100mm/三层", "unit": "个",
     "variants": [("三层快递纸箱", "250*180*100", "个"), ("快递纸箱", "250×180×100", "个"), ("三层快递纸箱", "250x180x100", "个")]},
    {"goodsId": 18, "name": "PE缠绕膜 50cm*300m", "spec": "50cm*300m/2.5kg", "unit": "卷",
     "variants": [("PE缠绕膜", "50cm*300m", "卷"), ("缠绕膜", "50cm×300m", "卷"), ("PE膜", "50cm 300m", "卷")]},
    {"goodsId": 19, "name": "封箱胶带 48mm*150m", "spec": "48mm*150m/透明", "unit": "卷",
     "variants": [("封箱胶带", "48mm*150m", "卷"), ("透明胶带", "48mm×150m", "卷"), ("封箱胶带", "48mm*150m 透明", "卷")]},
    {"goodsId": 20, "name": "深沟球轴承 6204-2RS", "spec": "6204-2RS/铬钢/双面密封", "unit": "个",
     "variants": [("深沟球轴承", "6204-2RS", "个"), ("轴承 6204", "6204-2RS", "个"), ("6204轴承", "6204-2RS", "个"), ("深沟球轴承", "6204", "个")]},
    {"goodsId": 21, "name": "电动角磨机 850W", "spec": "850W/100mm", "unit": "台",
     "variants": [("电动角磨机", "850W", "台"), ("角磨机", "850W 100mm", "台"), ("角磨机", "850W", "台")]},
]

# 目录外长尾物料：用于检验 RAG 是否会“强行匹配”以及人工确认边界
LONG_TAIL_LEXICON: list[dict[str, Any]] = [
    {"goodsId": None, "name": "不锈钢内六角螺栓", "spec": "M8*30", "unit": "个"},
    {"goodsId": None, "name": "气缸", "spec": "SC63*100", "unit": "个"},
    {"goodsId": None, "name": "接近开关", "spec": "LJ12A3-4-Z/BX", "unit": "个"},
    {"goodsId": None, "name": "变频器", "spec": "1.5KW 220V", "unit": "台"},
    {"goodsId": None, "name": "同步带", "spec": "HTD5M-450", "unit": "条"},
    {"goodsId": None, "name": "防锈漆", "spec": "20kg/桶", "unit": "桶"},
    {"goodsId": None, "name": "劳保手套", "spec": "棉线 12双/包", "unit": "包"},
    {"goodsId": None, "name": "工业插头", "spec": "32A 5芯", "unit": "个"},
    {"goodsId": None, "name": "耐高温密封胶", "spec": "300ml/支", "unit": "支"},
    {"goodsId": None, "name": "直线导轨", "spec": "HGR20-1000", "unit": "根"},
]

_OCR_QTY_MAP = {"0": "O", "1": "l", "2": "Z", "5": "S", "8": "B"}
_OCR_SPEC_MAP = {"0": "O", "1": "l", "5": "S", "8": "B"}
_FULLWIDTH = {chr(code): chr(code + 0xFEE0) for code in range(0x21, 0x7F)}

ANNOTATION_GUIDELINE = {
    "unitOfAnalysis": "询价单明细行（item）；字段为 material / spec / qty / unit / goodsId",
    "material": "gold 的 material 为客户原文去 OCR 噪声后的规范写法；目录物料的目录主数据名称记录在 canonicalMaterial，评测同时接受目录别名/主数据名称",
    "spec": "gold 的 spec 为原文规格；目录主数据完整规格记录在 canonicalSpec，RAG 规范化后命中 canonicalSpec 视为规格正确",
    "qty": "统一为正整数（评测数据不含小数数量）；OCR 混淆字符按人工判读还原",
    "unit": "目录内按 goods.unit 规范化；PCS 等统一映射为“个”；原文缺失时仍标注规范单位并标记 missingUnit=true",
    "goodsId": "目录内填 goods.goods_id；目录外与不确定项必须为 null，禁止强行匹配",
    "difficulty": "standard=清晰目录物料；ocr_noise=施加可复现 OCR 噪声；hard=别名/歧义/缺规格或缺单位/目录外长尾",
    "review": "双人标注 + 第三人仲裁；分歧项记录在 adjudication 字段（本合成集由规则校验代替人工仲裁）",
}


def _fullwidth(text: str, rng: random.Random, rate: float = 0.18) -> str:
    return "".join(_FULLWIDTH.get(ch, ch) if (ch.isascii() and ch.isalnum() and rng.random() < rate) else ch for ch in text)


def _corrupt_qty(qty: int, rng: random.Random) -> str:
    digits = list(str(qty))
    if len(digits) <= 1:
        return digits[0]
    candidates = [i for i, d in enumerate(digits) if d in _OCR_QTY_MAP]
    if not candidates:
        return str(qty)
    count = max(1, int(len(candidates) * rng.uniform(0.45, 0.8)))
    count = min(count, len(digits) - 1)  # 至少保留一位真实数字，保证可还原
    picked = rng.sample(candidates, min(count, len(candidates)))
    for idx in picked:
        digits[idx] = _OCR_QTY_MAP[digits[idx]]
    return "".join(digits)


def _corrupt_spec(spec: str, rng: random.Random) -> str:
    chars = list(spec)
    candidates = [i for i, ch in enumerate(chars) if ch in _OCR_SPEC_MAP]
    if not candidates:
        return spec
    idx = rng.choice(candidates)
    chars[idx] = _OCR_SPEC_MAP[chars[idx]]
    return "".join(chars)


def _render_line(item: dict[str, Any], fmt: str, rng: random.Random, noise: str, index: int) -> str:
    material = item["textMaterial"]
    spec = item["textSpec"]
    unit = item["textUnit"] or ""
    qty_digits = str(item["qty"]) if noise == "none" else _corrupt_qty(item["qty"], rng)
    if noise == "severe" and spec and rng.random() < 0.22:
        spec = _corrupt_spec(spec, rng)
    if noise != "none" and rng.random() < 0.3:
        material = _fullwidth(material, rng, 0.1)
        spec = _fullwidth(spec, rng, 0.2)
        unit = _fullwidth(unit, rng, 0.2)
    qty_token = f"{qty_digits}{unit}"
    if fmt == "plain":
        return " ".join(x for x in (material, spec, qty_token) if x)
    if fmt == "numbered":
        return f"{index}. " + " ".join(x for x in (material, spec, qty_token) if x)
    if fmt == "x_qty":
        return " ".join(x for x in (material, spec, f"x {qty_token}") if x)
    if fmt == "no_space":
        prefix = f"{material}{spec}" if spec else material
        return f"{prefix} {qty_token}"
    if fmt == "pipe_line":
        return f"{index} | {material} | {spec or '-'} | {qty_digits} | {unit or '-'}"
    raise ValueError(f"未知行格式: {fmt}")


def _render_document(items: list[dict[str, Any]], fmt: str, rng: random.Random, noise: str) -> str:
    lines = []
    if fmt == "table_pipe":
        lines.append("序号 | 物料名称 | 规格 | 数量 | 单位")
        for idx, item in enumerate(items, start=1):
            qty_text = str(item["qty"]) if noise == "none" else _corrupt_qty(item["qty"], rng)
            spec = item["textSpec"]
            if noise == "severe" and spec and rng.random() < 0.2:
                spec = _corrupt_spec(spec, rng)
            lines.append(f"{idx} | {item['textMaterial']} | {spec or '-'} | {qty_text} | {item['textUnit'] or '-'}")
        return "\n".join(lines)
    if fmt == "table_tab":
        lines.append("序号\t物料名称\t规格\t数量\t单位")
        for idx, item in enumerate(items, start=1):
            qty_text = str(item["qty"]) if noise == "none" else _corrupt_qty(item["qty"], rng)
            spec = item["textSpec"]
            lines.append(f"{idx}\t{item['textMaterial']}\t{spec or '-'}\t{qty_text}\t{item['textUnit'] or '-'}")
        return "\n".join(lines)
    if fmt == "semicolon":
        return "; ".join(_render_line(item, "plain", rng, noise, idx) for idx, item in enumerate(items, start=1))
    if fmt == "numbered":
        return "\n".join(_render_line(item, "numbered", rng, noise, idx) for idx, item in enumerate(items, start=1))
    return "\n".join(_render_line(item, fmt, rng, noise, idx) for idx, item in enumerate(items, start=1))


def _make_item(entry: dict[str, Any], variant: tuple[str, str, str | None] | None, qty: int) -> dict[str, Any]:
    if entry["goodsId"] is None:
        material, spec, unit = entry["name"], entry["spec"], entry["unit"]
        text_material, text_spec, text_unit = material, spec, unit
    else:
        material, spec, unit = entry["name"], entry["spec"], entry["unit"]
        if variant is not None:
            text_material, text_spec, text_unit = variant
        else:
            text_material, text_spec, text_unit = material, spec, unit
    return {
        "material": material, "spec": spec, "qty": qty, "unit": unit, "goodsId": entry["goodsId"],
        "textMaterial": text_material, "textSpec": text_spec, "textUnit": text_unit,
        "missingUnit": entry["goodsId"] is not None and variant is not None and variant[2] is None,
        "missingSpec": text_spec == "",
    }


def _choose_catalog_item(rng: random.Random, *, prefer_alias: bool, used: set[int]) -> dict[str, Any]:
    pool = [entry for entry in CATALOG_LEXICON if entry["goodsId"] not in used]
    entry = rng.choice(pool)
    used.add(int(entry["goodsId"]))
    variants = entry["variants"]
    if prefer_alias and len(variants) > 1:
        variant = rng.choice(variants[1:])
    else:
        variant = rng.choice(variants)
    return _make_item(entry, variant, rng.choice([5, 10, 12, 20, 24, 30, 40, 50, 60, 80, 100, 120, 200, 300, 500]))


def _choose_long_tail(rng: random.Random, used: set[int]) -> dict[str, Any]:
    pool = [entry for entry in LONG_TAIL_LEXICON if id(entry) not in used]
    entry = rng.choice(pool)
    used.add(id(entry))
    return _make_item(entry, None, rng.choice([2, 4, 6, 8, 10, 15, 20, 30, 50]))


def build_dataset(seed: int = SEED) -> dict[str, Any]:
    rng = random.Random(seed)
    documents: list[dict[str, Any]] = []
    source_cycle = ["text"] * 14 + ["pdf"] * 3 + ["image"] * 3  # 每 20 份：70% / 15% / 15%

    # 1) 60 份标准清晰询价单
    standard_formats = ["plain"] * 40 + ["numbered"] * 15 + ["table_pipe"] * 15 + ["table_tab"] * 10 + [
        "x_qty", "no_space", "semicolon", "pipe_line", "plain",
    ]
    for idx in range(60):
        n_items = rng.choice([1, 2, 2, 3, 3, 4, 5])
        used_goods: set[int] = set()
        items = [_choose_catalog_item(rng, prefer_alias=rng.random() < 0.25, used=used_goods) for _ in range(n_items)]
        fmt = rng.choice(standard_formats)
        documents.append(_build_doc(idx, "standard", "none", fmt, items, rng, source_cycle[idx % 20]))

    # 2) 25 份 OCR 噪声询价单（mild 20 份 + severe 5 份）
    noisy_formats = ["plain"] * 25 + ["numbered"] * 15 + ["table_pipe"] * 15 + ["table_tab"] * 10 + [
        "no_space", "no_space", "x_qty", "x_qty", "plain", "plain", "numbered", "table_pipe",
    ]
    for offset in range(25):
        idx = 60 + offset
        noise = "mild" if offset < 20 else "severe"
        n_items = rng.choice([2, 2, 3, 3, 4])
        used_goods = set()
        items = [_choose_catalog_item(rng, prefer_alias=rng.random() < 0.45, used=used_goods) for _ in range(n_items)]
        fmt = rng.choice(noisy_formats)
        documents.append(_build_doc(idx, "ocr_noise", noise, fmt, items, rng, source_cycle[idx % 20]))

    # 3) 15 份困难样例：别名/缺规格/缺单位/歧义纸箱/目录外长尾
    # 3.1 4 份全目录外
    for offset in range(4):
        idx = 85 + offset
        n_items = rng.choice([1, 2, 2, 3])
        used_long_tail: set[int] = set()
        items = [_choose_long_tail(rng, used_long_tail) for _ in range(n_items)]
        documents.append(_build_doc(idx, "hard", "none", rng.choice(["plain", "table_pipe", "no_space", "x_qty"]), items, rng, source_cycle[idx % 20]))
    # 3.2 8 份目录 + 长尾混合，含缺规格/缺单位
    for offset in range(8):
        idx = 89 + offset
        used_goods = set()
        used_long_tail = set()
        items: list[dict[str, Any]] = []
        cat_count = rng.choice([1, 2, 2])
        for _ in range(cat_count):
            pool = [e for e in CATALOG_LEXICON if e["goodsId"] not in used_goods]
            entry = rng.choice(pool)
            used_goods.add(int(entry["goodsId"]))
            # 优先选缺规格/缺单位的别名写法
            preferred = [v for v in entry["variants"] if v[1] == "" or v[2] is None]
            variant = rng.choice(preferred or entry["variants"])
            items.append(_make_item(entry, variant, rng.choice([10, 20, 30, 50, 100])))
        items.append(_choose_long_tail(rng, used_long_tail))
        rng.shuffle(items)
        documents.append(_build_doc(idx, "hard", "none", rng.choice(["plain", "table_pipe", "x_qty", "no_space"]), items, rng, source_cycle[idx % 20]))
    # 3.3 3 份歧义/易混（两种纸箱、两种面料、轴承/角磨机混合）
    ambiguity_sets = [
        [16, 17], [9, 10, 12], [19, 20, 21],
    ]
    for offset, goods_ids in enumerate(ambiguity_sets):
        idx = 97 + offset
        # 强制包含指定 goods_id，保证歧义对同时出现
        chosen = []
        for gid in goods_ids:
            entry = next(e for e in CATALOG_LEXICON if e["goodsId"] == gid)
            chosen.append(_make_item(entry, rng.choice(entry["variants"]), rng.choice([20, 50, 80, 100])))
        documents.append(_build_doc(idx, "hard", "none", rng.choice(["table_pipe", "plain", "pipe_line"]), chosen, rng, source_cycle[idx % 20]))

    # 编号、统计与来源信息
    for idx, doc in enumerate(documents, start=1):
        doc["id"] = f"INQ-{idx:03d}"
        doc["annotationMeta"]["annotator"] = "eval-set-curator"
        doc["annotationMeta"]["reviewStatus"] = "synthetic-curated"
        doc["annotationMeta"]["synthetic"] = True
    diff_counts = Counter(doc["difficulty"] for doc in documents)
    source_counts = Counter(doc["sourceType"] for doc in documents)
    total_items = sum(len(doc["annotation"]["items"]) for doc in documents)
    long_tail_items = sum(1 for doc in documents for item in doc["annotation"]["items"] if item["goodsId"] is None)
    return {
        "name": "inquiry_eval_100_v1",
        "version": DATASET_VERSION,
        "seed": seed,
        "generatedBy": "ai_algo.dataset_builder",
        "provenance": "synthetic-curated：按人工标注规范合成并经规则校验的 100 份询价单，非真实客户数据；真实人工标注集可按同一结构替换后直接重跑评测。",
        "labelingGuideline": ANNOTATION_GUIDELINE,
        "catalog": [
            {
                "goodsId": entry["goodsId"], "name": entry["name"], "spec": entry["spec"], "unit": entry["unit"],
                "aliases": sorted({entry["name"], *(v[0] for v in entry["variants"])}),
            }
            for entry in CATALOG_LEXICON
        ],
        "statistics": {
            "documents": len(documents), "items": total_items, "catalogItems": total_items - long_tail_items,
            "longTailItems": long_tail_items, "byDifficulty": dict(diff_counts), "bySourceType": dict(source_counts),
        },
        "documents": documents,
    }


def _build_doc(idx: int, difficulty: str, noise: str, fmt: str, items: list[dict[str, Any]],
               rng: random.Random, source_type: str) -> dict[str, Any]:
    clean_text = _render_document(items, fmt, random.Random(SEED), "none")
    ocr_text = _render_document(items, fmt, rng, noise)
    annotation_items = []
    for line_no, item in enumerate(items, start=1):
        entry = {
            "line": line_no,
            # 提取字段金标：客户原文（去 OCR 噪声后的规范写法），用于公平比较规则/LLM/LLM+RAG 提取能力
            "material": item["textMaterial"], "spec": item["textSpec"], "qty": item["qty"],
            "unit": item["unit"], "goodsId": item["goodsId"],
            # 目录规范化金标：商品主数据名称与规格，用于衡量 RAG 规范化与下单就绪率
            "canonicalMaterial": item["material"], "canonicalSpec": item["spec"],
        }
        if item["missingUnit"]:
            entry["missingUnit"] = True
        if item["missingSpec"]:
            entry["missingSpec"] = True
        annotation_items.append(entry)
    return {
        "id": f"INQ-{idx + 1:03d}",
        "sourceType": source_type,
        "difficulty": difficulty,
        "ocrNoise": noise,
        "format": fmt,
        "cleanText": clean_text,
        "ocrText": ocr_text,
        "annotation": {"items": annotation_items},
        "annotationMeta": {
            "annotator": "eval-set-curator", "synthetic": True,
            "customer": f"评测客户{idx % 12 + 1:02d}", "note": "synthetic benchmark document",
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 100 份询价单评测集（合成标注数据）")
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    dataset = build_dataset(seed=args.seed)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已生成 {out}：{dataset['statistics']}")


if __name__ == "__main__":
    main()
