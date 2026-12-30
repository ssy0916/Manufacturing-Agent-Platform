"""图片 OCR 识别：可插拔视觉模型 / Tesseract，保持既有识单两阶段契约。

==================== 与既有识单流程的关系 ====================
POST /agent/document/recognize 的 ocrText 优先级最高（前端可自行接入 OCR 后传文本）；
仅当 ocrText 为空且传入 imageBase64 时，本模块才执行图片文字识别，
识别结果再进入 agent.material.match_materials 的物料归一化与候选评分。
识别只产生候选文本，绝不直接建单或改库存，人工确认闭环保持不变。

==================== 引擎策略 ====================
ocr_engine=auto（默认）：先试 OpenAI 兼容视觉模型（复用 LLM_* 配置），不可用时试 Tesseract；
ocr_engine=vision / tesseract：仅使用指定引擎；ocr_engine=none：禁用图片识别。
所有引擎失败时返回中文错误说明，不吞掉异常、不伪造识别结果。
"""

from __future__ import annotations

import base64
import io

import httpx

from core.config import settings

MAX_IMAGE_BYTES = 5 * 1024 * 1024
_VISION_PROMPT = (
    "你是仓储单据 OCR 助手。请只输出图片中出现的物料名称/规格/数量行，"
    "多个物料行用英文分号(;)分隔；不要输出解释、表头或 Markdown。"
)


class OcrEngineError(RuntimeError):
    """图片 OCR 引擎不可用或识别失败。"""


def decode_image(image_base64: str | None) -> bytes:
    """校验并解码 base64 图片，限制大小，防止超大载荷。"""
    if not image_base64:
        raise OcrEngineError("缺少图片内容")
    try:
        raw = base64.b64decode(image_base64, validate=True)
    except (ValueError, TypeError) as exc:
        raise OcrEngineError("图片 base64 格式非法") from exc
    if not raw:
        raise OcrEngineError("图片内容为空")
    if len(raw) > MAX_IMAGE_BYTES:
        raise OcrEngineError("图片超过 5MB 限制")
    return raw


def _mime_type(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"GIF8"):
        return "image/gif"
    return "image/png"


def vision_ocr(raw: bytes) -> str:
    """调用 OpenAI 兼容视觉模型识别图片文字（data URI，不外链下载）。"""
    key = (settings.llm_api_key or "").strip()
    if not key:
        raise OcrEngineError("未配置 LLM_API_KEY，无法使用视觉 OCR")
    base = (settings.llm_api_base or "https://api.deepseek.com").rstrip("/")
    model = (settings.ocr_vision_model or settings.llm_name or "").strip()
    uri = f"data:{_mime_type(raw)};base64,{base64.b64encode(raw).decode('ascii')}"
    payload = {
        "model": model,
        "temperature": 0,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": _VISION_PROMPT},
                {"type": "image_url", "image_url": {"url": uri}},
            ],
        }],
    }
    try:
        with httpx.Client(timeout=settings.ocr_timeout_seconds) as client:
            resp = client.post(
                base + "/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            body = resp.json()
        content = body["choices"][0]["message"]["content"]
        if isinstance(content, list):
            text = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        else:
            text = str(content or "")
        return text.strip()
    except Exception as exc:
        raise OcrEngineError(f"视觉模型 OCR 失败（可配置 OCR_VISION_MODEL 为支持视觉的模型）: {exc}") from exc


def tesseract_ocr(raw: bytes) -> str:
    """本地 Tesseract OCR（需安装 pytesseract/Pillow 及 chi_sim 语言包）。"""
    try:
        from PIL import Image
        import pytesseract
    except ImportError as exc:
        raise OcrEngineError("未安装本地 OCR 依赖（pytesseract / Pillow）") from exc
    try:
        with Image.open(io.BytesIO(raw)) as img:
            return (pytesseract.image_to_string(img, lang="chi_sim+eng") or "").strip()
    except Exception as exc:
        raise OcrEngineError(f"Tesseract OCR 失败: {exc}") from exc


def extract_text_from_image(image_base64: str | None, engine: str | None = None) -> tuple[str, str]:
    """返回 (识别文本, 实际引擎名)；不可用时抛出 OcrEngineError。"""
    raw = decode_image(image_base64)
    choice = (engine or settings.ocr_engine or "auto").strip().lower()
    engines = {
        "vision": [("vision", vision_ocr)],
        "tesseract": [("tesseract", tesseract_ocr)],
        "none": [],
        "auto": [("vision", vision_ocr), ("tesseract", tesseract_ocr)],
    }.get(choice)
    if engines is None:
        raise OcrEngineError(f"未知 OCR 引擎配置: {choice}")
    errors: list[str] = []
    for name, fn in engines:
        try:
            text = fn(raw)
            if text:
                return text, name
            errors.append(f"{name}: 未识别到文字")
        except OcrEngineError as exc:
            errors.append(f"{name}: {exc}")
    raise OcrEngineError("；".join(errors) or "图片 OCR 已禁用")
