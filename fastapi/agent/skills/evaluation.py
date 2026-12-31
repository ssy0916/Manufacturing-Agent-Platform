"""
Skill 执行日志与效果评估：落库 ai_skill_execution 并聚合成功率 / 耗时 / 工具使用。

==================== 观测口径 ====================
- 每次技能执行（独立 /run 或 /agent/chat 指定 skill）写一条记录；
- status: done（正常完成）/ error（模型或工具异常）/ denied（权限拒绝）；
- tools_used 记录实际成功调用的工具名（按调用顺序去重），用于统计工具偏好；
- 所有写库异常都被吞掉，不阻断主链路；查询走只读短事务。
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime

from sqlalchemy import text

from core.database import ReadSessionLocal, SessionLocal


def record_execution(
    *,
    execution_id: str,
    skill_name: str,
    skill_version: str = "",
    user_id: int | None = None,
    username: str | None = None,
    session_id: str | None = None,
    question: str = "",
    status: str = "done",
    tools_used: list[str] | None = None,
    steps_count: int = 0,
    budget_used: int = 0,
    duration_ms: int = 0,
    answer_summary: str = "",
    error: str = "",
    trace_id: str = "",
) -> None:
    """写入一条 Skill 执行记录（失败不影响主流程）。"""
    try:
        with SessionLocal() as db:
            db.execute(
                text("""
                    INSERT INTO ai_skill_execution
                        (execution_id, skill_name, skill_version, user_id, username, session_id,
                         question, status, tools_used, steps_count, budget_used, duration_ms,
                         answer_summary, error, trace_id, created_at)
                    VALUES
                        (:eid, :skill, :ver, :uid, :uname, :sid,
                         :question, :status, :tools, :steps, :budget, :duration,
                         :summary, :error, :trace, :now)
                """),
                {
                    "eid": execution_id,
                    "skill": skill_name,
                    "ver": skill_version,
                    "uid": user_id,
                    "uname": username,
                    "sid": session_id,
                    "question": str(question or "")[:2000],
                    "status": status,
                    "tools": json.dumps(list(tools_used or []), ensure_ascii=False),
                    "steps": int(steps_count or 0),
                    "budget": int(budget_used or 0),
                    "duration": int(duration_ms or 0),
                    "summary": str(answer_summary or "")[:1000],
                    "error": str(error or "")[:1000],
                    "trace": trace_id,
                    "now": datetime.now(),
                },
            )
            db.commit()
    except Exception:
        pass


def _aggregate(rows: list[dict]) -> dict:
    total = len(rows)
    succeeded = sum(1 for row in rows if row["status"] == "done")
    failed = sum(1 for row in rows if row["status"] == "error")
    denied = sum(1 for row in rows if row["status"] == "denied")
    durations = [int(row["duration_ms"] or 0) for row in rows]
    steps = [int(row["steps_count"] or 0) for row in rows]
    tool_counter: Counter = Counter()
    for row in rows:
        try:
            tools = json.loads(row["tools_used"] or "[]")
        except (TypeError, ValueError):
            tools = []
        tool_counter.update(str(tool) for tool in tools)
    return {
        "total": total,
        "succeeded": succeeded,
        "failed": failed,
        "denied": denied,
        "successRate": round(succeeded / total, 4) if total else 0.0,
        "avgDurationMs": round(sum(durations) / total, 1) if total else 0.0,
        "avgSteps": round(sum(steps) / total, 2) if total else 0.0,
        "toolUsage": [{"tool": name, "count": count} for name, count in tool_counter.most_common()],
    }


def skill_stats(skill_name: str | None = None) -> dict:
    """聚合单个技能或全部技能的执行效果（供评测与监控面板展示）。"""
    sql = """
        SELECT skill_name, status, duration_ms, steps_count, tools_used
        FROM ai_skill_execution
    """
    params: dict = {}
    if skill_name:
        sql += " WHERE skill_name = :skill"
        params["skill"] = skill_name
    sql += " ORDER BY created_at DESC LIMIT 2000"
    with ReadSessionLocal() as db:
        rows = [dict(row) for row in db.execute(text(sql), params).mappings()]

    overall = _aggregate(rows)
    by_skill: dict[str, list[dict]] = {}
    for row in rows:
        by_skill.setdefault(row["skill_name"], []).append(row)
    skills = []
    for name in sorted(by_skill):
        agg = _aggregate(by_skill[name])
        skills.append({
            "skill": name,
            "total": agg["total"],
            "succeeded": agg["succeeded"],
            "failed": agg["failed"],
            "denied": agg["denied"],
            "successRate": agg["successRate"],
            "avgDurationMs": agg["avgDurationMs"],
            "avgSteps": agg["avgSteps"],
        })
    return {"skill": skill_name or "all", **overall, "skills": skills}


def recent_executions(skill_name: str | None = None, limit: int = 20) -> list[dict]:
    """最近执行记录（管理员审计视图）。"""
    sql = """
        SELECT execution_id, skill_name, skill_version, user_id, username, session_id,
               question, status, tools_used, steps_count, budget_used, duration_ms,
               answer_summary, error, trace_id, created_at
        FROM ai_skill_execution
    """
    params: dict = {"limit": max(1, min(int(limit or 20), 100))}
    if skill_name:
        sql += " WHERE skill_name = :skill"
        params["skill"] = skill_name
    sql += " ORDER BY created_at DESC LIMIT :limit"
    with ReadSessionLocal() as db:
        rows = db.execute(text(sql), params).mappings().all()
    result = []
    for row in rows:
        try:
            tools_used = json.loads(row["tools_used"] or "[]")
        except (TypeError, ValueError):
            tools_used = []
        result.append({
            "executionId": row["execution_id"],
            "skill": row["skill_name"],
            "version": row["skill_version"],
            "userId": row["user_id"],
            "username": row["username"],
            "sessionId": row["session_id"],
            "question": row["question"],
            "status": row["status"],
            "toolsUsed": tools_used,
            "stepsCount": row["steps_count"],
            "budgetUsed": row["budget_used"],
            "durationMs": row["duration_ms"],
            "answerSummary": row["answer_summary"],
            "error": row["error"],
            "traceId": row["trace_id"],
            "createdAt": str(row["created_at"]),
        })
    return result
