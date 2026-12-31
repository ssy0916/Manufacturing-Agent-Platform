"""
Skill Registry：SKILL.md 的自动发现、结构校验、工具绑定、权限判定与任务匹配。

==================== 与 ToolRegistry 的关系 ====================
ToolRegistry 回答「有哪些原子工具、怎么调用、权限如何」；
SkillRegistry 回答「有哪些业务技能、每个技能允许用哪些工具、谁可以用」。

Skill 声明的每个工具都会在加载时到 ToolRegistry 解析并二次校验：
1. 工具必须已注册（本地 @tool 或远程 MCP 工具）；
2. 工具必须已登记 agent/permissions.py::TOOL_CAPABILITIES，未登记默认拒绝。
校验失败的 Skill 不进入可用清单，错误随 /agent/skills/reload 返回，便于排查。

==================== 动态加载 ====================
- 启动时首次访问自动 discover；
- get/list/match 前调用 refresh()，通过目录指纹（路径 + mtime + size）判断 SKILL.md
  是否变化，变化时整表热替换；执行中的 SkillSpec 为不可变对象，不受热更新影响；
- POST /agent/skills/reload 可强制重新扫描内置目录与配置的自定义目录（SKILLS_DIR）。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from agent.permissions import capability_for
from agent.skills.loader import discover_skill_files, discover_skills
from agent.skills.models import SkillSpec, ToolBinding

BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "builtin"
FASTAPI_ROOT = Path(__file__).resolve().parents[2]


def custom_skill_dirs() -> list[Path]:
    """读取 SKILLS_DIR（逗号分隔，相对路径基于 fastapi/ 目录）并返回存在的目录。"""
    try:
        from core.config import settings
    except Exception:  # 配置不可用时仅使用内置技能，避免影响测试/脚本导入
        return []
    raw = str(getattr(settings, "skills_dir", "") or "").strip()
    if not raw:
        return []
    dirs: list[Path] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        path = Path(part)
        if not path.is_absolute():
            path = FASTAPI_ROOT / path
        dirs.append(path)
    return dirs


def default_skill_roots() -> list[tuple[Path, str]]:
    """默认根目录：内置 skills/builtin + 配置的自定义根目录（自定义同名技能不可覆盖内置技能）。"""
    roots: list[tuple[Path, str]] = [(BUILTIN_SKILLS_DIR, "builtin")]
    for path in custom_skill_dirs():
        roots.append((path, "custom"))
    return roots


class SkillRegistry:
    """进程内 Skill 目录：发现、校验、热更新、权限与匹配。"""

    def __init__(self, tool_registry=None, roots: list[tuple[Path, str]] | None = None):
        self._tool_registry = tool_registry
        self._roots = list(roots) if roots is not None else None
        self._lock = threading.RLock()
        self._skills: dict[str, SkillSpec] = {}
        self._errors: list[dict] = []
        self._fingerprint: tuple = ()
        self.reload()

    # ---------- 根目录与工具注册表 ----------
    @property
    def roots(self) -> list[tuple[Path, str]]:
        return list(self._roots) if self._roots is not None else default_skill_roots()

    @property
    def tool_registry(self):
        if self._tool_registry is None:
            # 默认工具目录：16 个本地 @tool + 6 个远程 MCP 工具（不触发任何网络请求）
            from agent.domain.catalog import domain_registry

            self._tool_registry = domain_registry()
        return self._tool_registry

    # ---------- 发现 / 校验 / 热更新 ----------
    def _calc_fingerprint(self) -> tuple:
        items: list[tuple[str, int, int]] = []
        for root, _source in self.roots:
            for path in discover_skill_files(root):
                try:
                    stat = path.stat()
                except OSError:
                    continue
                items.append((str(path), stat.st_mtime_ns, stat.st_size))
        return tuple(items)

    def _validate_tools(self, spec: SkillSpec) -> list[str]:
        problems: list[str] = []
        registry = self.tool_registry
        for tool_name in spec.tools:
            if registry.get(tool_name) is None:
                problems.append(f"工具[{tool_name}]未在 ToolRegistry 注册")
                continue
            capability, _risk, _confirm = capability_for(tool_name)
            if capability == "unknown":
                problems.append(f"工具[{tool_name}]未登记 AI 权限矩阵 TOOL_CAPABILITIES")
        return problems

    def reload(self) -> dict[str, Any]:
        """重新扫描全部根目录，整表替换；返回加载摘要与错误列表。"""
        with self._lock:
            discovered, errors = discover_skills(self.roots)
            valid: list[SkillSpec] = []
            for spec in discovered:
                problems = self._validate_tools(spec)
                if problems:
                    errors.append({"path": spec.path, "error": "；".join(problems)})
                    continue
                valid.append(spec)
            self._skills = {spec.name: spec for spec in valid}
            self._errors = errors
            self._fingerprint = self._calc_fingerprint()
            return {
                "total": len(valid),
                "skills": [spec.name for spec in valid],
                "errors": list(errors),
                "roots": [{"path": str(path), "source": source} for path, source in self.roots],
            }

    def refresh(self) -> bool:
        """目录指纹变化时自动热加载；返回是否发生了重载。"""
        if self._calc_fingerprint() == self._fingerprint:
            return False
        self.reload()
        return True

    # ---------- 查询 ----------
    @property
    def errors(self) -> list[dict]:
        with self._lock:
            return list(self._errors)

    def get(self, name: str) -> SkillSpec | None:
        self.refresh()
        with self._lock:
            return self._skills.get(name)

    def list_skills(self) -> list[SkillSpec]:
        self.refresh()
        with self._lock:
            return [self._skills[key] for key in sorted(self._skills)]

    def summary(self) -> dict[str, Any]:
        skills = self.list_skills()
        return {
            "total": len(skills),
            "skills": [spec.name for spec in skills],
            "errors": self.errors,
            "roots": [{"path": str(path), "source": source} for path, source in self.roots],
        }

    # ---------- 工具绑定与权限 ----------
    def resolve_tools(self, skill: SkillSpec) -> list[ToolBinding]:
        """把 Skill 声明的工具名解析为绑定描述（本地 @tool / 远程 MCP 工具）。"""
        registry = self.tool_registry
        bindings: list[ToolBinding] = []
        for name in skill.tools:
            spec = registry.get(name)
            if spec is None:
                bindings.append(ToolBinding(name=name, available=False))
                continue
            bindings.append(ToolBinding(
                name=spec.name,
                description=spec.description,
                source=spec.source,
                server=spec.server,
                capability=spec.capability,
                risk=spec.risk,
                confirmation_required=spec.confirmation_required,
                available=True,
                input_schema=dict(spec.input_schema or {}),
            ))
        return bindings

    def describe(self, skill: SkillSpec, *, role: str | None = None,
                 include_instructions: bool = False) -> dict[str, Any]:
        """输出技能元信息 + 工具绑定（source=local/mcp 一目了然）。"""
        bindings = self.resolve_tools(skill)
        data = skill.to_dict(include_instructions=include_instructions)
        data["tools"] = [binding.to_dict() for binding in bindings]
        data["toolNames"] = list(skill.tools)
        data["mcpTools"] = [binding.name for binding in bindings if binding.is_mcp]
        data["localTools"] = [binding.name for binding in bindings if binding.source == "local"]
        data["allowed"] = (role in skill.allowed_roles) if role is not None else None
        return data

    def permission_reason(self, skill: SkillSpec, actor) -> str | None:
        """返回拒绝原因；None 表示当前身份可以使用该技能。"""
        if actor is None or getattr(actor, "user_id", None) is None:
            return "缺少服务端登录身份，已拒绝使用 Skill"
        role = getattr(actor, "role", "")
        if role not in skill.allowed_roles:
            return f"角色[{role}]无权使用技能[{skill.name}]，允许角色: {', '.join(skill.allowed_roles)}"
        return None

    def can_use(self, skill: SkillSpec, actor) -> bool:
        return self.permission_reason(skill, actor) is None

    # ---------- Skill Discovery：按问题匹配技能 ----------
    def match(self, question: str, *, top_k: int = 3, role: str | None = None) -> list[dict[str, Any]]:
        """基于关键词的确定性匹配（不调用 LLM，便于评测复现）。"""
        text = str(question or "").lower()
        scored: list[dict[str, Any]] = []
        if not text.strip():
            return scored
        for skill in self.list_skills():
            if role is not None and role not in skill.allowed_roles:
                continue
            score = 0.0
            hits: list[str] = []
            for keyword in skill.keywords:
                key = keyword.lower()
                if key and key in text:
                    score += 1 + min(len(key), 4) * 0.25
                    hits.append(keyword)
            for tag in skill.tags:
                tag_key = tag.lower()
                if len(tag_key) >= 2 and tag_key in text and tag_key not in hits:
                    score += 0.5
                    hits.append(tag)
            if skill.title.lower() in text:
                score += 1.5
            if score > 0:
                scored.append({"skill": skill, "score": round(score, 2), "hits": hits})
        scored.sort(key=lambda item: (-item["score"], item["skill"].name))
        return scored[:max(1, top_k)]


_REGISTRY: SkillRegistry | None = None
_REGISTRY_LOCK = threading.Lock()


def get_skill_registry() -> SkillRegistry:
    """返回进程内共享的 SkillRegistry（工具目录复用 domain_registry）。"""
    global _REGISTRY
    if _REGISTRY is None:
        with _REGISTRY_LOCK:
            if _REGISTRY is None:
                _REGISTRY = SkillRegistry()
    return _REGISTRY


def reset_skill_registry() -> None:
    """测试或热配置变更后重置进程共享实例。"""
    global _REGISTRY
    with _REGISTRY_LOCK:
        _REGISTRY = None


__all__ = [
    "BUILTIN_SKILLS_DIR",
    "SkillRegistry",
    "custom_skill_dirs",
    "default_skill_roots",
    "get_skill_registry",
    "reset_skill_registry",
]
