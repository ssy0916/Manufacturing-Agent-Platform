"""按域切流后端适配验收：默认零回归、三域切流、契约兼容、未命中本地与异常处理。"""

from __future__ import annotations

import pytest

from core.backend_adapter import (
    BackendResponse, BackendUnavailableError, BackendUpstreamError,
)
from core.config import settings
from core.domain_routing import resolve_domain, resolve_remote_domain
from core.request_auth import get_authorization
from core.routing_dispatcher import dispatch_remote
from fastapi.testclient import TestClient


def _enable_remote(monkeypatch, domains: str = "warehouse,procurement,production"):
    monkeypatch.setattr(settings, "backend_mode", "remote")
    monkeypatch.setattr(settings, "backend_remote_domains", domains)
    monkeypatch.setattr(settings, "backend_fallback_to_local", False)


def _fake_call_factory(calls: list[dict], result: BackendResponse | None = None, error: Exception | None = None):
    async def fake_call(domain, method, path, *, payload=None, params=None, request_id=None, authorization=None):
        calls.append({
            "domain": domain, "method": method, "path": path,
            "payload": payload, "params": params, "request_id": request_id,
            "authorization": authorization or get_authorization(),
        })
        if error is not None:
            raise error
        return result or BackendResponse(
            code=200, msg="ok", data=[], upstream="springboot",
        )
    return fake_call


def test_default_local_mode_zero_regression(client, admin_headers):
    """BACKEND_MODE=local 时全部域名返回空，业务请求走本地且无切流响应头。"""
    assert settings.backend_mode == "local"
    assert resolve_remote_domain("/wms/warehouse/selectWarehouseList") is None
    assert resolve_remote_domain("/wms/supplier/selectSupplierList") is None
    assert resolve_remote_domain("/springboot/production/orders") is None

    resp = client.get("/wms/warehouse/selectWarehouseList", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json()["code"] == 200
    assert resp.json()["total"] >= 1
    assert "X-Backend-Upstream" not in resp.headers


def test_remote_three_domains_and_local_only_paths(monkeypatch):
    """remote + 三域白名单：命中三域切流，未命中域与 AI/认证路径保持本地。"""
    _enable_remote(monkeypatch)
    assert resolve_remote_domain("/wms/warehouse/selectWarehouseList") == "warehouse"
    assert resolve_remote_domain("/wms/goods/selectGoodsList") == "warehouse"
    assert resolve_remote_domain("/wms/supplier/selectSupplierList") == "procurement"
    assert resolve_remote_domain("/springboot/production/orders") == "production"
    assert resolve_remote_domain("/wms/customer/selectCustomerList") is None
    assert resolve_remote_domain("/system/menu/selectMenuList") is None
    assert resolve_remote_domain("/auth/login") is None
    assert resolve_remote_domain("/agent/agents") is None
    assert resolve_domain("/wms/warehouseExtra") is None


def test_remote_warehouse_contract_and_jwt_forwarding(monkeypatch, client, admin_headers):
    """仓储域分页请求经契约映射调用 SpringBoot，响应与 JWT 透传均兼容既有契约。"""
    _enable_remote(monkeypatch)
    calls: list[dict] = []
    upstream = BackendResponse(
        code=200, msg="ok", upstream="springboot",
        data=[
            {"warehouseId": 1, "warehouseCode": "WH01", "warehouseName": "主仓"},
            {"warehouseId": 2, "warehouseCode": "WH02", "warehouseName": "备仓"},
        ],
    )
    monkeypatch.setattr("core.routing_dispatcher.call_domain", _fake_call_factory(calls, upstream))

    resp = client.get("/wms/warehouse/selectWarehouseList?pageNum=1&pageSize=1", headers=admin_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 200 and body["total"] == 2 and len(body["rows"]) == 1
    assert body["rows"][0]["warehouseCode"] == "WH01"
    assert resp.headers["X-Backend-Upstream"] == "springboot"
    assert resp.headers["X-Backend-Route"] == "remote"
    assert resp.headers["X-Backend-Domain"] == "warehouse"
    assert calls[0]["domain"] == "warehouse" and calls[0]["path"] == "/warehouse/warehouses"
    assert calls[0]["authorization"] == admin_headers["Authorization"]


def test_remote_goods_detail_and_procurement_supplier(monkeypatch, client, admin_headers):
    """商品详情补齐 minStock 兼容字段；procurement 供应商列表保持 rows/total。"""
    _enable_remote(monkeypatch)
    calls: list[dict] = []
    goods = [{"goodsId": 3, "goodsCode": "G03", "goodsName": "螺丝", "safetyStock": 12}]
    suppliers = [{"supplierId": 1, "supplierCode": "S01", "supplierName": "供应商A"}]

    async def fake_call(domain, method, path, **_):
        calls.append((domain, method, path))
        return BackendResponse(code=200, msg="ok", data=goods if "goods" in path else suppliers, upstream="springboot")

    monkeypatch.setattr("core.routing_dispatcher.call_domain", fake_call)

    detail = client.get("/wms/goods/selectGoodsByGoodsId/3", headers=admin_headers).json()
    assert detail["code"] == 200 and detail["data"]["goodsId"] == 3
    assert detail["data"]["minStock"] == 12

    sup = client.get("/wms/supplier/selectSupplierList", headers=admin_headers).json()
    assert sup["code"] == 200 and sup["total"] == 1
    assert sup["rows"][0]["supplierName"] == "供应商A"
    assert calls == [
        ("warehouse", "GET", "/warehouse/goods"),
        ("procurement", "GET", "/procurement/suppliers"),
    ]


def test_remote_draft_create_and_status_transition(monkeypatch, client, admin_headers):
    """入库草稿与状态机流转映射为 SpringBoot 单据契约，响应字段兼容前端。"""
    _enable_remote(monkeypatch)
    calls: list[dict] = []
    draft = BackendResponse(
        code=200, msg="ok", upstream="springboot",
        data={"documentId": 88, "documentNo": "RK20261230-0001", "idempotentReplay": False},
    )
    monkeypatch.setattr("core.routing_dispatcher.call_domain", _fake_call_factory(calls, draft))
    payload = {
        "warehouseId": 1, "inType": 1,
        "itemList": [{"goodsId": 2, "qty": 5, "locationId": 2, "batchNo": "B1"}],
        "requestId": "req-draft-1",
    }
    resp = client.post("/wms/stockIn/insertStockIn", json=payload, headers=admin_headers).json()
    assert resp["code"] == 200
    assert resp["data"]["stockInId"] == 88 and resp["data"]["stockInNo"] == "RK20261230-0001"
    assert calls[0]["payload"]["documentType"] == "stock_in"
    assert calls[0]["payload"]["requestId"] == "req-draft-1"
    assert calls[0]["request_id"] == "req-draft-1"

    monkeypatch.setattr(
        "core.routing_dispatcher.call_domain",
        _fake_call_factory(calls, BackendResponse(code=200, msg="ok", data={"status": 3}, upstream="springboot")),
    )
    exec_resp = client.put("/wms/stockIn/executeStockIn/88", headers=admin_headers)
    assert exec_resp.json()["code"] == 200
    assert calls[-1]["domain"] == "warehouse"
    assert calls[-1]["method"] == "POST"
    assert calls[-1]["path"] == "/warehouse/documents/88/execute"


def test_remote_production_passthrough(monkeypatch, client, admin_headers):
    """SpringBoot 原生 production 域路径经防腐层透传，不改写契约。"""
    _enable_remote(monkeypatch)
    calls: list[dict] = []
    monkeypatch.setattr(
        "core.routing_dispatcher.call_domain",
        _fake_call_factory(calls, BackendResponse(code=200, msg="ok", data=[{"orderId": 1}], upstream="springboot")),
    )
    resp = client.get("/springboot/production/orders?status=0", headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["data"] == [{"orderId": 1}]
    assert calls[0]["domain"] == "production" and calls[0]["path"] == "/orders"
    assert calls[0]["params"] == {"status": "0"}


def test_unmapped_endpoint_in_remote_domain_falls_back_to_local(monkeypatch, client, admin_headers):
    """已切流域中未登记契约映射的端点回退本地，保证既有接口零回归。"""
    _enable_remote(monkeypatch)

    async def forbidden_upstream(*_args, **_kwargs):
        raise AssertionError("未映射端点不得调用 SpringBoot")

    monkeypatch.setattr("core.routing_dispatcher.call_domain", forbidden_upstream)
    resp = client.get("/wms/warehouse/selectWarehouseTree", headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["code"] == 200
    assert resp.headers.get("X-Backend-Route") == "local-fallback"
    assert "X-Backend-Upstream" not in resp.headers


def test_upstream_errors_and_readonly_degradation(monkeypatch, client, admin_headers):
    """上游 401/403/业务码与不可达异常按统一口径映射；仅只读 GET 可降级。"""
    _enable_remote(monkeypatch)

    monkeypatch.setattr(
        "core.routing_dispatcher.call_domain",
        _fake_call_factory([], error=BackendUpstreamError("令牌失效", status_code=401, code=401)),
    )
    resp = client.get("/wms/warehouse/selectWarehouseAll", headers=admin_headers)
    assert resp.status_code == 401 and resp.json() == {"code": 401, "msg": "令牌失效"}

    monkeypatch.setattr(
        "core.routing_dispatcher.call_domain",
        _fake_call_factory([], error=BackendUpstreamError("库存不足", status_code=400, code=400)),
    )
    resp = client.get("/wms/warehouse/selectWarehouseAll", headers=admin_headers)
    assert resp.status_code == 200 and resp.json() == {"code": 400, "msg": "库存不足"}

    monkeypatch.setattr(
        "core.routing_dispatcher.call_domain",
        _fake_call_factory([], error=BackendUnavailableError("连接拒绝", status_code=503)),
    )
    resp = client.post("/wms/stockIn/insertStockIn", json={"warehouseId": 1}, headers=admin_headers)
    assert resp.status_code == 503 and resp.json()["code"] == "A1005"

    monkeypatch.setattr(settings, "backend_fallback_to_local", True)
    resp = client.get("/wms/warehouse/selectWarehouseAll", headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["code"] == 200
    assert resp.headers["X-Backend-Route"] == "local-fallback"
    assert resp.headers["X-Backend-Degraded"] == "warehouse"
    # 写请求永不降级
    resp = client.post("/wms/stockIn/insertStockIn", json={"warehouseId": 1}, headers=admin_headers)
    assert resp.status_code == 503


def test_remote_domains_whitelist_ignores_unknown(monkeypatch):
    """切流清单大小写容错；未知域被忽略，不会误切流。"""
    _enable_remote(monkeypatch, " Warehouse , PROCUREMENT ,unknown ")
    from core.backend_adapter import remote_domains
    assert remote_domains() == {"warehouse", "procurement"}
    assert resolve_remote_domain("/wms/supplier/selectSupplierList") == "procurement"


@pytest.mark.parametrize("path,expected", [
    ("/wms/warehouse/selectWarehouseList", "warehouse"),
    ("/wms/inventory/selectInventoryList", "warehouse"),
    ("/wms/stockOut/selectStockOutList", "warehouse"),
    ("/wms/supplier/selectSupplierList", "procurement"),
    ("/springboot/production/orders", "production"),
    ("/agent/chat", None),
    ("/system/menu/selectMenuList", None),
])
def test_resolve_domain_matrix(path, expected):
    assert resolve_domain(path) == expected
