"""
服务端 JWT 原文透传上下文：供防腐层调用 SpringBoot 时复用同一身份。

==================== 为什么单独保存 Authorization ====================
AgentActor 只保存验签后的 user_id/role，不保存原始 JWT；而 SpringBoot 需要独立验签
以实现「双后端权限双重校验」。因此把服务端已经验签过的 Authorization 头存入 ContextVar，
由 core/backend_adapter.py 透传，绝不接受模型参数或请求体中的身份字段。
"""

from contextvars import ContextVar

_current_authorization: ContextVar[str | None] = ContextVar("wms_request_authorization", default=None)


def set_authorization(value: str | None):
    """设置当前请求的服务端 Bearer 令牌，返回用于 reset 的 token。"""
    return _current_authorization.set(value)


def get_authorization() -> str | None:
    return _current_authorization.get()


def reset_authorization(token) -> None:
    _current_authorization.reset(token)
