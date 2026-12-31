"""
配置加载器：所有配置值只来自 fastapi/.env 文件（唯一配置入口，改配置只需改 .env）

本文件不写任何具体值，只声明配置项的名称和类型：
 - 改数据库密码/密钥等 -> 只改 .env
 - 新增配置项 -> 在这里加一行声明 + 在 .env 里加一行值
"""

# 标准库：路径处理（用于定位 .env 文件）
from pathlib import Path

# 第三方：从 .env 文件读取配置的基类与配置项
from pydantic_settings import BaseSettings, SettingsConfigDict

# .env 固定位于 fastapi/ 目录（本文件的上一级），与启动时的工作目录无关
_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 数据库（SQLite 文件路径；留空使用默认 fastapi/data/wms.db，测试用 DB_PATH 指向独立测试库）
    db_path: str | None = None

    # JWT 令牌
    token_header: str          # 携带 token 的请求头名称(Authorization)
    token_secret: str          # JWT 签名密钥(变更后已签发 token 全部失效)
    token_expire_minutes: int  # token 有效期(分钟)

    # API 文档
    docs_enabled: bool  # 是否开启接口文档页(/docs, /redoc, /openapi.json)

    # 跨域白名单（逗号分隔；生产环境收紧为实际前端域名）
    cors_allow_origins: str = "http://localhost:90,http://127.0.0.1:90"

    # Agent 可靠性（带默认值，可不写在 .env 中）
    agent_chat_timeout_seconds: int = 120  # 单轮 SSE 对话总超时(秒)
    agent_max_steps: int = 80              # 单轮对话最大步骤数，防 LLM 死循环

    # 平台演进配置（阶段 0~2 占位，阶段 3 起启用双后端切流）
    backend_mode: str = "local"          # local: 业务仍由 FastAPI 直连 / remote: 经防腐层调用 SpringBoot
    backend_remote_domains: str = ""     # 按域切流清单，逗号分隔（如 warehouse,procurement,production）；空表示全走 local
    springboot_base_url: str = "http://springboot:8080"  # 阶段 3 SpringBoot REST 地址（先 REST，必要时再 gRPC）
    springboot_timeout_seconds: float = 10.0
    backend_fallback_to_local: bool = False  # remote 上游不可达时是否仅对只读请求降级本地（默认关闭，避免双写与真相分叉）
    checkpoint_db_path: str | None = None  # LangGraph SQLite Checkpointer 独立库，默认 data/ai_checkpoint.db
    checkpoint_backend: str = "sqlite"     # sqlite: 阶段 1~3 默认 / postgres: AsyncPostgresSaver（阶段 4 统一）
    checkpoint_postgres_url: str | None = None  # PostgreSQL Checkpoint 连接串，postgres 模式必填
    harness_dispatcher_mode: str = "auto"  # auto: 按任务特征自动路由 / langgraph / native
    mcp_server_enabled: bool = False       # 阶段 2 本地 AI 侧 MCP Server 开关
    skills_dir: str | None = None          # 自定义 Skill 根目录（逗号分隔，相对 fastapi/）；内置 skills/builtin 始终加载

    # RAG 知识检索（离线默认可用，remote 向量模型失败自动回退本地哈希向量）
    rag_enabled: bool = True
    rag_embedding_mode: str = "auto"       # auto | local | remote
    rag_embedding_model: str = "text-embedding-3-small"
    rag_top_k: int = 3
    rag_db_path: str | None = None         # 默认 data/ai_rag.db，独立库避免争抢主库写锁

    # OCR 识单（ocrText 优先；仅当无文本且传了 imageBase64 时调用图片识别引擎）
    ocr_engine: str = "auto"               # auto | vision | tesseract | none
    ocr_vision_model: str | None = None    # 视觉模型名，默认复用 llm_name
    ocr_timeout_seconds: float = 15.0

    # 企业微信开放 API（默认关闭，无凭证环境零回归；开启后走真实回调验签/加解密/消息捕获）
    wecom_enabled: bool = False
    wecom_corp_id: str = ""
    wecom_corp_secret: str = ""
    wecom_agent_id: int = 0
    wecom_token: str = ""                  # 回调 VerificationToken
    wecom_encoding_aes_key: str = ""       # 回调 EncodingAESKey（43 位）
    wecom_timeout_seconds: float = 10.0
    wecom_supplier_chat_id: str = ""       # 供应商企微群聊 ID（可选，用于自动发起询价）
    pdf_max_bytes: int = 10 * 1024 * 1024  # 询价 PDF 大小上限
    inquiry_extract_mode: str = "auto"     # auto | llm | regex（大模型不可用时自动回退规则提取）

    # 上传文件基础路径
    profile: str  # 上传文件根目录(头像/通用上传都存放于此)

    # 大模型（AI 会话）
    llm_api_key: str   # 模型 API 密钥
    llm_api_base: str  # 模型 API 基础 URL
    llm_name: str      # 模型名称


settings = Settings()
