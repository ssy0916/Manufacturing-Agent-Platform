"""并发压力与异常恢复专项测试（对 test_wms/test_idempotency 的系统性加强）。

场景设计（对应并发安全实验矩阵）：
- 20 个并发请求抢 10 件库存：恰好 10 单成功，不超卖、不负库存；
- 同一张单据 4 路并发执行：只允许一次生效；
- 扣减中途失败 + 并发竞争：失败单整体回滚，竞争单不受影响；
- 同一 request_id 4 路并发提交：只创建一张单据（worker 不重复处理）。
"""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from core.database import engine
from tests.conftest import (
    create_document,
    execute_document,
    inventory_row,
    log_count,
    order_status,
)

BUYERS = 20
STOCK = 10
WORKERS = 4
# 压测统一使用现有商品 2 + 唯一批次隔离库存，不新增商品行，
# 避免影响 test_init_database_idempotent 的 goods 总数断言
GOODS_ID = 2
LOCATION_ID = 4


def _unique_batch() -> str:
    return f"ST-{uuid4().hex[:10]}"


def _run_concurrent(client, fn, items):
    """每个并发 worker 使用独立 TestClient，返回与 items 对齐的结果列表。"""

    def run(item):
        with TestClient(client.app) as c:
            return fn(c, item)

    with ThreadPoolExecutor(max_workers=len(items)) as pool:
        return list(pool.map(run, items))


def test_twenty_buyers_compete_for_ten_units_no_oversell(client, admin_headers):
    """20 个并发出库请求（各 1 件）抢 10 件库存：恰好 10 单成功，不超卖。"""
    batch = _unique_batch()
    in_id, _ = create_document(
        client,
        admin_headers,
        "in",
        [{"goodsId": GOODS_ID, "qty": STOCK, "locationId": LOCATION_ID, "batchNo": batch}],
    )
    assert execute_document(client, admin_headers, "in", in_id).json()["code"] == 200
    assert inventory_row(1, LOCATION_ID, GOODS_ID, batch)[0] == STOCK

    docs = []
    for _ in range(BUYERS):
        doc_id, no = create_document(
            client,
            admin_headers,
            "out",
            [{"goodsId": GOODS_ID, "qty": 1, "locationId": LOCATION_ID, "batchNo": batch}],
        )
        docs.append((doc_id, no))
    logs_before = {no: log_count(no) for _, no in docs}

    codes = _run_concurrent(
        client,
        lambda c, doc: execute_document(c, admin_headers, "out", doc[0]).json()["code"],
        docs,
    )

    assert codes.count(200) == STOCK, codes  # 恰好 10 单成功
    assert codes.count(400) == BUYERS - STOCK, codes  # 其余因库存不足失败
    final = inventory_row(1, LOCATION_ID, GOODS_ID, batch)
    assert final[0] == 0 and final[1] == 0  # 库存清零且绝不为负
    for (doc_id, no), code in zip(docs, codes):
        if code == 200:
            assert log_count(no) == logs_before[no] + 1  # 每成功一单恰好一条流水
            assert order_status("stock_out", doc_id) == 3
        else:
            assert log_count(no) == logs_before[no]  # 失败单不留流水
            assert order_status("stock_out", doc_id) == 2


def test_same_document_concurrent_execute_exactly_once(client, admin_headers):
    """同一张已审核出库单 4 路并发执行：只允许一次生效。"""
    doc_id, no = create_document(
        client,
        admin_headers,
        "out",
        [{"goodsId": 3, "qty": 2, "locationId": 2}],
    )
    before = inventory_row(1, 2, 3, "")[0]
    logs_before = log_count(no)

    codes = _run_concurrent(
        client,
        lambda c, _: execute_document(c, admin_headers, "out", doc_id).json()["code"],
        range(WORKERS),
    )

    assert codes.count(200) == 1 and codes.count(400) == WORKERS - 1, codes
    assert inventory_row(1, 2, 3, "")[0] == before - 2  # 只扣一次
    assert log_count(no) == logs_before + 1  # 只有一条流水
    assert order_status("stock_out", doc_id) == 3


def test_mid_failure_rolls_back_while_competitor_succeeds(client, admin_headers):
    """失败单第二条明细超卖：与正常单并发执行时整体回滚，竞争单正常落账。"""
    batch = _unique_batch()
    in_id, _ = create_document(
        client,
        admin_headers,
        "in",
        [{"goodsId": GOODS_ID, "qty": 5, "locationId": LOCATION_ID, "batchNo": batch}],
    )
    assert execute_document(client, admin_headers, "in", in_id).json()["code"] == 200

    # 失败单：第一条可扣，第二条超量 -> 执行中途失败，必须整体回滚
    fail_id, fail_no = create_document(
        client,
        admin_headers,
        "out",
        [
            {"goodsId": GOODS_ID, "qty": 3, "locationId": LOCATION_ID, "batchNo": batch},
            {"goodsId": GOODS_ID, "qty": 100, "locationId": LOCATION_ID, "batchNo": batch},
        ],
    )
    # 竞争单：正常扣减 2 件
    ok_id, ok_no = create_document(
        client,
        admin_headers,
        "out",
        [{"goodsId": GOODS_ID, "qty": 2, "locationId": LOCATION_ID, "batchNo": batch}],
    )
    fail_logs_before = log_count(fail_no)
    ok_logs_before = log_count(ok_no)

    codes = _run_concurrent(
        client,
        lambda c, doc: execute_document(c, admin_headers, "out", doc).json()["code"],
        [fail_id, ok_id],
    )

    assert sorted(codes) == [200, 400], codes
    # 失败单整体回滚：无流水、状态未推进、未留下第一条明细的扣减
    assert log_count(fail_no) == fail_logs_before
    assert order_status("stock_out", fail_id) == 2
    # 竞争单完整落账：最终库存 = 5 - 2，流水恰好一条
    assert inventory_row(1, LOCATION_ID, GOODS_ID, batch)[0] == 3
    assert log_count(ok_no) == ok_logs_before + 1
    assert order_status("stock_out", ok_id) == 3


def test_concurrent_same_request_id_creates_one_document(client, admin_headers):
    """同一 request_id 4 路并发提交（多 worker 领取同一任务）：只建一张单。"""
    request_id = f"stress-{uuid4().hex[:20]}"
    payload = {
        "warehouseId": 1,
        "inType": 4,
        "remark": "stress",
        "requestId": request_id,
        "itemList": [{"goodsId": 2, "qty": 1, "locationId": 2}],
    }

    bodies = _run_concurrent(
        client,
        lambda c, _: c.post("/wms/stockIn/insertStockIn", json=payload, headers=admin_headers).json(),
        range(WORKERS),
    )

    assert all(b["code"] == 200 for b in bodies), bodies
    # 所有并发请求返回同一首次结果（同一单据）
    assert len({json.dumps(b["data"], sort_keys=True, default=str) for b in bodies}) == 1
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM stock_in WHERE request_id = :rid"),
                {"rid": request_id},
            ).scalar()
            == 1
        )
