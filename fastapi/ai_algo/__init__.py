"""独立 AI 算法应用模块：OCR/PDF 解析、规则/LLM 结构化提取、RAG 物料匹配、评测与排序实验。

对外入口：
- 独立 REST：`/ai-algo/*`（routers/ai_algo.py）
- 编排流水线：`ai_algo.pipeline.RecognitionPipeline`
- 识别评测：`python -m ai_algo.evaluate`
- 多特征排序：`ai_algo.ranking`
"""

from .pipeline import (
    RecognitionPipeline,
    get_material_kb,
    get_pipeline,
    recognize_inquiry,
    recognize_inquiry_async,
    reset_pipeline,
)

__all__ = [
    "RecognitionPipeline",
    "get_material_kb",
    "get_pipeline",
    "recognize_inquiry",
    "recognize_inquiry_async",
    "reset_pipeline",
]
