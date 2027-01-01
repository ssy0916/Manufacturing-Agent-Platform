"""输入解析阶段：统一封装文本 / PDF / 图片的解析与 OCR（复用既有低层实现）。

- 文本 / OCR 文本：直接归一化使用，engine 记为 provided；
- PDF：pypdf 提取文本层，扫描页内嵌图片回退视觉模型 / Tesseract；
- 图片：调用 agent.ocr 可插拔引擎（vision / tesseract / none）。
解析失败抛出 DocumentParseError，由上层转成业务错误，绝不伪造识别文本。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable

from agent.document_parser import (
    MAX_TEXT_CHARS,
    DocumentParseError,
    decode_base64,
    detect_file_type,
    parse_pdf,
)
from agent.ocr import OcrEngineError, extract_text_from_image
from core.config import settings


@dataclass
class ParsedInput:
    text: str
    engine: str
    file_type: str
    parse_ms: float


def parse_input(
    *,
    ocr_text: str = "",
    file_name: str = "",
    content_base64: str | None = None,
    engine: str | None = None,
) -> ParsedInput:
    """同步解析输入，返回 (文本, 引擎, 文件类型, 解析耗时)。"""
    import time

    started = time.perf_counter()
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
    return ParsedInput(
        text=text[:MAX_TEXT_CHARS],
        engine=used_engine,
        file_type=file_type,
        parse_ms=round((time.perf_counter() - started) * 1000, 3),
    )


async def parse_input_async(
    *,
    ocr_text: str = "",
    file_name: str = "",
    content_base64: str | None = None,
    engine: str | None = None,
    ocr_provider: Callable[[str, str], Any] | None = None,
) -> ParsedInput:
    """异步解析：CPU/阻塞型 PDF/OCR 卸载到线程池，避免阻塞事件循环。

    ocr_provider 仅用于性能实验注入受控延迟的图片 OCR 替身；
    默认 None 时走真实图片 OCR 引擎。
    """
    if not (ocr_text or "").strip() and content_base64 and engine == "__simulated_ocr__" and ocr_provider is not None:
        import time

        started = time.perf_counter()
        text = await ocr_provider(content_base64, file_name)
        raw = decode_base64(content_base64, settings.pdf_max_bytes)
        return ParsedInput(
            text=str(text)[:MAX_TEXT_CHARS],
            engine="simulated-ocr",
            file_type=detect_file_type(file_name, content_base64, raw),
            parse_ms=round((time.perf_counter() - started) * 1000, 3),
        )
    return await asyncio.to_thread(
        parse_input, ocr_text=ocr_text, file_name=file_name, content_base64=content_base64, engine=engine
    )
