"""按域切流路由判定：把请求路径映射到业务域，再决定是否交给防腐层。

==================== 设计边界 ====================
- 默认 BACKEND_MODE=local：resolve_remote_domain 恒返回 None，全部请求走 FastAPI 本地实现，
  既有演示行为零回归；
- BACKEND_MODE=remote 且 BACKEND_REMOTE_DOMAINS 命中域：仅该域请求进入防腐层，
  未命中域（或 AI 运行时 /auth、/agent、/system/menu 等本地专属路径）继续走本地；
- 路由判定只负责「域归属」，不直接拼装上游地址；上游调用统一经 core/backend_adapter，
  契约翻译统一经 core/remote_contract，确保 16 个本地路由代码零改动。

==================== 前缀匹配规则 ====================
按最长前缀优先匹配，且必须落在路径段边界上（如 /wms/warehouse2 不会误判为 warehouse）。
"""

from __future__ import annotations

from core.backend_adapter import remote_domains

# 本地专属路径：AI 运行时与演示认证始终由 FastAPI 承载，即使 remote 模式也不切流
LOCAL_ONLY_PREFIXES = (
    "/auth",
    "/agent",
    "/system",
    "/docs",
    "/redoc",
    "/openapi.json",
)

# (路径前缀, 业务域)；按前缀长度降序匹配
DOMAIN_PREFIXES: tuple[tuple[str, str], ...] = (
    ("/wms/warehouse", "warehouse"),
    ("/wms/area", "warehouse"),
    ("/wms/location", "warehouse"),
    ("/wms/goods", "warehouse"),
    ("/wms/category", "warehouse"),
    ("/wms/inventory", "warehouse"),
    ("/wms/stockIn", "warehouse"),
    ("/wms/stockOut", "warehouse"),
    ("/wms/stockFreeze", "warehouse"),
    ("/wms/stats", "warehouse"),
    ("/wms/supplier", "procurement"),
    # 若反向代理把 SpringBoot 原生域路径打到 FastAPI，按同名域透传
    ("/springboot/warehouse", "warehouse"),
    ("/springboot/procurement", "procurement"),
    ("/springboot/production", "production"),
    ("/springboot/system", "system"),
)


def _segment_boundary(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def resolve_domain(path: str) -> str | None:
    """返回请求路径所属业务域；未登记或本地专属路径返回 None。"""
    clean = (path or "").rstrip("/") or "/"
    if any(_segment_boundary(clean, prefix) for prefix in LOCAL_ONLY_PREFIXES):
        return None
    for prefix, domain in sorted(DOMAIN_PREFIXES, key=lambda item: len(item[0]), reverse=True):
        if _segment_boundary(clean, prefix):
            return domain
    return None


def resolve_remote_domain(path: str) -> str | None:
    """返回应当切流到 SpringBoot 的域；默认 local 或未命中切流清单时返回 None。"""
    domain = resolve_domain(path)
    if domain is None:
        return None
    return domain if domain in remote_domains() else None


def is_passthrough_path(path: str) -> bool:
    """SpringBoot 原生契约路径（/springboot/<domain>/...）无需字段翻译，直接透传。"""
    return (path or "").startswith("/springboot/")
