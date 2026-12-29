"""阶段 3 防腐层验收：按域切流、服务端 JWT 透传与幂等键传递。"""

import asyncio

from core.backend_adapter import (
    BackendRequest, BackendResponse, BackendUnavailableError,
    call_domain, get_backend_adapter, LocalBackendAdapter, remote_domains, RemoteBackendAdapter,
)
from core.request_auth import reset_authorization, set_authorization


def test_remote_domains_parse_and_adapter_selection(monkeypatch):
    """backend_mode=local 时不切流；remote 模式按白名单逐域切流。"""
    monkeypatch.setattr("core.backend_adapter.settings.backend_mode", "local")
    assert remote_domains() == set()
    assert isinstance(get_backend_adapter("warehouse"), LocalBackendAdapter)

    monkeypatch.setattr("core.backend_adapter.settings.backend_mode", "remote")
    monkeypatch.setattr("core.backend_adapter.settings.backend_remote_domains", "procurement, production")
    assert remote_domains() == {"procurement", "production"}
    assert isinstance(get_backend_adapter("procurement"), RemoteBackendAdapter)
    assert isinstance(get_backend_adapter("warehouse"), LocalBackendAdapter)


def test_call_domain_forwards_server_jwt_and_request_id(monkeypatch):
    """防腐层自动透传服务端验签后的 JWT 与 X-Request-ID，不依赖调用方拼接。"""
    captured: list[BackendRequest] = []

    async def fake_call(self, req: BackendRequest) -> BackendResponse:
        captured.append(req)
        return BackendResponse(code=0, msg="ok", data={"ok": True}, upstream="springboot")

    monkeypatch.setattr("core.backend_adapter.settings.backend_mode", "remote")
    monkeypatch.setattr("core.backend_adapter.settings.backend_remote_domains", "procurement")
    monkeypatch.setattr(RemoteBackendAdapter, "call", fake_call)
    token = set_authorization("Bearer signed-by-server")
    try:
        resp = asyncio.run(call_domain(
            "procurement", "POST", "/orders", payload={"goodsId": 10},
            request_id="req-001",
        ))
    finally:
        reset_authorization(token)
    assert resp.upstream == "springboot" and resp.data == {"ok": True}
    assert len(captured) == 1
    assert captured[0].headers["Authorization"] == "Bearer signed-by-server"
    assert captured[0].request_id == "req-001"
    assert captured[0].path == "/orders"


def test_local_adapter_default_rejects():
    """未切流域仍由 FastAPI 本地处理，防腐层不触发网络调用。"""
    try:
        asyncio.run(LocalBackendAdapter().call(BackendRequest("warehouse", "GET", "/inventory")))
    except BackendUnavailableError as exc:
        assert "尚未接入 SpringBoot" in str(exc)
    else:
        raise AssertionError("未切流域应明确拒绝远程调用")
