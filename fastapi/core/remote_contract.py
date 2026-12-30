"""FastAPI 既有 REST 契约 ↔ SpringBoot 业务契约的双向适配（仅用于已切流域）。

==================== 为什么要做契约适配 ====================
两套后端共存时，接口路径与字段口径并不相同：
- FastAPI：/wms/warehouse/selectWarehouseList、分页 {code:200, rows, total}；
- SpringBoot：/warehouse/warehouses、统一 {code:0, msg, data}。

若直接把 /wms/* 转发给 SpringBoot，会立刻破坏前端契约与演示数据兼容。
因此本模块用「显式映射白名单」逐条登记可安全切流的端点：
- 命中白名单：转换为 SpringBoot 请求，再把响应还原为 FastAPI 原契约；
- 未命中白名单：map_request 返回 None，路由层安全回退本地实现，绝不猜测字段。

==================== 演示数据兼容 ====================
SpringBoot 侧需要先用 scripts/migrate_to_postgres.py --apply 把 SQLite 演示数据
幂等补录到 PostgreSQL，再启用 BACKEND_MODE=remote；否则切流后会查到空数据。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.backend_adapter import BackendResponse
from core.response import fail, ok, table

# 状态机展示名，与本地 stock_in/stock_out 路由保持一致
STATUS_NAMES = {0: "草稿", 1: "待审核", 2: "已审核", 3: "已完成", 4: "已作废", 9: "已取消"}
IN_TYPE_NAMES = {1: "采购入库", 2: "生产入库", 3: "销售退库", 4: "其他入库"}
OUT_TYPE_NAMES = {1: "销售出库", 2: "生产领料", 3: "采购退库", 4: "其他出库"}


@dataclass(frozen=True)
class MappedRequest:
    """经契约翻译后的 SpringBoot 调用描述。"""

    domain: str
    method: str
    path: str
    params: dict[str, object] = field(default_factory=dict)
    payload: dict | None = None
    request_id: str | None = None
    response_kind: str = "data"       # table | data | ajax
    row_filter: dict[str, object] = field(default_factory=dict)
    row_map: str | None = None        # warehouse / goods / document / supplier
    document_type: str | None = None  # 单据列表的 documentType / 草稿单据类型
    detail: bool = False              # 是否为按主键查询详情（返回 ok(row)，非列表）


@dataclass(frozen=True)
class _Rule:
    domain: str
    method: str
    pattern: re.Pattern[str]
    upstream_method: str
    upstream_path: str
    response_kind: str = "data"
    row_map: str | None = None
    document_type: str | None = None
    passthrough_params: tuple[str, ...] = ()


def _rule(
    domain: str, method: str, path: str, upstream_method: str, upstream_path: str,
    *, response_kind: str = "data", row_map: str | None = None,
    document_type: str | None = None, passthrough_params: tuple[str, ...] = (),
) -> _Rule:
    return _Rule(
        domain=domain, method=method, pattern=re.compile("^" + path + "$"),
        upstream_method=upstream_method, upstream_path=upstream_path,
        response_kind=response_kind, row_map=row_map,
        document_type=document_type, passthrough_params=passthrough_params,
    )


# 显式白名单：只登记 SpringBoot 已有等价端点且字段可无损还原的路由
RULES: tuple[_Rule, ...] = (
    # ---------- warehouse：仓库/商品/库位/库存/单据 ----------
    _rule("warehouse", "GET", r"/wms/warehouse/selectWarehouseList", "GET", "/warehouse/warehouses",
          response_kind="table", row_map="warehouse"),
    _rule("warehouse", "GET", r"/wms/warehouse/selectWarehouseAll", "GET", "/warehouse/warehouses",
          row_map="warehouse"),
    _rule("warehouse", "GET", r"/wms/warehouse/selectWarehouseByWarehouseId/(?P<id>\d+)",
          "GET", "/warehouse/warehouses", row_map="warehouse"),
    _rule("warehouse", "GET", r"/wms/goods/selectGoodsList", "GET", "/warehouse/goods",
          response_kind="table", row_map="goods"),
    _rule("warehouse", "GET", r"/wms/goods/selectGoodsListAll", "GET", "/warehouse/goods",
          row_map="goods"),
    _rule("warehouse", "GET", r"/wms/goods/selectGoodsByGoodsId/(?P<id>\d+)",
          "GET", "/warehouse/goods", row_map="goods"),
    _rule("warehouse", "GET", r"/wms/location/selectLocationAll", "GET", "/warehouse/locations",
          passthrough_params=("warehouseId",)),
    _rule("warehouse", "GET", r"/wms/inventory/selectInventoryList", "GET", "/warehouse/inventory",
          response_kind="table", row_map="inventory"),
    _rule("warehouse", "GET", r"/wms/inventory/selectInventoryAll", "GET", "/warehouse/inventory",
          row_map="inventory"),
    _rule("warehouse", "GET", r"/wms/inventory/(?:selectLogByGoodsId|selectInventoryLogList|warehouseLedger)",
          "GET", "/warehouse/inventory/ledger", response_kind="table", row_map="ledger"),
    _rule("warehouse", "GET", r"/wms/stockIn/selectStockInList", "GET", "/warehouse/documents",
          response_kind="table", row_map="stock_in", document_type="stock_in"),
    _rule("warehouse", "GET", r"/wms/stockOut/selectStockOutList", "GET", "/warehouse/documents",
          response_kind="table", row_map="stock_out", document_type="stock_out"),
    _rule("warehouse", "POST", r"/wms/stockIn/insertStockIn", "POST", "/warehouse/documents/draft"),
    _rule("warehouse", "POST", r"/wms/stockOut/insertStockOut", "POST", "/warehouse/documents/draft"),
    _rule("warehouse", "PUT", r"/wms/stockIn/(?P<action>submit|audit|cancel|execute)StockIn/(?P<id>\d+)",
          "POST", "/warehouse/documents/{id}/{action}"),
    _rule("warehouse", "PUT", r"/wms/stockOut/(?P<action>submit|audit|cancel|execute)StockOut/(?P<id>\d+)",
          "POST", "/warehouse/documents/{id}/{action}"),

    # ---------- procurement：供应商 ----------
    _rule("procurement", "GET", r"/wms/supplier/selectSupplierList", "GET", "/procurement/suppliers",
          response_kind="table", row_map="supplier"),
    _rule("procurement", "GET", r"/wms/supplier/selectSupplierListAll", "GET", "/procurement/suppliers",
          row_map="supplier"),
    _rule("procurement", "GET", r"/wms/supplier/selectSupplierBySupplierId/(?P<id>\d+)",
          "GET", "/procurement/suppliers", row_map="supplier"),
)

# 上游响应字段 → FastAPI 契约字段（仅补齐浏览器端依赖的字段）
_ROW_ALIASES: dict[str, dict[str, str]] = {
    "goods": {"safetyStock": "minStock"},
    "stock_in": {"documentId": "stockInId", "documentNo": "stockInNo", "bizType": "inType"},
    "stock_out": {"documentId": "stockOutId", "documentNo": "stockOutNo", "bizType": "outType"},
}


def _int_or_none(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _adapt_row(row: dict, row_map: str | None) -> dict:
    """把 SpringBoot 行补齐为 FastAPI 前端契约字段（不删原字段，保持向后兼容）。"""
    out = dict(row)
    for src, dst in _ROW_ALIASES.get(row_map or "", {}).items():
        if src in out and dst not in out:
            out[dst] = out[src]
    if row_map in ("stock_in", "stock_out"):
        status = _int_or_none(out.get("status"))
        if status is not None:
            out["statusName"] = STATUS_NAMES.get(status, "-")
        biz_type = _int_or_none(out.get("bizType"))
        names = IN_TYPE_NAMES if row_map == "stock_in" else OUT_TYPE_NAMES
        out["inTypeName" if row_map == "stock_in" else "outTypeName"] = names.get(biz_type, "-")
    return out


def _filter_rows(rows: list[dict], query: dict[str, object], row_map: str | None) -> list[dict]:
    """Spring 侧列表端点不带完整查询 DSL，按 FastAPI 原查询参数做兼容过滤。"""
    exact_keys = {
        "warehouse": ("warehouseId", "warehouseCode"),
        "goods": ("goodsId", "goodsCode", "categoryId"),
        "inventory": ("warehouseId", "goodsId", "locationId", "batchNo"),
        "ledger": ("goodsId", "warehouseId", "locationId"),
        "supplier": ("supplierId", "supplierCode", "status"),
        "stock_in": ("warehouseId", "status", "inType"),
        "stock_out": ("warehouseId", "status", "outType"),
    }
    like_keys = {
        "warehouse": ("warehouseName",),
        "goods": ("goodsName",),
        "supplier": ("supplierName",),
        "stock_in": ("stockInNo",),
        "stock_out": ("stockOutNo",),
    }
    result = []
    for row in rows:
        item = _adapt_row(row, row_map)
        matched = True
        for key in exact_keys.get(row_map or "", ()):
            want = query.get(key)
            if want in (None, ""):
                continue
            val = item.get(key)
            if key.endswith("Id") or key in ("status", "inType", "outType"):
                want_int = _int_or_none(want)
                if want_int is not None and _int_or_none(val) != want_int:
                    matched = False
                    break
            elif str(val or "") != str(want):
                matched = False
                break
        if not matched:
            continue
        for key in like_keys.get(row_map or "", ()):
            want = str(query.get(key) or "").strip()
            if want and want.lower() not in str(item.get(key) or "").lower():
                matched = False
                break
        if matched:
            result.append(item)
    return result


def _page(rows: list[dict], query: dict[str, object]) -> tuple[list[dict], int]:
    total = len(rows)
    page_num = max(_int_or_none(query.get("pageNum")) or 1, 1)
    page_size = max(_int_or_none(query.get("pageSize")) or 10, 1)
    start = (page_num - 1) * page_size
    return rows[start:start + page_size], total


def _draft_payload(body: dict, document_type: str, request_id: str | None) -> dict:
    """FastAPI 入/出库单创建体 → SpringBoot /warehouse/documents/draft。"""
    return {
        "documentType": document_type,
        "bizType": body.get("inType" if document_type == "stock_in" else "outType"),
        "bizId": body.get("bizId") if document_type == "stock_in" else body.get("customerId"),
        "warehouseId": body.get("warehouseId"),
        "itemList": body.get("itemList") or [],
        "requestId": request_id,
        "remark": body.get("remark"),
    }


def _draft_response(upstream: BackendResponse, document_type: str) -> dict:
    """SpringBoot 草稿响应 → FastAPI insertStockIn/insertStockOut 原响应。"""
    data = upstream.data if isinstance(upstream.data, dict) else {}
    doc_id = data.get("documentId")
    no = data.get("documentNo")
    key = "stockInId" if document_type == "stock_in" else "stockOutId"
    no_key = "stockInNo" if document_type == "stock_in" else "stockOutNo"
    return ok({
        "documentType": document_type,
        "documentId": doc_id,
        key: doc_id,
        no_key: no,
        "version": 0,
        "idempotentReplay": bool(data.get("idempotentReplay", False)),
    }, "新增成功")


def match_rule(method: str, path: str) -> _Rule | None:
    """仅按方法与路径判断是否存在等价上游映射（不消费请求体）。"""
    clean = path.rstrip("/") or "/"
    verb = method.upper()
    for rule in RULES:
        if rule.method == verb and rule.pattern.match(clean):
            return rule
    return None


def map_request(
    method: str,
    path: str,
    query: dict[str, object],
    body: dict | None,
    request_id: str | None = None,
) -> MappedRequest | None:
    """把 FastAPI 请求映射到 SpringBoot；无等价端点时返回 None（回退本地）。"""
    clean = path.rstrip("/") or "/"
    rule = match_rule(method, clean)
    if rule is None:
        return None
    match = rule.pattern.match(clean)
    assert match is not None
    groups = match.groupdict()
    upstream_path = rule.upstream_path
    params = {k: v for k, v in query.items() if k in rule.passthrough_params}
    if rule.document_type:
        params["documentType"] = rule.document_type
        if "status" in query:
            params["status"] = query["status"]
    row_filter = dict(query)
    payload: dict | None = None
    draft_document_type = None
    if upstream_path == "/warehouse/documents/draft":
        draft_document_type = "stock_in" if "/stockIn/" in clean else "stock_out"
        payload = _draft_payload(body or {}, draft_document_type, request_id)
    else:
        if "{id}" in upstream_path and "id" in groups:
            upstream_path = upstream_path.replace("{id}", groups["id"])
        if "{action}" in upstream_path and "action" in groups:
            upstream_path = upstream_path.replace("{action}", groups["action"])
    detail = False
    if "id" in groups and rule.row_map:
        id_key = {
            "warehouse": "warehouseId", "goods": "goodsId", "supplier": "supplierId",
        }.get(rule.row_map)
        if id_key:
            row_filter[id_key] = groups["id"]
            detail = True
    return MappedRequest(
        domain=rule.domain, method=rule.upstream_method, path=upstream_path,
        params=params, payload=payload, request_id=request_id,
        response_kind=rule.response_kind, row_filter=row_filter,
        row_map=rule.row_map, document_type=draft_document_type or rule.document_type,
        detail=detail,
    )


def build_response(mapped: MappedRequest, upstream: BackendResponse) -> dict:
    """把 SpringBoot 响应还原为 FastAPI 原有 {code,msg,rows,total} / {code,msg,data} 契约。"""
    if mapped.path == "/warehouse/documents/draft":
        return _draft_response(upstream, mapped.document_type or "stock_in")
    if mapped.method == "POST" and "/warehouse/documents/" in mapped.path:
        return ok(upstream.data, "操作成功")

    data = upstream.data
    rows = data if isinstance(data, list) else []
    filtered = _filter_rows(rows, mapped.row_filter, mapped.row_map)
    if mapped.response_kind == "table":
        page_rows, total = _page(filtered, mapped.row_filter)
        return table(page_rows, total)
    if mapped.detail:
        # 按主键查询详情：未命中时与本地路由一致返回 ok(None, "未找到...")
        return ok(filtered[0] if filtered else None, "查询成功" if filtered else "未找到该记录")
    return ok(filtered)


def upstream_error_response(msg: str, code: int) -> dict:
    """上游业务失败映射为 FastAPI 业务错误体（HTTP 200 + {code, msg}）。"""
    return fail(code, msg)
