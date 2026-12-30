"""按域切流 HTTP 分发器：在鉴权之后、本地路由之前决定请求后端。

==================== 执行顺序 ====================
CORS -> rbac_middleware(401/403) -> domain_routing_middleware -> 本地 FastAPI 路由

默认 BACKEND_MODE=local 时 domain_routing_middleware 立即放行，零额外开销、零回归。
切流命中时的调用链：
    core/routing_dispatcher -> core/remote_contract(契约翻译)
                            -> core/backend_adapter.call_domain(唯一防腐层)
                            -> SpringBoot (/warehouse|/procurement|/production)

==================== 异常处理 ====================
- 上游 401/403：按 FastAPI 口径返回 HTTP 401/403 + {code, msg}；
- 上游 400/404/409/422 等业务错误：HTTP 200 + {code, msg}（与 ApiError 一致）；
- 上游超时/连接失败/非 JSON：默认 HTTP 503/504 + {code: "A1005", msg}；
  仅当 BACKEND_FALLBACK_TO_LOCAL=true 且为无请求体的 GET 时降级本地，
  写请求永不降级，避免 SQLite 与 PostgreSQL 双写造成库存真相分叉。
"""

from __future__ import annotations

import json
import logging

from fastapi import Request
from fastapi.responses import JSONResponse

from core.backend_adapter import BackendUnavailableError, BackendUpstreamError, call_domain
from core.config import settings
from core.domain_routing import is_passthrough_path, resolve_remote_domain
from core.remote_contract import (
    build_response,
    map_request,
    match_rule,
    upstream_error_response,
)

logger = logging.getLogger("wms.routing")

_BODY_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _attach_headers(resp: JSONResponse, domain: str, route: str) -> JSONResponse:
    resp.headers["X-Backend-Domain"] = domain
    resp.headers["X-Backend-Upstream"] = "springboot"
    resp.headers["X-Backend-Route"] = route
    return resp


async def dispatch_remote(request: Request) -> JSONResponse | None:
    """返回切流响应；返回 None 表示继续走 FastAPI 本地路由。"""
    path = request.url.path
    domain = resolve_remote_domain(path)
    if domain is None:
        return None

    passthrough = is_passthrough_path(path)
    # 关键：先按方法+路径判断映射，未命中时不消费请求体，保证安全回退本地
    if not passthrough and match_rule(request.method, path) is None:
        return None

    raw = await request.body() if request.method in _BODY_METHODS else b""
    body = json.loads(raw) if raw else None
    if body is not None and not isinstance(body, dict):
        body = None
    request_id = request.headers.get("X-Request-ID") or (
        body.get("requestId") if isinstance(body, dict) else None
    )
    query = dict(request.query_params)

    if passthrough:
        parts = [p for p in path.split("/") if p]
        target_domain = parts[1] if len(parts) > 1 else domain
        upstream_method = request.method
        upstream_path = "/" + "/".join(parts[2:]) if len(parts) > 2 else "/"
        params, payload, mapped = query, body, None
    else:
        mapped = map_request(request.method, path, query, body, request_id)
        if mapped is None:
            return None
        target_domain = mapped.domain
        upstream_method = mapped.method
        upstream_path = mapped.path
        params, payload = mapped.params, mapped.payload

    try:
        resp = await call_domain(
            target_domain, upstream_method, upstream_path,
            payload=payload, params=params, request_id=request_id,
        )
    except BackendUpstreamError as exc:
        logger.warning("上游业务拒绝 %s %s -> %s: %s", request.method, path, upstream_path, exc)
        if exc.status_code in (401, 403):
            return _attach_headers(
                JSONResponse(status_code=exc.status_code, content={"code": exc.status_code, "msg": str(exc)}),
                target_domain, "remote-error",
            )
        return _attach_headers(
            JSONResponse(status_code=200, content=upstream_error_response(str(exc), exc.upstream_code)),
            target_domain, "remote-error",
        )
    except BackendUnavailableError as exc:
        logger.error("上游不可用 %s %s -> %s: %s", request.method, path, upstream_path, exc)
        if settings.backend_fallback_to_local and request.method == "GET" and not raw:
            request.state.backend_degraded = target_domain
            return None
        return _attach_headers(
            JSONResponse(status_code=exc.status_code, content={"code": exc.code, "msg": str(exc)}),
            target_domain, "remote-unavailable",
        )

    content = build_response(mapped, resp) if mapped is not None else {
        "code": resp.code, "msg": resp.msg, "data": resp.data,
    }
    return _attach_headers(JSONResponse(status_code=200, content=content), target_domain, "remote")
