"""结构化提取器：离线规则提取 + 大模型 JSON 提取（live / 离线适配器）。

三种方案共用同一数据契约：每条明细包含 material / spec / qty / unit / rawText /
confidence / fieldConfidence。LLM 提取支持稳健 JSON 解析、超时与指数退避重试；
未配置有效密钥或调用失败时由流水线回退到规则提取，并在结果中标注回退来源。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

import httpx

from agent.document_parser import DocumentParseError, regex_extract
from core.config import settings
from ai_algo.resilience import RetryPolicy, RetryStats, RetryableError, retry_async

_UNITS = (
    "千克", "公斤", "毫米", "厘米", "平方米", "立方米", "个", "件", "套", "台", "卷", "箱",
    "盒", "米", "条", "包", "袋", "瓶", "副", "张", "只", "根", "支", "把", "双", "对", "桶", "片",
    "kg", "mm", "cm", "m2", "m3", "m", "pcs", "PCS", "pcs.", "PC",
)
_UNIT_ALIASES = {
    "pcs": "个", "pc": "个", "pcs.": "个", "只": "个", "kg": "千克", "公斤": "千克",
    "mm": "毫米", "cm": "厘米", "m": "米", "m2": "平方米", "m3": "立方米",
}
_UNIT_PATTERN = "|".join(re.escape(u) for u in sorted(_UNITS, key=len, reverse=True))
_QTY_TOKEN = r"[0-9OolISBZ]{1,6}(?:\.[0-9OolISBZ]{1,3})?"
_QTY_TAIL_RE = re.compile(
    rf"(?:[xX×*]\s*)?(?P<qty>{_QTY_TOKEN})\s*(?P<unit>{_UNIT_PATTERN})?\s*$"
)
_PURE_QTY_RE = re.compile(rf"^{_QTY_TOKEN}$")
_OCR_DIGIT_MAP = str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "|": "1", "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2"})
_PURE_DIGITS_RE = re.compile(r"^\d+(?:\.\d+)?$")
_SPEC_TOKEN_RE = re.compile(r"(?=.*\d)[A-Za-z0-9μΩ±./*#×+\-\u4e00-\u9fff]+")
_SPEC_TAIL_SPLIT_RE = re.compile(r"(?<=[\u4e00-\u9fff])(?=(?:\d|[A-Za-z]+[-/]?\d))")
_LEADING_SPEC_RE = re.compile(r"^([A-Za-z0-9μΩ±./*×+\-]*\d[A-Za-z0-9μΩ±./*×+\-]*)\s*([\u4e00-\u9fff].*)$")
_SKIP_HEADER_WORDS = ("物料名称", "规格型号", "数量", "单位", "序号", "合计", "总计", "品名", "询价单")

LLM_SYSTEM_PROMPT = (
    "你是工业品询价单结构化提取助手。请从用户给出的 OCR 文本中提取全部物料行，"
    "只输出 JSON 数组，不要输出解释或 Markdown。数组元素字段："
    "material(物料名称，仅名称不含规格与数量)、spec(规格型号，无则空字符串)、"
    "qty(数量，正数)、unit(中文单位，pcs/PCS 映射为“个”)、confidence(0~1 的提取置信度)。"
    "若某行只有型号/规格而没有单独名称，仍必须输出该行：把型号填入 material 并同时在 spec 保留，不要丢弃；"
    "每一行输入都要对应一个数组元素。"
)


@dataclass
class ExtractionOutcome:
    items: list[dict[str, Any]]
    extractor: str
    meta: dict[str, Any] = field(default_factory=dict)


def _fix_ocr_qty(token: str) -> float | None:
    """把数量 token 中的常见 OCR 混淆字符还原为数字；无法得到合法数字返回 None。"""
    fixed = token.translate(_OCR_DIGIT_MAP)
    if not re.fullmatch(r"\d+(?:\.\d+)?", fixed):
        return None
    if not any(ch.isdigit() for ch in token) and len(token) > 2:
        return None  # 全是混淆字符且较长，误识别风险高
    try:
        return float(fixed)
    except ValueError:
        return None


def _normalize_unit(unit: str | None) -> str:
    text = unicodedata.normalize("NFKC", str(unit or "")).strip()
    return _UNIT_ALIASES.get(text.lower(), text)


def _normalize_spec(spec: str) -> str:
    text = unicodedata.normalize("NFKC", str(spec or "")).strip()
    text = re.sub(r"(?<=\d)\s*[xX×]\s*(?=\d)", "*", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" ,，;；:：-")


def _field_conf(material: float, spec: float, qty: float, unit: float) -> dict[str, float]:
    return {
        "material": round(material, 4),
        "spec": round(spec, 4),
        "qty": round(qty, 4),
        "unit": round(unit, 4),
    }


def _rule_items(text: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for raw in regex_extract(text):
        spec = _normalize_spec(raw.get("spec") or "")
        unit = _normalize_unit(raw.get("unit"))
        material = str(raw.get("material") or "").strip()
        item = {
            "material": material,
            "spec": spec,
            "qty": int(raw.get("qty") or 0),
            "unit": unit,
            "rawText": str(raw.get("rawText") or "")[:500],
            "confidence": float(raw.get("confidence") or 0.8),
            "extractor": "regex",
            "fieldConfidence": _field_conf(0.86 if spec else 0.78, 0.86 if spec else 0.4, 0.9, 0.86 if unit else 0.5),
        }
        items.append(item)
    return items


def extract_rules(text: str) -> ExtractionOutcome:
    """规则提取方案：确定性正则，不依赖外部服务。"""
    items = _rule_items(text)
    return ExtractionOutcome(items=items, extractor="rules", meta={"provider": "rules"})


def _split_table_row(line: str) -> dict[str, Any] | None:
    """解析 | 或 Tab 分隔的表格行，返回 material/spec/qty/unit，非表格/表头返回 None。"""
    if "|" in line:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
    elif "\t" in line:
        cells = [c.strip() for c in line.strip().split("\t")]
    else:
        return None
    cells = [c for c in cells if c]
    if len(cells) < 2:
        return None
    if any(word in "".join(cells) for word in ("物料名称", "规格型号")) and any(
        word in "".join(cells) for word in ("数量", "单位")
    ):
        return None
    # 去掉首列序号
    if len(cells) >= 3 and re.fullmatch(r"\d{1,3}", cells[0]):
        cells = cells[1:]
    qty_index = None
    qty_value = None
    # 第一轮只接受纯数字，避免把规格列（如 32S）误当 OCR 混淆数量（325）
    for idx, cell in enumerate(cells):
        compact = cell.replace(" ", "")
        if _PURE_DIGITS_RE.fullmatch(compact):
            value = float(compact)
            if value > 0:
                qty_index, qty_value = idx, value
                break
    if qty_index is None:
        for idx, cell in enumerate(cells):
            compact = cell.replace(" ", "")
            if _PURE_QTY_RE.fullmatch(compact):
                fixed = _fix_ocr_qty(compact)
                if fixed is not None and fixed > 0:
                    qty_index, qty_value = idx, fixed
                    break
    if qty_index is None:
        return None
    unit = ""
    remaining = [c for idx, c in enumerate(cells) if idx != qty_index]
    for idx, cell in enumerate(list(remaining)):
        if _normalize_unit(cell) in {_normalize_unit(u) for u in _UNITS} and len(cell) <= 5:
            unit = _normalize_unit(cell)
            remaining.pop(idx)
            break
    if not remaining:
        return None
    material = remaining[0]
    spec = _normalize_spec(" ".join(remaining[1:])) if len(remaining) > 1 else ""
    return {"material": material, "spec": spec, "qty": int(qty_value), "unit": unit}


def _split_material_spec(body: str) -> tuple[str, str]:
    """把 “物料名称 + 规格” 文本拆开：优先按空白后置规格 token，其次按中文-数字边界。"""
    cleaned = body.strip(" \t|,，:：-")
    if not cleaned:
        return "", ""
    tokens = cleaned.split()
    if len(tokens) >= 2:
        # 从左找第一个“规格样” token（含数字），其前为物料名、其后为规格；
        # 若第一个规格样 token 是纯数字且后面还有 token（如 “轴承 6204 6204-2RS”“手环 6 1.47英寸”），
        # 该纯数字通常属于物料型号，一并划入物料名。
        spec_start = None
        for idx in range(1, len(tokens)):
            candidate = tokens[idx].strip("()（）")
            if _SPEC_TOKEN_RE.fullmatch(candidate) and len(candidate) <= 40:
                spec_start = idx
                break
        if spec_start is not None:
            if _PURE_DIGITS_RE.fullmatch(tokens[spec_start].strip("()（）")) and spec_start + 1 < len(tokens):
                spec_start += 1
            material = " ".join(tokens[:spec_start]).strip()
            spec = _normalize_spec(" ".join(tokens[spec_start:]))
            return material, spec
        # 首 token 像规格，剩余像物料（如 “6204-2RS 轴承”）
        if _SPEC_TOKEN_RE.fullmatch(tokens[0].strip("()（）")) and len(tokens) > 1:
            return " ".join(tokens[1:]).strip(), _normalize_spec(tokens[0])
        return cleaned, ""
    # 无空格：在“中文字符 + 数字/型号”边界处切分
    if re.search(r"[\u4e00-\u9fff]", cleaned) and re.search(r"\d", cleaned):
        pieces = _SPEC_TAIL_SPLIT_RE.split(cleaned, maxsplit=1)
        if len(pieces) == 2:
            material, spec = pieces[0].strip(), _normalize_spec(pieces[1])
            if material and spec:
                return material, spec
        leading = _LEADING_SPEC_RE.match(cleaned)
        if leading:
            return leading.group(2).strip(), _normalize_spec(leading.group(1))
    # 纯型号（如 “6204-2RS”）作为物料，规格留空；交由 RAG 用别名/规格知识匹配
    return cleaned, ""


def offline_llm_extract_items(text: str) -> list[dict[str, Any]]:
    """离线 LLM 适配器的确定性提取逻辑。

    它不是真实大模型：用更强的版式解析 + 常见 OCR 混淆还原，模拟大模型相对规则提取
    在表格、无空格、数量 OCR 噪声上的鲁棒性。输出只依赖输入文本，不读取任何标注。
    """
    normalized = unicodedata.normalize("NFKC", text or "")
    parts = re.split(r"[\n\r;；]+", normalized)
    items: list[dict[str, Any]] = []
    for part in parts:
        line = part.strip()
        if not line or len(line) > 300:
            continue
        if all(word in line for word in ("物料", "数量")) or line in _SKIP_HEADER_WORDS:
            continue
        table_item = _split_table_row(line)
        if table_item is not None:
            items.append(table_item)
            continue
        line = re.sub(r"^\s*(?:\d+[.、)）]|[-*•])\s*", "", line).strip(" \t|,，")
        match = _QTY_TAIL_RE.search(line)
        if not match:
            continue
        qty_value = _fix_ocr_qty(match.group("qty"))
        if qty_value is None or qty_value <= 0:
            continue
        unit = _normalize_unit(match.group("unit"))
        body = line[: match.start()].strip(" :：,，-@")
        body = re.sub(r"\s*[xX×*]\s*$", "", body).strip()
        material, spec = _split_material_spec(body)
        if not material:
            continue
        items.append({"material": material[:100], "spec": spec[:150], "qty": int(qty_value), "unit": unit[:20]})
    return items


@dataclass
class OfflineLLMConfig:
    """离线 LLM 适配器的受控延迟模型（仅用于离线评测/性能实验，报告中必须标注）。"""

    base_latency_ms: float = 320.0
    per_line_ms: float = 40.0
    jitter_ratio: float = 0.15

    def delay_seconds(self, text: str, line_count: int) -> float:
        raw = self.base_latency_ms + self.per_line_ms * max(1, line_count)
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        unit = int.from_bytes(digest[:2], "big") / 65535.0
        jitter = raw * self.jitter_ratio * (unit * 2 - 1)
        return max(0.0, raw + jitter) / 1000.0


class OfflineLLMAdapter:
    """离线可复现的 LLM 适配器：确定性提取 + 受控延迟，不代表真实模型精度。"""

    name = "offline-llm"

    def __init__(self, config: OfflineLLMConfig | None = None):
        self.config = config or OfflineLLMConfig()

    def _run(self, text: str) -> ExtractionOutcome:
        raw_items = offline_llm_extract_items(text)
        items = []
        line_count = max(1, len([ln for ln in re.split(r"[\n\r;；]+", text or "") if ln.strip()]))
        for entry in raw_items:
            confidence = 0.9 if entry["spec"] else 0.8
            items.append({
                **entry,
                "rawText": f"{entry['material']} {entry['spec']} {entry['qty']}{entry['unit']}".strip(),
                "confidence": confidence,
                "extractor": self.name,
                "fieldConfidence": _field_conf(
                    0.88 if entry["material"] else 0.4,
                    0.87 if entry["spec"] else 0.45,
                    0.93,
                    0.9 if entry["unit"] else 0.55,
                ),
            })
        if not items:
            raise DocumentParseError("离线 LLM 适配器未提取到有效物料行")
        return ExtractionOutcome(
            items=items,
            extractor=self.name,
            meta={"provider": "offline-simulated", "simulatedLatencyMs": round(self.config.delay_seconds(text, line_count) * 1000, 1)},
        )

    def extract_sync(self, text: str) -> ExtractionOutcome:
        line_count = max(1, len([ln for ln in re.split(r"[\n\r;；]+", text or "") if ln.strip()]))
        time.sleep(self.config.delay_seconds(text, line_count))
        return self._run(text)

    async def extract_async(self, text: str) -> ExtractionOutcome:
        line_count = max(1, len([ln for ln in re.split(r"[\n\r;；]+", text or "") if ln.strip()]))
        await asyncio.sleep(self.config.delay_seconds(text, line_count))
        return self._run(text)


def parse_llm_json(content: str) -> list[dict[str, Any]]:
    """稳健解析大模型输出：去除 Markdown 代码块，提取 JSON 数组/对象。"""
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    decoder = json.JSONDecoder()
    raw: Any = None
    for idx, ch in enumerate(text):
        if ch in "[{":
            try:
                raw, _ = decoder.raw_decode(text[idx:])
                break
            except json.JSONDecodeError:
                continue
    if raw is None:
        raise DocumentParseError("大模型输出不是合法 JSON")
    if isinstance(raw, dict):
        if "material" in raw and "qty" in raw:
            raw = [raw]
        else:
            raw = raw.get("items") or raw.get("materials") or raw.get("data") or []
    if not isinstance(raw, list):
        raise DocumentParseError("大模型返回格式不是数组")
    return [entry for entry in raw if isinstance(entry, dict)]


def _llm_items_from_raw(raw_entries: list[dict[str, Any]], extractor: str) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for entry in raw_entries[:50]:
        try:
            qty = int(float(entry.get("qty", 0)))
        except (TypeError, ValueError):
            continue
        if qty <= 0:
            continue
        material = str(entry.get("material") or "").strip()[:100]
        if not material:
            continue
        spec = _normalize_spec(str(entry.get("spec") or ""))[:150]
        unit = _normalize_unit(entry.get("unit"))[:20]
        try:
            model_conf = float(entry.get("confidence", 0.92))
        except (TypeError, ValueError):
            model_conf = 0.92
        model_conf = max(0.0, min(1.0, model_conf))
        items.append({
            "material": material,
            "spec": spec,
            "qty": qty,
            "unit": unit,
            "rawText": f"{material} {spec} {qty}{unit}".strip()[:500],
            "confidence": round(model_conf, 4),
            "extractor": extractor,
            "fieldConfidence": _field_conf(
                model_conf, model_conf * (1.0 if spec else 0.55), model_conf, model_conf * (1.0 if unit else 0.65),
            ),
        })
    if not items:
        raise DocumentParseError("大模型未提取到有效物料行")
    return items


class LiveLLMExtractor:
    """OpenAI 兼容 /chat/completions JSON 提取，带超时/重试与稳健解析。"""

    name = "live-llm"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        policy: RetryPolicy | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.api_key = (api_key if api_key is not None else (settings.llm_api_key or "")).strip()
        self.base_url = (base_url if base_url is not None else (settings.llm_api_base or "https://api.deepseek.com")).rstrip("/")
        self.model = model or settings.llm_name
        self.policy = policy or RetryPolicy(timeout_seconds=float(settings.ocr_timeout_seconds), max_attempts=3)
        self.transport = transport

    @property
    def ready(self) -> bool:
        """密钥有效的最基本判断：非空、ASCII、长度足够（排除中文占位符）。"""
        return bool(self.api_key) and self.api_key.isascii() and len(self.api_key) >= 8

    def _payload(self, text: str) -> dict[str, Any]:
        return {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": LLM_SYSTEM_PROMPT},
                {"role": "user", "content": (text or "")[:20000]},
            ],
        }

    async def extract_async(self, text: str) -> ExtractionOutcome:
        if not self.ready:
            raise DocumentParseError("未配置有效的 LLM_API_KEY（当前为空或占位符）")
        stats = RetryStats()
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

        async def _once() -> list[dict[str, Any]]:
            async with httpx.AsyncClient(timeout=self.policy.timeout_seconds, transport=self.transport) as client:
                resp = await client.post(self.base_url + "/chat/completions", headers=headers, json=self._payload(text))
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise RetryableError(f"大模型服务暂时不可用: HTTP {resp.status_code}")
                resp.raise_for_status()
                body = resp.json()
            content = body["choices"][0]["message"]["content"]
            if isinstance(content, list):
                content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
            if not str(content or "").strip():
                raise RetryableError("大模型返回空内容")
            try:
                return parse_llm_json(str(content))
            except DocumentParseError as exc:
                raise RetryableError(str(exc)) from exc

        try:
            raw_entries = await retry_async(
                _once, self.policy,
                retry_if=lambda exc: isinstance(exc, (httpx.TransportError, RetryableError, TimeoutError, json.JSONDecodeError)),
                stats=stats,
            )
            items = _llm_items_from_raw(raw_entries, "llm")
        except Exception as exc:
            detail = str(exc)
            raise DocumentParseError(f"大模型结构化提取失败（{stats.attempts} 次尝试）: {detail}") from exc
        return ExtractionOutcome(items=items, extractor="llm", meta={"provider": "live", "retry": stats.as_dict()})


class LLMEngine:
    """LLM 提取门面：按 provider 选择 live / offline，统一返回 ExtractionOutcome。"""

    def __init__(
        self,
        *,
        live: LiveLLMExtractor | None = None,
        offline: OfflineLLMAdapter | None = None,
        provider: str = "auto",
    ):
        self.live = live or LiveLLMExtractor()
        self.offline = offline or OfflineLLMAdapter()
        self.provider = provider

    def resolve_provider(self, provider: str | None = None) -> str:
        """auto 仅表示 live 可用则用 live，否则返回 unavailable（由流水线回退规则）；
        offline 必须显式指定，用于离线评测/实验，绝不在生产路径静默冒充大模型。"""
        choice = (provider or self.provider or "auto").strip().lower()
        if choice == "live":
            return "live"
        if choice == "offline":
            return "offline"
        return "live" if self.live.ready else "unavailable"

    async def extract_async(self, text: str, provider: str | None = None) -> ExtractionOutcome:
        chosen = self.resolve_provider(provider)
        if chosen == "unavailable":
            raise DocumentParseError("未配置有效的 LLM_API_KEY（当前为空或占位符）")
        if chosen == "live":
            outcome = await self.live.extract_async(text)
            outcome.meta.setdefault("requestedProvider", provider or self.provider)
            return outcome
        outcome = await self.offline.extract_async(text)
        outcome.meta.setdefault("requestedProvider", provider or self.provider)
        return outcome

    def extract_sync(self, text: str, provider: str | None = None) -> ExtractionOutcome:
        """同步入口：live 通过 asyncio.run 调用异步客户端；offline 走同步睡眠。"""
        chosen = self.resolve_provider(provider)
        if chosen == "unavailable":
            raise DocumentParseError("未配置有效的 LLM_API_KEY（当前为空或占位符）")
        if chosen == "offline":
            outcome = self.offline.extract_sync(text)
            outcome.meta.setdefault("requestedProvider", provider or self.provider)
            return outcome
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            outcome = asyncio.run(self.live.extract_async(text))
            outcome.meta.setdefault("requestedProvider", provider or self.provider)
            return outcome
        raise DocumentParseError("事件循环内请使用 extract_async")
