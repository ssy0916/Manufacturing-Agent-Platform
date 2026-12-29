"""
统一监控与执行审计（阶段 4 验收项）：AI 运行时全链路观测入口。

==================== 数据来源 ====================
- ai_task：每轮请求一条（engine / status / trace_id / user_id）；
- ai_execution_step：每个标准化 SSE 步骤一条（type / agent / status / tool / duration）；
- ai_trajectory：节点级轨迹（route / budget_used / summary）；
- ai_tool_audit：工具权限判定与拒绝记录（allowed / reason）。

==================== 安全边界 ====================
所有接口仅管理员可访问（AdminDep），普通用户 403；查询全部走只读短事务，
不写业务表，也不把模型输出或用户问题之外的敏感字段暴露到前端。
"""

from __future__ import annotations

from collections import Counter

from fastapi import APIRouter
from sqlalchemy import text

from core.database import SessionLocal
from core.deps import AdminDep

router = APIRouter(prefix="/agent/observability", tags=["AI 监控与审计"])


@router.get("/summary")
def summary(admin: AdminDep):
    """汇总任务成功率、引擎分布、步骤/工具耗时、预算消耗与权限拒绝统计。"""
    with SessionLocal() as db:
        tasks = [dict(r) for r in db.execute(text("""
            SELECT task_id, session_id, user_id, question, engine, status, trace_id, created_at
            FROM ai_task ORDER BY created_at DESC LIMIT 500
        """)).mappings()]
        steps = [dict(r) for r in db.execute(text("""
            SELECT type, agent, status, tool, duration, engine FROM ai_execution_step
        """)).mappings()]
        trajectories = [dict(r) for r in db.execute(text("""
            SELECT route, budget_used FROM ai_trajectory
        """)).mappings()]
        audits = [dict(r) for r in db.execute(text("""
            SELECT tool_name, capability, risk_level, allowed FROM ai_tool_audit
        """)).mappings()]

    total = len(tasks)
    succeeded = sum(1 for t in tasks if t["status"] in {"done", "success"})
    failed = sum(1 for t in tasks if t["status"] in {"error", "failed"})
    durations = [float(s["duration"]) for s in steps if s.get("duration") is not None]
    budgets = [int(t["budget_used"] or 0) for t in trajectories]

    return {
        "tasks": {
            "total": total,
            "succeeded": succeeded,
            "failed": failed,
            "running": total - succeeded - failed,
            "successRate": round(succeeded / total, 4) if total else 0.0,
        },
        "engines": [
            {"engine": k, "count": v} for k, v in Counter(t["engine"] for t in tasks).most_common()
        ],
        "steps": {
            "total": len(steps),
            "byType": dict(Counter(s["type"] for s in steps)),
            "byStatus": dict(Counter(s["status"] for s in steps)),
            "avgDuration": round(sum(durations) / len(durations), 3) if durations else 0.0,
        },
        "toolAudit": {
            "total": len(audits),
            "denied": sum(1 for a in audits if not int(a["allowed"] or 0)),
            "topTools": [
                {"tool": k, "count": v}
                for k, v in Counter(a["tool_name"] for a in audits).most_common(10)
            ],
        },
        "budget": {
            "avgUsed": round(sum(budgets) / len(budgets), 2) if budgets else 0.0,
            "maxUsed": max(budgets) if budgets else 0,
        },
        "recentTasks": [
            {
                "taskId": t["task_id"], "sessionId": t["session_id"],
                "engine": t["engine"], "status": t["status"],
                "question": t["question"][:120], "traceId": t["trace_id"],
                "createdAt": str(t["created_at"]),
            }
            for t in tasks[:20]
        ],
    }


@router.get("/traces/{trace_id}")
def trace_detail(trace_id: str, admin: AdminDep):
    """按 trace_id 查询单轮完整轨迹与步骤时间线，供评测复现与故障归因。"""
    with SessionLocal() as db:
        trajectory = db.execute(text("""
            SELECT trace_id, task_id, session_id, engine, route, budget_used, summary, created_at
            FROM ai_trajectory WHERE trace_id = :tid
        """), {"tid": trace_id}).mappings().first()
        if trajectory is None:
            return {"traceId": trace_id, "found": False, "trajectory": None, "steps": []}
        steps = [dict(r) for r in db.execute(text("""
            SELECT seq, type, agent, status, text, tool, duration, engine, created_at
            FROM ai_execution_step WHERE task_id = :task ORDER BY seq
        """), {"task": trajectory["task_id"]}).mappings()]
    return {
        "traceId": trace_id,
        "found": True,
        "trajectory": {
            "traceId": trajectory["trace_id"], "taskId": trajectory["task_id"],
            "sessionId": trajectory["session_id"], "engine": trajectory["engine"],
            "route": trajectory["route"], "budgetUsed": trajectory["budget_used"],
            "summary": trajectory["summary"], "createdAt": str(trajectory["created_at"]),
        },
        "steps": steps,
    }
