"""
Skill Runner：按 SKILL.md 约束执行一个技能（作用域工具白名单 + 预算 + 审计 + 评测日志）。

==================== 执行边界 ====================
1. 身份：actor 来自服务端 JWT（ContextVar），技能权限按 allowed_roles 校验；
2. 工具白名单：只有 SKILL.md 的 tools 字段声明的工具会被绑定给模型，模型即使伪造
   其他工具调用也会在进入 ToolRegistry 前被拒绝；
3. 权限矩阵：每个工具调用仍经 ToolRegistry.invoke -> authorize_tool，与普通 Agent 共用
   TOOL_CAPABILITIES 与 ai_tool_audit，技能不能放大任何工具权限；
4. 预算：BudgetGuard 使用技能的 max_steps 与全局超时，防止模型反复调用工具；
5. 观测：执行结果写入 ai_skill_execution，供 /agent/skills/eval/summary 聚合评测。

==================== 引擎说明 ====================
Skill 是 SOP 类任务，独立执行时使用轻量 ReAct 循环（模型 -> 工具 -> 观察 -> 结论），
不新建另一套状态机；/agent/chat 指定 skill 时则固定路由到 LangGraphEngine，
复用主管 StateGraph、Checkpointer 与人工审批。两条路径共享同一 SkillRegistry、
同一权限矩阵与同一执行日志表。
"""

from __future__ import annotations

import time
from uuid import uuid4

from langchain_core.messages import ToolMessage
from langchain_core.tools import StructuredTool

from agent.context import current_actor, reset_agent_context, set_agent_context
from agent.harness.budget import BudgetGuard
from agent.llm import get_llm
from agent.skills.evaluation import record_execution
from agent.skills.models import SkillNotFoundError, SkillPermissionError, SkillSpec
from agent.skills.registry import SkillRegistry, get_skill_registry
from core.config import settings


class SkillRunError(RuntimeError):
    """技能执行过程中的模型/工具/预算异常。"""


def _truncate(text: object, limit: int = 300) -> str:
    flat = str(text or "").replace("\n", " ").strip()
    return flat[:limit] + "..." if len(flat) > limit else flat


def build_skill_prompt(skill: SkillSpec) -> str:
    """把 SKILL.md 元信息与操作手册拼成 Skill 执行者的 system prompt。"""
    tool_lines = "\n".join(f"- `{name}`" for name in skill.tools)
    return f"""你是「{skill.title}」技能执行专家（skill: {skill.name}@{skill.version}）。

技能说明：{skill.description}

## 技能操作手册
{skill.instructions}

## 授权工具（只能使用以下工具）
{tool_lines}

## 执行约束
1. 只能调用上方列出的工具，不要尝试调用未授权工具或编造工具结果。
2. 必须基于工具真实返回的数据回答；数据不足时说明缺口并给出下一步人工处理建议。
3. 工具调用失败或被权限拒绝时，如实说明原因，可改用其他已授权工具。
4. 最终输出简洁、结构化的中文结论（可使用 Markdown 表格 / 列表）。"""


class SkillRunner:
    """技能执行器（可注入 llm 与 registry 以便离线测试）。"""

    def __init__(self, registry: SkillRegistry | None = None, llm=None):
        self.registry = registry or get_skill_registry()
        self._llm = llm

    def _build_tools(self, skill: SkillSpec) -> tuple[list, list[str]]:
        """按 Skill 声明构造作用域工具列表（本地 @tool 直接复用 schema，远程 MCP 包装为 StructuredTool）。"""
        tool_registry = self.registry.tool_registry
        local_by_name = {tool.name: tool for tool in tool_registry.local_tools()}
        lc_tools: list = []
        names: list[str] = []
        for binding in self.registry.resolve_tools(skill):
            if not binding.available:
                continue
            if binding.source == "local":
                tool_obj = local_by_name.get(binding.name)
                if tool_obj is None:
                    continue
                lc_tools.append(tool_obj)
                names.append(binding.name)
                continue

            async def _remote_call(_name: str = binding.name, **kwargs):
                return await tool_registry.invoke(_name, kwargs)

            lc_tools.append(StructuredTool.from_function(
                coroutine=_remote_call,
                name=binding.name,
                description=binding.description or binding.name,
                args_schema=binding.input_schema or {"type": "object", "properties": {}},
            ))
            names.append(binding.name)
        return lc_tools, names

    async def run(
        self,
        skill_name: str,
        question: str,
        actor,
        *,
        session_id: str | None = None,
    ) -> dict:
        """执行技能：校验权限 -> 绑定工具 -> ReAct 循环 -> 记录日志 -> 返回结构化结果。"""
        started = time.perf_counter()
        trace_id = uuid4().hex
        execution_id = f"skill-{trace_id[:16]}"
        skill = self.registry.get(skill_name)
        if skill is None:
            raise SkillNotFoundError(f"技能[{skill_name}]不存在或未通过校验")
        reason = self.registry.permission_reason(skill, actor)
        if reason:
            record_execution(
                execution_id=execution_id, skill_name=skill.name, skill_version=skill.version,
                user_id=getattr(actor, "user_id", None), username=getattr(actor, "username", None),
                session_id=session_id or getattr(actor, "session_id", None),
                question=question, status="denied", error=reason, trace_id=trace_id,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            raise SkillPermissionError(reason)

        effective_session = session_id or getattr(actor, "session_id", None)
        ctx_token = None
        if current_actor() is None:
            ctx_token = set_agent_context(actor)

        budget = BudgetGuard(
            max_steps=skill.max_steps,
            max_seconds=settings.agent_chat_timeout_seconds,
        )
        steps: list[dict] = []
        tools_used: list[str] = []
        status = "done"
        answer = ""
        error = ""
        try:
            lc_tools, tool_names = self._build_tools(skill)
            llm = self._llm or get_llm()
            bound = llm.bind_tools(lc_tools) if lc_tools else llm
            messages: list = [
                {"role": "system", "content": build_skill_prompt(skill)},
                {"role": "user", "content": question},
            ]
            tool_registry = self.registry.tool_registry
            while True:
                if not budget.allow_step():
                    raise SkillRunError(f"技能[{skill.name}]执行步数超限（max_steps={skill.max_steps}）")
                reply = await bound.ainvoke(messages)
                tool_calls = getattr(reply, "tool_calls", None) or []
                if not tool_calls:
                    content = reply.content if isinstance(reply.content, str) else str(reply.content or "")
                    budget.consume_tokens(len(content))
                    answer = content
                    break
                messages.append(reply)
                for call in tool_calls:
                    name = str(call.get("name") or "")
                    args = call.get("args") or {}
                    call_id = str(call.get("id") or "")
                    begin = time.perf_counter()
                    call_status = "done"
                    if name not in skill.tools:
                        result = f"工具[{name}]不在技能[{skill.name}]的授权工具白名单内，已拒绝"
                        call_status = "denied"
                    elif name not in tool_names:
                        result = f"工具[{name}]在当前环境不可用（未注册或未绑定调用器）"
                        call_status = "error"
                    else:
                        try:
                            result = await tool_registry.invoke(name, args if isinstance(args, dict) else {})
                            if name not in tools_used:
                                tools_used.append(name)
                        except PermissionError as exc:
                            result = str(exc)
                            call_status = "denied"
                        except Exception as exc:  # 工具业务异常回填给模型，让它换路径或如实说明
                            result = f"工具[{name}]执行失败: {exc}"
                            call_status = "error"
                    budget.consume_tokens(len(str(result)))
                    steps.append({
                        "index": len(steps) + 1,
                        "tool": name,
                        "args": args if isinstance(args, dict) else {},
                        "status": call_status,
                        "result": _truncate(result),
                        "durationMs": int((time.perf_counter() - begin) * 1000),
                    })
                    messages.append(ToolMessage(content=str(result), tool_call_id=call_id, name=name or "tool"))
        except Exception as exc:
            status = "error"
            error = str(exc)
            raise SkillRunError(error) from exc
        finally:
            duration_ms = int((time.perf_counter() - started) * 1000)
            record_execution(
                execution_id=execution_id, skill_name=skill.name, skill_version=skill.version,
                user_id=getattr(actor, "user_id", None), username=getattr(actor, "username", None),
                session_id=effective_session, question=question, status=status,
                tools_used=tools_used, steps_count=len(steps), budget_used=budget.used_steps,
                duration_ms=duration_ms, answer_summary=_truncate(answer, 500), error=error,
                trace_id=trace_id,
            )
            if ctx_token is not None:
                reset_agent_context(ctx_token)

        return {
            "executionId": execution_id,
            "traceId": trace_id,
            "skill": {
                "name": skill.name, "title": skill.title,
                "version": skill.version, "definitionHash": skill.definition_hash,
            },
            "status": status,
            "answer": answer,
            "toolsUsed": tools_used,
            "steps": steps,
            "budget": budget.snapshot(),
            "durationMs": int((time.perf_counter() - started) * 1000),
        }


_RUNNER: SkillRunner | None = None


def get_skill_runner() -> SkillRunner:
    """返回进程内共享的 SkillRunner（routers/skills.py 与测试可替换）。"""
    global _RUNNER
    if _RUNNER is None:
        _RUNNER = SkillRunner()
    return _RUNNER


def set_skill_runner(runner: SkillRunner | None) -> None:
    global _RUNNER
    _RUNNER = runner
