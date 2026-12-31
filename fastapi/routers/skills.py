"""
Skill 工程化接口：发现 / 详情 / 匹配 / 动态重载 / 作用域执行 / 效果评估。

==================== 与 /agent/chat 的关系 ====================
- GET  /agent/skills                    登录用户查看可用 Skill（含工具绑定与角色可见性）
- GET  /agent/skills/{name}             单个 Skill 详情（含 SKILL.md 操作手册）
- POST /agent/skills/match              Skill Discovery：按问题关键词匹配技能
- POST /agent/skills/reload             管理员强制重新扫描 SKILL.md（动态加载）
- POST /agent/skills/{name}/run         按 Skill 约束执行（工具白名单 + 权限矩阵 + 预算）
- GET  /agent/skills/eval/summary       管理员查看执行效果评估（成功率/耗时/工具使用）
- GET  /agent/skills/executions         管理员查看最近执行日志
- GET  /agent/skills/{name}/stats       管理员查看单个 Skill 的评估统计

Skill 独立执行走 SkillRunner；/agent/chat 传入可选 skill 参数时走 LangGraphEngine 并注入
Skill 上下文，两条路径共享同一注册表、权限矩阵与 ai_skill_execution 日志表。
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from agent.context import AgentActor, reset_agent_context, set_agent_context
from agent.skills import (
    SkillNotFoundError,
    SkillPermissionError,
    SkillRunError,
    get_skill_registry,
    get_skill_runner,
    recent_executions,
    skill_stats,
)
from core.config import settings
from core.deps import AdminDep, LoginUserDep
from core.request_auth import reset_authorization, set_authorization
from core.response import fail, ok
from schemas.vo import SkillMatchRequest, SkillRunRequest

router = APIRouter(prefix="/agent/skills", tags=["AI Skill 工程化"])


def _actor_from(login_user, request: Request, session_id: str | None = None) -> AgentActor:
    """从已认证的登录用户构造不可由模型改写的 AgentActor（身份只来自服务端 JWT）。"""
    return AgentActor(
        user_id=int(login_user.userId),
        username=(
            (getattr(login_user.user, "userName", None) if login_user.user else None)
            or getattr(login_user, "userName", None)
            or str(login_user.userId)
        ),
        role=login_user.role or "user",
        session_id=session_id,
        authorization=request.headers.get(settings.token_header, ""),
    )


@router.get("")
def list_skills(login_user: LoginUserDep):
    """列出全部已加载 Skill 的元信息、工具绑定与当前角色是否可用。"""
    registry = get_skill_registry()
    skills = [registry.describe(spec, role=login_user.role) for spec in registry.list_skills()]
    return ok({"total": len(skills), "skills": skills, "errors": registry.errors})


@router.post("/reload")
def reload_skills(_: AdminDep):
    """管理员强制重新发现并校验 SKILL.md（热更新注册表）。"""
    summary = get_skill_registry().reload()
    return ok(summary, "Skill 已重新加载")


@router.post("/match")
def match_skills(body: SkillMatchRequest, login_user: LoginUserDep):
    """按问题关键词匹配最合适的 Skill（确定性评分，不调用 LLM）。"""
    registry = get_skill_registry()
    hits = registry.match(body.question, top_k=body.topK, role=login_user.role)
    return ok({
        "query": body.question,
        "matches": [
            {
                "score": item["score"],
                "hits": item["hits"],
                "skill": registry.describe(item["skill"], role=login_user.role),
            }
            for item in hits
        ],
    })


@router.get("/eval/summary")
def eval_summary(_: AdminDep, skill: str | None = Query(default=None, max_length=64)):
    """管理员查看 Skill 执行效果评估（可按 skill 过滤）。"""
    return ok(skill_stats(skill))


@router.get("/executions")
def list_executions(
    _: AdminDep,
    skill: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=20, ge=1, le=100),
):
    """管理员查看最近 Skill 执行日志（含工具使用与错误信息）。"""
    return ok({"executions": recent_executions(skill, limit)})


@router.get("/{name}")
def get_skill(name: str, login_user: LoginUserDep):
    """查看单个 Skill 的详情（含 SKILL.md 操作手册正文与工具绑定）。"""
    registry = get_skill_registry()
    spec = registry.get(name)
    if spec is None:
        return fail(404, f"技能[{name}]不存在或未通过校验")
    return ok(registry.describe(spec, role=login_user.role, include_instructions=True))


@router.post("/{name}/run")
async def run_skill(name: str, body: SkillRunRequest, request: Request, login_user: LoginUserDep):
    """独立执行 Skill：作用域工具白名单 + 权限矩阵 + 预算控制，执行结果写入评测日志。"""
    actor = _actor_from(login_user, request, body.sessionId)
    ctx_token = set_agent_context(actor)
    auth_token = set_authorization(actor.authorization)
    try:
        result = await get_skill_runner().run(name, body.question, actor, session_id=body.sessionId)
        return ok(result, "技能执行完成")
    except SkillNotFoundError as exc:
        return fail(404, str(exc))
    except SkillPermissionError as exc:
        return fail(403, str(exc))
    except SkillRunError as exc:
        return fail(500, f"技能执行失败: {exc}")
    except Exception as exc:  # 兜底：不向调用方暴露堆栈
        return fail(500, f"技能执行失败: {exc}")
    finally:
        reset_agent_context(ctx_token)
        reset_authorization(auth_token)


@router.get("/{name}/stats")
def skill_detail_stats(name: str, _: AdminDep):
    """管理员查看单个 Skill 的执行统计（成功率、平均耗时、工具使用）。"""
    return ok(skill_stats(name))
