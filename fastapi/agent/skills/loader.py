"""
SKILL.md 加载器：解析 YAML frontmatter + Markdown 正文，扫描技能目录。

==================== SKILL.md 约定 ====================
一个 Skill 是一个目录，目录下必须有 SKILL.md，目录名即技能 name：

    skills/
      builtin/
        inventory-analysis/
          SKILL.md

frontmatter 字段：
- name（必填）：小写字母/数字/连字符，必须与目录名一致；
- title（必填）：中文展示名；
- description（必填）：面向调度与用户的能力说明；
- version（可选，默认 1.0.0）；
- keywords（可选）：任务匹配关键词列表，用于 Skill Discovery；
- tools（必填，非空）：允许使用的工具名（本地 @tool 或远程 MCP 工具）；
- allowed_roles（可选，默认 [admin, user]）：允许使用该技能的角色；
- max_steps（可选，默认 8，范围 1~50）：单次执行最大推理步数；
- tags（可选）：分类标签。

加载器只做「结构校验」；工具是否已在 ToolRegistry / 权限矩阵登记，由 SkillRegistry
在发现阶段结合 ToolRegistry 二次校验（未登记工具的技能不加载，避免越权工具被误暴露）。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Iterable

import yaml

from agent.skills.models import SkillSpec, SkillValidationError

SKILL_FILENAME = "SKILL.md"
_NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,48}$")
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)
_VALID_ROLES = {"admin", "user"}


def _as_str_tuple(value, field_name: str, *, required: bool = False) -> tuple[str, ...]:
    """把 frontmatter 的字符串或列表字段归一化为去重后的字符串元组。"""
    if value is None:
        if required:
            raise SkillValidationError(f"缺少必填字段 {field_name}")
        return ()
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",") if part.strip()]
    elif isinstance(value, Iterable) and not isinstance(value, (dict, bytes)):
        items = [str(part).strip() for part in value if str(part).strip()]
    else:
        raise SkillValidationError(f"字段 {field_name} 必须是字符串或字符串列表")
    deduped: list[str] = []
    for item in items:
        if item not in deduped:
            deduped.append(item)
    if required and not deduped:
        raise SkillValidationError(f"字段 {field_name} 不能为空")
    return tuple(deduped)


def parse_skill_text(text: str, *, path: Path | None = None, source: str = "builtin") -> SkillSpec:
    """解析单份 SKILL.md 文本并做结构校验。"""
    raw = text.lstrip("\ufeff")
    match = _FRONTMATTER_RE.match(raw)
    if match is None:
        raise SkillValidationError("缺少 YAML frontmatter（文件必须以 --- 开头并以 --- 结束头部）")
    meta_raw, body = match.group(1), match.group(2).strip()
    try:
        meta = yaml.safe_load(meta_raw) or {}
    except yaml.YAMLError as exc:
        raise SkillValidationError(f"frontmatter YAML 解析失败: {exc}") from exc
    if not isinstance(meta, dict):
        raise SkillValidationError("frontmatter 必须是键值映射")

    name = str(meta.get("name") or "").strip()
    if not _NAME_RE.match(name):
        raise SkillValidationError("name 必须匹配 ^[a-z][a-z0-9-]{1,48}$")
    if path is not None and path.parent.name != name:
        raise SkillValidationError(f"目录名[{path.parent.name}]与技能 name[{name}]不一致")

    title = str(meta.get("title") or "").strip()
    description = str(meta.get("description") or "").strip()
    if not title:
        raise SkillValidationError("缺少必填字段 title")
    if not description:
        raise SkillValidationError("缺少必填字段 description")
    if not body:
        raise SkillValidationError("SKILL.md 正文（操作手册）不能为空")

    tools = _as_str_tuple(meta.get("tools"), "tools", required=True)
    keywords = _as_str_tuple(meta.get("keywords"), "keywords")
    tags = _as_str_tuple(meta.get("tags"), "tags")
    allowed_roles = _as_str_tuple(meta.get("allowed_roles"), "allowed_roles") or ("admin", "user")
    invalid_roles = set(allowed_roles) - _VALID_ROLES
    if invalid_roles:
        raise SkillValidationError(f"allowed_roles 含非法角色: {sorted(invalid_roles)}")

    try:
        max_steps = int(meta.get("max_steps", 8))
    except (TypeError, ValueError) as exc:
        raise SkillValidationError("max_steps 必须是整数") from exc
    if not 1 <= max_steps <= 50:
        raise SkillValidationError("max_steps 必须在 1~50 之间")

    version = str(meta.get("version") or "1.0.0").strip()
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return SkillSpec(
        name=name,
        title=title,
        description=description,
        version=version,
        instructions=body,
        tools=tools,
        keywords=keywords,
        allowed_roles=allowed_roles,
        max_steps=max_steps,
        tags=tags,
        source=source,
        path=str(path),
        definition_hash=digest,
    )


def parse_skill_file(path: Path, *, source: str = "builtin") -> SkillSpec:
    """读取并解析 SKILL.md 文件。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SkillValidationError(f"无法读取文件: {exc}") from exc
    return parse_skill_text(text, path=path, source=source)


def discover_skill_files(root: Path) -> list[Path]:
    """扫描一个技能根目录下所有一级子目录中的 SKILL.md（按目录名排序）。"""
    if not root.is_dir():
        return []
    files: list[Path] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if child.is_dir():
            candidate = child / SKILL_FILENAME
            if candidate.is_file():
                files.append(candidate)
    return files


def discover_skills(roots: list[tuple[Path, str]]) -> tuple[list[SkillSpec], list[dict]]:
    """扫描多个根目录，返回 (成功加载的技能列表, 错误列表)；单个技能失败不影响其他技能。"""
    skills: list[SkillSpec] = []
    errors: list[dict] = []
    seen: dict[str, str] = {}
    for root, source in roots:
        for path in discover_skill_files(root):
            try:
                spec = parse_skill_file(path, source=source)
            except SkillValidationError as exc:
                errors.append({"path": str(path), "error": str(exc)})
                continue
            if spec.name in seen:
                errors.append({"path": str(path), "error": f"技能[{spec.name}]重复定义，已忽略（首次出现: {seen[spec.name]}）"})
                continue
            seen[spec.name] = str(path)
            skills.append(spec)
    return skills, errors
