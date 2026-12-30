"""
业务后端防腐层（Anti-Corruption Layer）：FastAPI 调用 SpringBoot 的唯一出口。

==================== 为什么需要这一层 ====================
阶段 3 起 SpringBoot 成为业务真相源，FastAPI 收敛为 AI 运行时。若让 16 个路由或
Agent 工具直接拼接 SpringBoot 地址，会出现协议、认证、超时、幂等与错误码多处散落，
后续切流和回退都无法统一控制。本模块把“业务调用去向”收敛为单一边界：

    FastAPI（AI 运行时 / 过渡期仓储 REST）
        └── core/backend_adapter.py  ← 唯一防腐层（本文件）
                ├── LocalBackendAdapter：业务仍由本进程 SQLite 处理（阶段 0~2 默认）
                └── RemoteBackendAdapter：REST 调用 SpringBoot（阶段 3 起按域切流）

==================== 阶段纪律 ====================
- 阶段 0：只建立接口占位与按域切流判定，不改变现有任何业务路由行为；
- 阶段 3：新增采购/生产域直接落 SpringBoot，仓储域经本层逐步切读切写；
- 通信先 REST，确有性能瓶颈再在 shared/proto 增加 gRPC 契约，不让调用方感知；
- 库存真相唯一：所有库存变动必须由 SpringBoot 唯一库存服务处理，本层不缓存库存副本。

==================== 安全边界 ====================
身份令牌由服务端从登录态透传，不接受 Agent 或请求体注入；MCP 只是工具协议，
不是安全边界，权限校验仍在业务侧与本层双重执行。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import httpx

from core.config import settings
from core.request_auth import get_authorization


KNOWN_DOMAINS = frozenset({"warehouse", "procurement", "production", "system"})
"""允许按域切流的业务域白名单（未知域一律视为未命中，继续走本地实现）。"""


class BackendUnavailableError(RuntimeError):
    """目标业务域尚未接入 SpringBoot、防腐层未启用或上游不可达时抛出。"""

    def __init__(
        self,
        message: str = "后端业务域不可用",
        *,
        domain: str | None = None,
        status_code: int = 503,
        code: str = "A1005",
    ) -> None:
        super().__init__(message)
        self.domain = domain
        self.status_code = status_code
        self.code = code


class BackendUpstreamError(BackendUnavailableError):
    """SpringBoot 已响应但返回 HTTP 错误状态或业务失败（需按契约映射给前端）。"""

    def __init__(
        self,
        message: str,
        *,
        domain: str | None = None,
        status_code: int,
        code: int,
        data: object = None,
    ) -> None:
        super().__init__(message, domain=domain, status_code=status_code, code=str(code))
        self.upstream_code = code
        self.data = data


@dataclass(frozen=True)
class BackendRequest:
    """防腐层统一调用描述（与具体传输协议解耦）。"""

    domain: str                       # 业务域：warehouse / procurement / production / system
    method: str                       # HTTP 方法（阶段 3 可映射为 gRPC 方法）
    path: str                         # 域内相对路径，例如 /purchase/orders
    payload: dict | None = None       # 请求体
    params: dict | None = None        # 查询参数
    request_id: str | None = None     # 幂等键，透传 X-Request-ID
    headers: dict[str, str] = field(default_factory=dict)  # 额外透传头（如 Authorization）


@dataclass(frozen=True)
class BackendResponse:
    """防腐层统一响应（屏蔽上游差异，统一为业务 code/msg/data 口径）。"""

    code: int
    msg: str
    data: object = None
    upstream: str = "local"
    raw: dict | None = None  # 上游原始 JSON，供契约适配层还原 rows/total 等字段


class BackendAdapter(ABC):
    """业务后端适配器抽象：调用方只依赖本接口，不依赖具体后端实现。"""

    @abstractmethod
    async def call(self, req: BackendRequest) -> BackendResponse:
        """执行一次业务调用。"""


class LocalBackendAdapter(BackendAdapter):
    """阶段 0~2 占位实现：业务仍由 FastAPI 进程直连 SQLite，不触发任何网络调用。

    保留此实现是为了让调用方在切流前就能接入防腐层接口；真正切流时只需把
    backend_remote_domains 配成目标域，无需改动调用方代码。
    """

    async def call(self, req: BackendRequest) -> BackendResponse:
        raise BackendUnavailableError(
            f"业务域[{req.domain}]尚未接入 SpringBoot，当前仍由 FastAPI 本地处理"
        )


class RemoteBackendAdapter(BackendAdapter):
    """阶段 3 实现：经 REST 调用 SpringBoot（先 REST，性能瓶颈再上 gRPC）。"""

    def __init__(self, base_url: str | None = None, timeout: float | None = None):
        self.base_url = (base_url or settings.springboot_base_url).rstrip("/")
        self.timeout = timeout if timeout is not None else settings.springboot_timeout_seconds

    async def call(self, req: BackendRequest) -> BackendResponse:
        headers = {
            "Accept": "application/json",
            **req.headers,
        }
        if req.request_id:
            headers["X-Request-ID"] = req.request_id
        url = f"{self.base_url}/{req.domain.lstrip('/')}{req.path}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.request(
                    req.method.upper(), url, json=req.payload, params=req.params, headers=headers
                )
        except httpx.TimeoutException as exc:
            raise BackendUnavailableError(
                f"SpringBoot 业务调用超时（{req.domain}）: {exc}",
                domain=req.domain, status_code=504,
            ) from exc
        except httpx.RequestError as exc:
            raise BackendUnavailableError(
                f"SpringBoot 业务调用失败（{req.domain}）: {exc}",
                domain=req.domain, status_code=503,
            ) from exc

        try:
            body = resp.json()
        except ValueError as exc:
            raise BackendUnavailableError(
                f"SpringBoot 返回非 JSON 响应（{req.domain}, HTTP {resp.status_code}）",
                domain=req.domain, status_code=502,
            ) from exc
        if not isinstance(body, dict):
            raise BackendUnavailableError(
                f"SpringBoot 响应格式异常（{req.domain}）",
                domain=req.domain, status_code=502,
            )

        code = int(body.get("code", 0 if resp.is_success else resp.status_code))
        msg = str(body.get("msg") or "")
        data = body.get("data")
        if not resp.is_success or code not in (0, 200):
            raise BackendUpstreamError(
                msg or f"SpringBoot 业务调用失败（HTTP {resp.status_code}）",
                domain=req.domain, status_code=resp.status_code, code=code, data=data,
            )
        return BackendResponse(
            code=200,
            msg=msg or "操作成功",
            data=data,
            upstream="springboot",
            raw=body,
        )


def remote_domains() -> set[str]:
    """解析已切流到 SpringBoot 的业务域（按域灰度，避免一次性搬空 16 个路由）。

    backend_mode 非 remote 或清单为空时一律返回空集；大小写/空白容错，
    未知域被忽略，避免配置拼写错误导致静默切流失败。
    """
    if (settings.backend_mode or "local").strip().lower() != "remote":
        return set()
    return {
        part.strip().lower()
        for part in (settings.backend_remote_domains or "").split(",")
        if part.strip().lower() in KNOWN_DOMAINS
    }


def get_backend_adapter(domain: str) -> BackendAdapter:
    """按域返回适配器：未切流域仍走本地，已切流域走 SpringBoot REST。"""
    if domain in remote_domains():
        return RemoteBackendAdapter()
    return LocalBackendAdapter()


async def call_domain(
    domain: str,
    method: str,
    path: str,
    *,
    payload: dict | None = None,
    params: dict | None = None,
    request_id: str | None = None,
    authorization: str | None = None,
) -> BackendResponse:
    """业务域统一调用入口：自动透传服务端已验签的 JWT，不在调用方散落鉴权头。"""
    headers: dict[str, str] = {}
    auth = authorization or get_authorization()
    if auth:
        headers["Authorization"] = auth
    return await get_backend_adapter(domain).call(
        BackendRequest(
            domain=domain, method=method, path=path, payload=payload,
            params=params, request_id=request_id, headers=headers,
        )
    )
