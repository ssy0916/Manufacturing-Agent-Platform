"""
LangGraph SQLite Checkpointer：阶段 1~2 的图状态持久化与断点恢复底座。

==================== 为什么用独立 SQLite 文件 ====================
主库 data/wms.db 采用 BEGIN IMMEDIATE 串行化写事务，承载单库存真相与业务单据；
Graph Checkpoint 写入频率高、与库存事务无关，若共用主库会争抢写锁并放大故障域。
因此默认落在 data/ai_checkpoint.db（可通过 settings.checkpoint_db_path 覆盖），
阶段 3 后按方案切换 PostgreSQL/Redis。

==================== 为什么用 AsyncSqliteSaver ====================
FastAPI 与 LangGraph 执行链路均为异步，SqliteSaver 仅实现同步方法，
图执行调用 aget_tuple/aput_writes 时会报 NotImplementedError；
因此使用 aiosqlite 驱动的 AsyncSqliteSaver，并按每次图运行打开/关闭连接，
避免 aiosqlite 连接绑定到特定事件循环（pytest 多次 asyncio.run 场景）。

==================== 为什么不缓存 saver 实例 ====================
Checkpoint 状态持久化在 SQLite 文件中，连接无状态；按运行创建连接既安全又
便于阶段 3 平滑替换为 AsyncPostgresSaver（同为异步 Checkpointer 协议）。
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


@asynccontextmanager
async def checkpoint_session() -> AsyncIterator[AsyncSqliteSaver]:
    """按运行创建 AsyncSqliteSaver，退出时关闭连接（Checkpoint 数据保留在文件中）。"""
    conn = await aiosqlite.connect(str(checkpoint_file()), timeout=15)
    try:
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA busy_timeout=15000")
        await conn.commit()
        yield AsyncSqliteSaver(conn)
    finally:
        await conn.close()
