"""统一监控与执行审计测试：指标聚合、轨迹查询与管理员权限边界。"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import text

from core.database import SessionLocal
from core.exceptions import AuthError, ForbiddenError
from core.security import create_access_token
from routers import observability

ADMIN = SimpleNamespace(user_id=1, username="admin", role="admin")


def test_summary_and_trace_detail():
    """ai_task / ai_execution_step / ai_trajectory / ai_tool_audit 聚合口径正确。"""
    trace = "trace-" + uuid4().hex[:12]
    task = "task-" + uuid4().hex[:12]
    with SessionLocal() as db:
        db.execute(text("""
            INSERT INTO ai_task (task_id, session_id, user_id, question, engine, status, trace_id, created_at, updated_at)
            VALUES (:t, 's1', 1, '查库存', 'langgraph', 'done', :tr, :now, :now)
        """), {"t": task, "tr": trace, "now": datetime.now()})
        db.execute(text("""
            INSERT INTO ai_execution_step (task_id, seq, type, agent, status, text, tool, duration, engine, created_at)
            VALUES (:t, 1, 'tool', 'inventory_agent', 'done', '查询', 'query_inventory', 0.25, 'langgraph', :now)
        """), {"t": task, "now": datetime.now()})
        db.execute(text("""
            INSERT INTO ai_trajectory (trace_id, task_id, session_id, engine, route, budget_used, summary, created_at)
            VALUES (:tr, :t, 's1', 'langgraph', 'sop', 12, '[]', :now)
        """), {"tr": trace, "t": task, "now": datetime.now()})
        db.execute(text("""
            INSERT INTO ai_tool_audit (user_id, username, tool_name, capability, risk_level, allowed, reason)
            VALUES (1, 'admin', 'query_inventory', 'inventory_query', 'read', 1, 'ok'),
                   (1, 'admin', 'unregistered_tool', 'unregistered', 'read', 0, '未登记')
        """))
        db.commit()

    report = observability.summary(admin=ADMIN)
    assert report["tasks"]["total"] >= 1
    assert report["tasks"]["successRate"] > 0
    assert any(e["engine"] == "langgraph" for e in report["engines"])
    assert report["steps"]["total"] >= 1
    assert report["steps"]["avgDuration"] > 0
    assert report["toolAudit"]["denied"] >= 1
    assert report["budget"]["maxUsed"] >= 12

    detail = observability.trace_detail(trace, admin=ADMIN)
    assert detail["found"] is True
    assert detail["trajectory"]["taskId"] == task
    assert any(s["tool"] == "query_inventory" for s in detail["steps"])

    missing = observability.trace_detail("trace-not-exists", admin=ADMIN)
    assert missing["found"] is False and missing["steps"] == []


def test_observability_requires_admin():
    """未登录 401，普通用户 403，管理员 200。"""
    app = FastAPI()
    app.add_exception_handler(AuthError, lambda req, exc: JSONResponse(status_code=401, content={"code": 401, "msg": exc.msg}))
    app.add_exception_handler(ForbiddenError, lambda req, exc: JSONResponse(status_code=403, content={"code": 403, "msg": exc.msg}))
    app.include_router(observability.router)
    client = TestClient(app)
    url = "/agent/observability/summary"

    assert client.get(url).status_code == 401
    user_token = create_access_token(2, "user", "user")
    assert client.get(url, headers={"Authorization": "Bearer " + user_token}).status_code == 403
    admin_token = create_access_token(1, "admin", "admin")
    resp = client.get(url, headers={"Authorization": "Bearer " + admin_token})
    assert resp.status_code == 200
    assert "tasks" in resp.json()
