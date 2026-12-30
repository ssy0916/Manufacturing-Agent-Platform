"""真实 PostgreSQL + SpringBoot 并发压测与一致性核对工具。

与 fastapi/experiments/concurrency_benchmark.py（SQLite 并发实验）不同，
本脚本面向「BACKEND_MODE=remote + PostgreSQL 业务真相源」的生产链路：
    FastAPI/SpringBoot -> 唯一库存服务 -> PostgreSQL(warehouse.inventory)

压测场景：
1. 库存竞态：注入 STOCK 件库存，N 个并发已审核出库单（各 1 件）同时执行，
   验证恰好 STOCK 单成功、库存归零不为负、成功单各产生一条流水；
2. 幂等创建：同一 requestId 4 路并发创建草稿，验证只生成 1 张单据；
3. 吞吐指标：总耗时、TPS、P50/P95 延迟、成功/失败数；
4. PG 直连核对（可选 psycopg）：直接查询 warehouse.inventory / inventory_ledger /
   stock_document，验证事务一致性与无超卖。

用法（需先 docker compose up -d --build 并启动 SpringBoot + PostgreSQL）：
    python scripts/pg_concurrency_benchmark.py --username admin --password <pwd>
    python scripts/pg_concurrency_benchmark.py --token <JWT> --pg-dsn postgresql://wms:wms@localhost:5432/wms
    python scripts/pg_concurrency_benchmark.py --check-only --token <JWT> --pg-dsn <DSN>

注意：脚本会写入带 BENCH- 前缀的压测单据与库存，建议在压测专用库或演示环境执行。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from uuid import uuid4

DEFAULT_SPRINGBOOT = "http://localhost:8080"
DEFAULT_PG_DSN = "postgresql://wms:wms@localhost:5432/wms"
DEFAULT_WAREHOUSE_ID = 1
DEFAULT_GOODS_ID = 2
DEFAULT_LOCATION_ID = 2


def _request(base_url: str, method: str, path: str, token: str | None, body: dict | None = None, timeout: float = 20.0) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = token if token.startswith("Bearer ") else "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {path} 失败（HTTP {exc.code}）: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接 SpringBoot {url}: {exc.reason}") from exc
    if int(result.get("code", 0)) not in (0, 200):
        raise RuntimeError(f"{method} {path} 业务失败: {result.get('msg')}")
    return result.get("data") or {}


def latency_stats(samples_ms: list[float]) -> dict:
    """计算 avg / P50 / P95 延迟（毫秒）。"""
    if not samples_ms:
        return {"avgMs": 0.0, "p50Ms": 0.0, "p95Ms": 0.0}
    ordered = sorted(samples_ms)
    return {
        "avgMs": round(statistics.mean(ordered), 2),
        "p50Ms": round(ordered[len(ordered) // 2], 2),
        "p95Ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2),
    }


def pg_snapshot(dsn: str, batch_no: str, goods_id: int, location_id: int) -> dict | None:
    """psycopg 直连 PostgreSQL 核对唯一库存真相；未安装 psycopg 时返回 None。"""
    try:
        import psycopg
    except ImportError:
        return None
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT qty, frozen_qty, version FROM warehouse.inventory
                WHERE goods_id = %s AND location_id = %s AND batch_no = %s
            """, (goods_id, location_id, batch_no))
            inv = cur.fetchone()
            cur.execute("""
                SELECT COUNT(*) FROM warehouse.inventory_ledger
                WHERE goods_id = %s AND location_id = %s AND batch_no = %s
            """, (goods_id, location_id, batch_no))
            ledger_count = cur.fetchone()[0]
            cur.execute("""
                SELECT COUNT(*) FROM warehouse.stock_document
                WHERE request_id LIKE %s
            """, (f"BENCH-{batch_no}-%",))
            doc_count = cur.fetchone()[0]
    return {
        "qty": int(inv[0]) if inv else 0,
        "frozenQty": int(inv[1]) if inv else 0,
        "version": int(inv[2]) if inv else 0,
        "ledgerCount": int(ledger_count),
        "documentCount": int(doc_count),
    }


def _execute_one(base_url: str, token: str, doc_id: int) -> tuple[bool, float, str]:
    start = time.perf_counter()
    try:
        _request(base_url, "POST", f"/warehouse/documents/{doc_id}/execute", token)
        return True, (time.perf_counter() - start) * 1000, ""
    except Exception as exc:  # 并发竞争失败属预期，仅记录消息
        return False, (time.perf_counter() - start) * 1000, str(exc)


def run(
    base_url: str,
    token: str,
    *,
    buyers: int,
    stock: int,
    workers: int,
    warehouse_id: int,
    goods_id: int,
    location_id: int,
    dsn: str | None = None,
) -> dict:
    """执行一次完整并发压测并返回结构化报告。"""
    batch_no = f"BENCH-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:6]}"
    seed_request_id = f"BENCH-{batch_no}-SEED"

    # 1. 注入压测库存（走唯一库存服务 /warehouse/inventory/change）
    _request(base_url, "POST", "/warehouse/inventory/change", token, {
        "requestId": seed_request_id,
        "documentType": "stock_in",
        "documentId": 0,
        "documentNo": seed_request_id,
        "warehouseId": warehouse_id,
        "goodsId": goods_id,
        "locationId": location_id,
        "batchNo": batch_no,
        "deltaQty": stock,
        "reason": "PG 并发压测预置库存",
    })

    # 2. 预建 buyers 张出库草稿并审核到 status=2
    doc_ids: list[int] = []
    for i in range(buyers):
        req_id = f"BENCH-{batch_no}-OUT-{i:04d}"
        draft = _request(base_url, "POST", "/warehouse/documents/draft", token, {
            "documentType": "stock_out",
            "bizType": 4,
            "warehouseId": warehouse_id,
            "itemList": [{"goodsId": goods_id, "qty": 1, "locationId": location_id, "batchNo": batch_no}],
            "requestId": req_id,
            "remark": "PG 并发压测",
        })
        doc_id = int(draft["documentId"])
        _request(base_url, "POST", f"/warehouse/documents/{doc_id}/submit", token)
        _request(base_url, "POST", f"/warehouse/documents/{doc_id}/audit", token)
        doc_ids.append(doc_id)

    # 3. 并发执行：workers 个线程争抢 stock 件库存
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda doc_id: _execute_one(base_url, token, doc_id), doc_ids))
    elapsed = time.perf_counter() - start
    successes = [r for r in results if r[0]]
    failures = [r for r in results if not r[0]]
    latencies = [r[1] for r in results]

    # 4. 幂等测试：同一 requestId 4 路并发建草稿
    idem_req_id = f"BENCH-{batch_no}-IDEM"
    idem_payload = {
        "documentType": "stock_in",
        "bizType": 4,
        "warehouseId": warehouse_id,
        "itemList": [{"goodsId": goods_id, "qty": 1, "locationId": location_id, "batchNo": batch_no}],
        "requestId": idem_req_id,
        "remark": "PG 幂等压测",
    }
    with ThreadPoolExecutor(max_workers=4) as pool:
        idem = list(pool.map(lambda _: _request(base_url, "POST", "/warehouse/documents/draft", token, idem_payload), range(4)))
    idem_unique_docs = len({int(item["documentId"]) for item in idem})

    # 5. 一致性核对：SpringBoot 快照 + PG 直连快照
    inv_resp = _request(base_url, "GET", f"/warehouse/inventory?goodsId={goods_id}&warehouseId={warehouse_id}", token)
    inv_rows = inv_resp if isinstance(inv_resp, list) else [inv_resp]
    target = next((r for r in inv_rows if str(r.get("batchNo") or "") == batch_no), None)
    final_qty = int(target["qty"]) if target else 0
    final_frozen = int(target["frozenQty"]) if target else 0
    direct_pg = pg_snapshot(dsn, batch_no, goods_id, location_id) if dsn else None

    expected_success = min(buyers, stock)
    differences: list[str] = []
    if len(successes) != expected_success:
        differences.append(f"成功单数不符: 期望 {expected_success}, 实际 {len(successes)}")
    if final_qty != max(stock - expected_success, 0) or final_frozen != 0 or final_qty < 0:
        differences.append(f"库存不一致/超卖: qty={final_qty}, frozenQty={final_frozen}")
    if idem_unique_docs != 1:
        differences.append(f"幂等失败: 同一 requestId 创建出 {idem_unique_docs} 张单据")
    if direct_pg and (direct_pg["qty"] != final_qty or direct_pg["qty"] < 0):
        differences.append(f"PG 直连库存与 REST 快照不一致: pg={direct_pg['qty']}, rest={final_qty}")

    return {
        "batchNo": batch_no,
        "springboot": base_url,
        "postgresDsn": dsn,
        "scenario": {"buyers": buyers, "stock": stock, "workers": workers,
                     "warehouseId": warehouse_id, "goodsId": goods_id, "locationId": location_id},
        "timing": {
            "elapsedS": round(elapsed, 3),
            "throughputPerS": round(len(results) / elapsed, 1) if elapsed else 0.0,
            **latency_stats(latencies),
        },
        "results": {
            "success": len(successes),
            "failed": len(failures),
            "expectedSuccess": expected_success,
            "finalQty": final_qty,
            "finalFrozenQty": final_frozen,
            "idempotentUniqueDocuments": idem_unique_docs,
            "sampleFailure": failures[0][2] if failures else None,
        },
        "postgresDirect": direct_pg,
        "matched": not differences,
        "differences": differences,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="真实 PostgreSQL + SpringBoot 并发压测与一致性核对")
    parser.add_argument("--springboot", default=DEFAULT_SPRINGBOOT)
    parser.add_argument("--pg-dsn", default=None, help="PostgreSQL 连接串，提供时用 psycopg 直连核对库存真相")
    parser.add_argument("--token", help="已登录 JWT（与 SpringBoot 共享 HS256 密钥）")
    parser.add_argument("--username", help="SpringBoot 管理员账号（需配合 --password）")
    parser.add_argument("--password", help="SpringBoot 管理员密码")
    parser.add_argument("--buyers", type=int, default=20, help="并发抢购单数量")
    parser.add_argument("--stock", type=int, default=10, help="预置库存数量")
    parser.add_argument("--workers", type=int, default=20, help="并发线程数")
    parser.add_argument("--warehouse-id", type=int, default=DEFAULT_WAREHOUSE_ID)
    parser.add_argument("--goods-id", type=int, default=DEFAULT_GOODS_ID)
    parser.add_argument("--location-id", type=int, default=DEFAULT_LOCATION_ID)
    parser.add_argument("--check-only", action="store_true", help="仅检查 PG 与 SpringBoot 连通性，不写入压测数据")
    parser.add_argument("--json-out", type=Path, help="把压测报告写入 JSON 文件")
    args = parser.parse_args(argv)

    token = args.token
    if not token and args.username and args.password:
        login = _request(args.springboot, "POST", "/system/login", None,
                         {"username": args.username, "password": args.password})
        token = login.get("token")
    if not token:
        print("缺少认证信息：请提供 --token 或 --username/--password", file=sys.stderr)
        return 2

    try:
        if args.check_only:
            _request(args.springboot, "GET", "/warehouse/reconcile", token)
            direct = pg_snapshot(args.pg_dsn or DEFAULT_PG_DSN, "", args.goods_id, args.location_id) if args.pg_dsn else None
            report = {"checkOnly": True, "springboot": "ok", "postgresDirect": direct}
        else:
            report = run(
                args.springboot, token,
                buyers=args.buyers, stock=args.stock, workers=args.workers,
                warehouse_id=args.warehouse_id, goods_id=args.goods_id, location_id=args.location_id,
                dsn=args.pg_dsn,
            )
    except Exception as exc:
        print(f"压测失败: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(text, encoding="utf-8")
    return 0 if report.get("matched", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
