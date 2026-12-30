"""
询价单解析与物料结构化提取：支持 PDF / 图片 / 纯文本，输出物料、规格、数量、单位与匹配置信度。

==================== 解析链路 ====================
1. 输入归一化：
   - ocrText / text：直接使用前端或上游 OCR 文本；
   - imageBase64：调用 agent.ocr.extract_text_from_image（视觉模型 / Tesseract）；
   - pdfBase64：pypdf 提取文本层；扫描版 PDF 提取页内嵌图片后送 OCR 引擎；
2. 结构化提取：
   - inquiry_extract_mode=auto|llm：先尝试大模型按 JSON schema 提取物料/规格/数量，
     失败或密钥缺失时自动回退离线正则规则（保证无外部依赖也能演示与测试）；
   - regex：纯离线规则提取；
3. 物料归一：调用 agent.material.match_materials 绑定到 goods_id 并给出置信度。

解析只产出结构化候选，不建单、不改库存；所有结果均需人工确认后才进入业务流转。
"""

from __future__ import annotations

import base64
import io
import json
import re
from typing import Any

import httpx

from agent.ocr import OcrEngineError, extract_text_from_image
from core.config import settings

MAX_TEXT_CHARS = 20000
MAX_PDF_PAGES = 20

_UNITS = (
    "千克", "公斤", "毫米", "厘米", "平方米", "立方米", "个", "件", "套", "台", "卷", "箱",
    "盒", "米", "条", "包", "袋", "瓶", "副", "张", "只", "根", "支", "把", "双", "对",
    "kg", "mm", "cm", "m2", "m3", "m", "pcs", "PCS",
)
_QTY_UNIT_RE = re.compile(
    r"(?P<qty>\d+(?:\.\d+)?)\s*(?P<unit>" + "|".join(re.escape(u) for u in _UNITS) + r")?\s*$",
    re.IGNORECASE,
)
_SPEC_RE = re.compile(
    r"(\d+(?:\.\d+)?\s*(?:mm|cm|m|kg|g|w|W|V|A|μF|nF|KΩ|Ω|g/㎡)?\s*[*×xX/]\s*\S+"
    r"|\b\d{4}-\d{4}[A-Za-z0-9-]*\b"
    r"|\b\d{3,4}\s*/\s*[A-Za-z0-9.%±-]+\b"
    r"|\b\d{2,4}[A-Za-z]\d{2,4}\b)",
    re.IGNORECASE,
)
_LLM_PROMPT = (
    "你是 MRO 工业品询价单解析助手。请从文本中提取物料清单，只输出 JSON 数组，"
    "每个元素包含 material(物料名称)、spec(规格型号，没有则空字符串)、"
    "qty(数量，正整数)、unit(单位，没有则空字符串)。不要输出解释或 Markdown。"
)


class DocumentParseError(RuntimeError):
    """询价单解析失败。"""


def detect_file_type(file_name: str, content_base64: str | None = None, raw: bytes | None = None) -> str:
    """按文件名/魔数识别询价资料类型：pdf / image / text。"""
    name = (file_name or "").lower()
    if name.endswith(".pdf") or (raw or b"").startswith(b"%PDF"):
        return "pdf"
    if name.endswith((".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")):
        return "image"
    if raw and (raw.startswith(b"\x89PNG") or raw.startswith(b"\xff\xd8\xff") or raw.startswith(b"GIF8")):
        return "image"
    if content_base64 and not file_name:
        return "image"
    return "text"


def decode_base64(content_base64: str | None, max_bytes: int) -> bytes:
    """解码 base64 载荷并做大小上限校验。"""
    if not content_base64:
        raise DocumentParseError("缺少文件内容")
    try:
        raw = base64.b64decode(content_base64, validate=True)
    except (ValueError, TypeError) as exc:
        raise DocumentParseError("文件 base64 格式非法") from exc
    if not raw:
        raise DocumentParseError("文件内容为空")
    if len(raw) > max_bytes:
        raise DocumentParseError(f"文件超过 {max_bytes // (1024 * 1024)}MB 限制")
    return raw


def parse_pdf(raw: bytes) -> tuple[str, str]:
    """解析 PDF：优先文本层，扫描页用内嵌图片 OCR 补齐，返回 (文本, 引擎名)。"""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise DocumentParseError("PDF 解析需要 pypdf 依赖") from exc
    try:
        reader = PdfReader(io.BytesIO(raw))
    except Exception as exc:
        raise DocumentParseError(f"PDF 文件损坏或加密: {exc}") from exc
    if len(reader.pages) > MAX_PDF_PAGES:
        raise DocumentParseError(f"PDF 超过 {MAX_PDF_PAGES} 页上限")

    chunks: list[str] = []
    engine = "pypdf"
    for page in reader.pages:
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            text = ""
        if text:
            chunks.append(text)
            continue
        # 扫描版页面：尝试提取内嵌图片后走 OCR（视觉模型 / Tesseract）
        try:
            images = list(page.images or [])
        except Exception:
            images = []
        for img in images[:3]:
            try:
                ocr_text, used = extract_text_from_image(
                    base64.b64encode(img.data).decode("ascii")
                )
                if ocr_text:
                    chunks.append(ocr_text)
                    engine = f"pypdf+{used}"
            except OcrEngineError:
                continue
    return "\n".join(chunks)[:MAX_TEXT_CHARS], engine


def _normalize(text: str) -> str:
    """全角转半角并统一分隔符，便于中英文混排的物料行切分。"""
    result = []
    for char in text:
        code = ord(char)
        if code == 0x3000:
            result.append(" ")
        elif 0xFF01 <= code <= 0xFF5E:
            result.append(chr(code - 0xFEE0))
        else:
            result.append(char)
    return "".join(result)


def _split_lines(text: str) -> list[str]:
    """按换行/分号/顿号切分询价文本，过滤表头与空行。"""
    normalized = _normalize(text)
    parts = re.split(r"[\n\r;；]+|(?<=[0-9a-zA-Z\u4e00-\u9fff])\s{2,}", normalized)
    skip = ("物料", "名称", "规格", "数量", "单位", "序号", "合计", "总计", "备注", "询价单", "品名")
    lines: list[str] = []
    for part in parts:
        clean = re.sub(r"^\s*(?:\d+[.、)]|[•\-*])\s*", "", part).strip(" \t|,，")
        if not clean or len(clean) > 300:
            continue
        if clean in skip or all(word in clean for word in ("名称", "数量")):
            continue
        lines.append(clean)
    return lines


def _regex_extract_line(line: str) -> dict[str, Any] | None:
    """从单行提取物料/规格/数量/单位（离线规则，不依赖大模型）。"""
    m = _QTY_UNIT_RE.search(line.strip())
    if not m:
        return None
    qty = int(float(m.group("qty")))
    if qty <= 0:
        return None
    unit = m.group("unit") or ""
    body = line[:m.start()].strip(" :：,，-")
    if not body:
        return None
    specs = _SPEC_RE.findall(body)
    spec = " ".join(s.strip() for s in specs if s.strip())
    material = body
    for s in specs:
        material = material.replace(s, " ")
    material = re.sub(r"\s+", " ", material).strip(" /-*×,，:：")
    if not material:
        material = body[:60]
    return {
        "material": material[:100],
        "spec": spec[:150],
        "qty": qty,
        "unit": unit[:20],
        "rawText": line[:500],
        "confidence": 0.9 if spec else 0.75,
        "extractor": "regex",
    }


def regex_extract(text: str) -> list[dict[str, Any]]:
    """离线规则提取物料清单。"""
    items = []
    for line in _split_lines(text):
        parsed = _regex_extract_line(line)
        if parsed:
            items.append(parsed)
    return items


def llm_extract(text: str) -> list[dict[str, Any]]:
    """调用 OpenAI 兼容大模型按 JSON 结构提取物料/规格/数量；不可用时抛异常由上层回退。"""
    key = (settings.llm_api_key or "").strip()
    if not key:
        raise DocumentParseError("未配置 LLM_API_KEY")
    base = (settings.llm_api_base or "https://api.deepseek.com").rstrip("/")
    payload = {
        "model": settings.llm_name,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": _LLM_PROMPT},
            {"role": "user", "content": text[:MAX_TEXT_CHARS]},
        ],
    }
    try:
        with httpx.Client(timeout=settings.ocr_timeout_seconds) as client:
            resp = client.post(
                base + "/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
        raw = json.loads(content)
        if isinstance(raw, dict):
            raw = raw.get("items") or raw.get("materials") or []
        if not isinstance(raw, list):
            raise DocumentParseError("大模型返回格式不是数组")
        items: list[dict[str, Any]] = []
        for entry in raw[:50]:
            if not isinstance(entry, dict):
                continue
            try:
                qty = int(float(entry.get("qty", 0)))
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            items.append({
                "material": str(entry.get("material") or "")[:100],
                "spec": str(entry.get("spec") or "")[:150],
                "qty": qty,
                "unit": str(entry.get("unit") or "")[:20],
                "rawText": f"{entry.get('material') or ''} {entry.get('spec') or ''} {qty}{entry.get('unit') or ''}".strip()[:500],
                "confidence": 0.95,
                "extractor": "llm",
            })
        if not items:
            raise DocumentParseError("大模型未提取到有效物料行")
        return items
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError(f"大模型结构化提取失败: {exc}") from exc


def extract_structured_items(text: str) -> tuple[list[dict[str, Any]], str]:
    """按配置提取物料清单，返回 (条目列表, 实际提取器)；LLM 失败自动回退规则。"""
    mode = (settings.inquiry_extract_mode or "auto").strip().lower()
    if mode in ("auto", "llm"):
        try:
            return llm_extract(text), "llm"
        except DocumentParseError:
            if mode == "llm":
                return regex_extract(text), "regex-fallback"
    return regex_extract(text), "regex"


def parse_inquiry_document(
    *,
    ocr_text: str = "",
    file_name: str = "",
    content_base64: str | None = None,
    engine: str | None = None,
) -> dict[str, Any]:
    """统一解析入口：返回 text、engine、fileType、items（物料/规格/数量/单位）。"""
    raw = decode_base64(content_base64, settings.pdf_max_bytes) if content_base64 else None
    file_type = detect_file_type(file_name, content_base64, raw)
    text = (ocr_text or "").strip()
    used_engine = "provided"
    if not text and file_type == "pdf" and raw:
        text, used_engine = parse_pdf(raw)
    elif not text and file_type == "image" and raw:
        try:
            text, used_engine = extract_text_from_image(content_base64, engine)
        except OcrEngineError as exc:
            raise DocumentParseError(f"图片 OCR 识别失败: {exc}") from exc
    elif not text and file_name:
        text = file_name
        used_engine = "fileName"
    if not text:
        raise DocumentParseError("请提供询价文本、图片或 PDF 文件")
    items, extractor = extract_structured_items(text)
    return {
        "text": text[:MAX_TEXT_CHARS],
        "engine": used_engine,
        "extractor": extractor,
        "fileType": file_type,
        "items": items,
    }
