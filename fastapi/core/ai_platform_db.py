"""
AI 平台表初始化（阶段 1~2 增量表，不改动 Alembic 0001 基线）。

==================== 为什么单独初始化 ====================
现有 Alembic 基线头为 0001，且测试明确断言 head == "0001"；方案要求阶段 1~2
"保持 SQLite，不动 Alembic 基线"，同时新增 ai_task / ai_execution_step / ai_agent
等 AI 平台表。因此这些表使用 CREATE TABLE IF NOT EXISTS 幂等创建，由 init_database()
在迁移之后调用，既不影响业务表结构，也不破坏老库升级语义。

阶段 3 迁 PostgreSQL 时，这些表按 ai_platform schema 建立正式迁移，届时统一切走。
"""

from sqlalchemy import text

from core.database import engine


AI_PLATFORM_DDL = (
    """
    CREATE TABLE IF NOT EXISTS ai_agent (
        agent_name TEXT PRIMARY KEY,
        label TEXT NOT NULL,
        domain TEXT NOT NULL DEFAULT 'warehouse',
        risk_level TEXT NOT NULL DEFAULT 'read',
        enabled INTEGER NOT NULL DEFAULT 1,
        updated_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_task (
        task_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL,
        user_id INTEGER NOT NULL,
        question TEXT NOT NULL,
        engine TEXT NOT NULL DEFAULT 'langgraph',
        status TEXT NOT NULL DEFAULT 'running',
        trace_id TEXT NOT NULL,
        created_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_execution_step (
        step_id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL,
        seq INTEGER NOT NULL,
        type TEXT NOT NULL,
        agent TEXT NOT NULL,
        status TEXT NOT NULL,
        text TEXT NOT NULL,
        tool TEXT,
        duration REAL,
        engine TEXT NOT NULL,
        created_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_trajectory (
        trace_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL,
        session_id TEXT NOT NULL,
        engine TEXT NOT NULL,
        route TEXT,
        budget_used INTEGER NOT NULL DEFAULT 0,
        summary TEXT,
        created_at DATETIME NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_skill_execution (
        execution_id TEXT PRIMARY KEY,
        skill_name TEXT NOT NULL,
        skill_version TEXT,
        user_id INTEGER,
        username TEXT,
        session_id TEXT,
        question TEXT,
        status TEXT NOT NULL,
        tools_used TEXT,
        steps_count INTEGER NOT NULL DEFAULT 0,
        budget_used INTEGER NOT NULL DEFAULT 0,
        duration_ms INTEGER NOT NULL DEFAULT 0,
        answer_summary TEXT,
        error TEXT,
        trace_id TEXT,
        created_at DATETIME NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_ai_task_session ON ai_task(session_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_ai_step_task ON ai_execution_step(task_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_ai_trajectory_session ON ai_trajectory(session_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_ai_skill_exec_skill ON ai_skill_execution(skill_name, created_at)",
)


def ensure_ai_platform_tables() -> None:
    """幂等创建 AI 平台表与索引（与业务表共用主库，便于按 user_id 审计与隔离）。"""
    with engine.begin() as conn:
        for ddl in AI_PLATFORM_DDL:
            conn.execute(text(ddl))
