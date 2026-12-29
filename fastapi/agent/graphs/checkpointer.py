"""
LangGraph Checkpointer：支持 SQLite（默认）与 PostgreSQL 可插拔切换。

==================== 为什么用独立 SQLite 文件 ====================
主库 data/wms.db 采用 BEGIN IMMEDIATE 串行化写事务，承载单库存真相与业务单据；
Graph Checkpoint 写入频率高、与库存事务无关，若共用主库会争抢写锁并放大故障域。
因此阶段 1~3 默认落在 data/ai_checkpoint.db（可通过 settings.checkpoint_db_path 覆盖）。

==================== 为什么用 AsyncSqliteSaver / AsyncPostgresSaver ====================
FastAPI 与 LangGraph 执行链路均为异步，SqliteSaver 仅实现同步方法，
图执行调用 aget_tuple/aput_writes 时会报 NotImplementedError；
因此 SQLite 使用 aiosqlite 驱动的 AsyncSqliteSaver，PostgreSQL 使用
psycopg 驱动的 AsyncPostgresSaver（同为异步 Checkpointer 协议）。

==================== 为什么按运行创建 saver ====================
aiosqlite 连接绑定到特定事件循环（pytest 多次 asyncio.run 场景会失效）；
AsyncPostgresSaver.from_conn_string 本身是异步上下文管理器，内部管理连接池。
按运行创建/关闭连接保证两种后端都能安全切换，业务侧调用方无需改动。

==================== 切换方式 ====================
checkpoint_backend=sqlite   → 本地 SQLite 独立文件（默认，零外部依赖）
checkpoint_backend=postgres → AsyncPostgresSaver + checkpoint_postgres_url，
                              首次连接自动 setup() 建 checkpoint 表。
"""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from core.config import settings
from core.database import BASE_DIR


def checkpoint_file() -> Path:
    """解析 Checkpoint SQLite 文件路径，并确保父目录存在。"""
    path = Path(settings.checkpoint_db_path) if settings.checkpoint_db_path else BASE_DIR / "data" / "ai_checkpoint.db"
    if not path.is_absolute():
        path = BASE_DIR / path
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def checkpoint_backend() -> str:
    """返回规范化的 Checkpointer 后端标识，非法值默认 sqlite。"""
    backend = (settings.checkpoint_backend or "sqlite").strip().lower()
    return backend if backend in {"sqlite", "postgres"} else "sqlite"


@asynccontextmanager
async def checkpoint_session() -> AsyncIterator[AsyncSqliteSaver | object]:
    """按运行创建 Checkpointer，退出时关闭连接（Checkpoint 数据保留在后端存储中）。"""
    if checkpoint_backend() == "postgres":
        url = (settings.checkpoint_postgres_url or "").strip()
        if not url:
            raise RuntimeError("checkpoint_backend=postgres 时必须配置 checkpoint_postgres_url")
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(url) as saver:
            await saver.setup()
            yield saver
        return

    conn = await aiosqlite.connect(str(checkpoint_file()), timeout=15)
    try:
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=15000")
        await conn.commit()
        yield AsyncSqliteSaver(conn)
    finally:
        await conn.close()
