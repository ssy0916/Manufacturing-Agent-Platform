"""
Trajectory & Eval：全链路 trace、步骤落库与评测采样（阶段 2）。

==================== 观测口径 ====================
- ai_task：每轮请求一条（task_id / session_id / user_id / engine / status / trace_id）；
- ai_execution_step：每个标准化 step 一条，含 seq、agent、tool、status、duration；
- ai_trajectory：节点级 trace（route、预算消耗、摘要），供路由准确率、任务成功率评测集使用。
所有写入使用主库短事务，与聊天记录落库保持同一用户隔离口径。
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import text

from core.database import SessionLocal


class TrajectoryRecorder:
    """记录一次运行的节点轨迹与步骤，并支持持久化供评测复现。"""

    def __init__(self, trace_id: str):
        self.trace_id = trace_id
        self.nodes: list[dict] = []
        self.tools_used: list[str] = []  # 本轮成功调用的工具（按首次出现去重，供 Skill 执行日志使用）

    def record_node(self, name: str, trace_id: str = "", engine: str = "", detail: dict | None = None) -> None:
        self.nodes.append({
            "node": name,
            "trace_id": trace_id or self.trace_id,
            "engine": engine,
            "detail": detail or {},
            "at": datetime.now().isoformat(timespec="seconds"),
        })

    def record_step(self, task_id: str, seq: int, step: dict, engine: str) -> None:
        """把单条 SSE 步骤写入 ai_execution_step（失败不影响主流程）。"""
        tool_name = step.get("tool")
        if tool_name and step.get("status") == "done" and tool_name not in self.tools_used:
            self.tools_used.append(str(tool_name))
        try:
            with SessionLocal() as db:
                db.execute(
                    __import__("sqlalchemy").text("""
                        INSERT INTO ai_execution_step
                            (task_id, seq, type, agent, status, text, tool, duration, engine, created_at)
                        VALUES
                            (:tid, :seq, :type, :agent, :status, :text, :tool, :duration, :engine, :now)
                    """),
                    {
                        "tid": task_id, "seq": seq,
                        "type": step.get("type", ""), "agent": step.get("agent", ""),
                        "status": step.get("status", ""), "text": str(step.get("text", ""))[:500],
                        "tool": step.get("tool"), "duration": step.get("duration"),
                        "engine": engine, "now": datetime.now(),
                    },
                )
                db.commit()
        except Exception:
            # 轨迹写入失败不应破坏 SSE 主链路；聊天记录仍由 routers/agent.py 独立落库
            pass

    def persist(
        self,
        *,
        task_id: str,
        session_id: str,
        user_id: int,
        question: str,
        engine: str,
        route: str,
        status: str,
        budget_used: int,
        summary: str = "",
    ) -> None:
        """落库 ai_task 与 ai_trajectory（各一条，幂等 UPDATE 避免重复插）。"""
        now = datetime.now()
        try:
            with SessionLocal() as db:
                db.execute(text("""
                    INSERT INTO ai_task
                        (task_id, session_id, user_id, question, engine, status, trace_id, created_at, updated_at)
                    VALUES
                        (:tid, :sid, :uid, :question, :engine, :status, :trace, :now, :now)
                    ON CONFLICT(task_id) DO UPDATE SET
                        status = excluded.status, updated_at = excluded.updated_at
                """), {
                    "tid": task_id, "sid": session_id, "uid": user_id,
                    "question": question[:2000], "engine": engine, "status": status,
                    "trace": self.trace_id, "now": now,
                })
                db.execute(text("""
                    INSERT INTO ai_trajectory
                        (trace_id, task_id, session_id, engine, route, budget_used, summary, created_at)
                    VALUES
                        (:trace, :tid, :sid, :engine, :route, :budget, :summary, :now)
                    ON CONFLICT(trace_id) DO UPDATE SET
                        summary = excluded.summary, budget_used = excluded.budget_used
                """), {
                    "trace": self.trace_id, "tid": task_id, "sid": session_id,
                    "engine": engine, "route": route, "budget": budget_used,
                    "summary": json.dumps(self.nodes, ensure_ascii=False)[:4000] or summary[:1000],
                    "now": now,
                })
                db.commit()
        except Exception:
            pass
