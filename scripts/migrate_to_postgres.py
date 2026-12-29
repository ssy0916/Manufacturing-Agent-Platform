"""仓储旧库（SQLite）→ PostgreSQL 迁移与一致性核对工具（阶段 3/4 遗留收尾）。

设计原则：
- 只读核对为默认动作（--check），不改动任何数据库；
- --apply 通过 SpringBoot /warehouse/migrate/import 幂等导入「缺失」主数据、库存快照、
  历史流水与单据，绝不覆盖 PG 已有真相，也不绕过唯一库存服务制造新的库存变动；
- 核对口径与 SpringBoot /warehouse/reconcile 快照严格对齐：仓库、商品、按商品+仓库
  汇总的库存数量、流水统计、单据统计；
- 仅依赖 Python 标准库，可在任意安装 Python 3 的机器上运行。

用法：
  python scripts/migrate_to_postgres.py --check --token <JWT>
  python scripts/migrate_to_postgres.py --apply --username admin --password <pwd>
  python scripts/migrate_to_postgres.py --check --springboot http://localhost:8080 --json-out report.json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_SQLITE = Path(__file__).resolve().parent.parent / "fastapi" / "data" / "wms.db"
DEFAULT_SPRINGBOOT = "http://localhost:8080"


def _rows(conn: sqlite3.Connection, sql: str) -> list[dict]:
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(sql)]


def collect_sqlite_snapshot(conn: sqlite3.Connection) -> dict:
    """从 SQLite 旧库采集「可比对快照」与「迁移载荷」两部分数据。"""
    warehouses = _rows(conn, """
        SELECT warehouse_id, warehouse_code, warehouse_name FROM warehouse ORDER BY warehouse_id
    """)
    areas = _rows(conn, """
        SELECT area_id, warehouse_id, area_code, area_name FROM area ORDER BY area_id
    """)
    locations = _rows(conn, """
        SELECT location_id, area_id, location_code FROM location ORDER BY location_id
    """)
    goods = _rows(conn, """
        SELECT goods_id, goods_code, goods_name, unit, min_stock FROM goods ORDER BY goods_id
    """)
    inventory = _rows(conn, """
        SELECT warehouse_id, goods_id, location_id, batch_no, qty, frozen_qty
        FROM inventory ORDER BY warehouse_id, goods_id, location_id
    """)
    logs = _rows(conn, """
        SELECT log_id, biz_type, biz_no, warehouse_id, location_id, goods_id,
               batch_no, before_qty, change_qty, after_qty, create_time
        FROM inventory_log ORDER BY log_id
    """)
    stock_in = _rows(conn, """
        SELECT stock_in_id, stock_in_no, in_type, biz_id, warehouse_id, total_qty,
               status, create_by, create_time, remark, request_id
        FROM stock_in ORDER BY stock_in_id
    """)
    stock_out = _rows(conn, """
        SELECT stock_out_id, stock_out_no, out_type, customer_id, warehouse_id, total_qty,
               status, create_by, create_time, remark, request_id
        FROM stock_out ORDER BY stock_out_id
    """)

    payload = {
        "warehouses": [
            {"warehouseId": w["warehouse_id"], "warehouseCode": w["warehouse_code"],
             "warehouseName": w["warehouse_name"]}
            for w in warehouses
        ],
        "areas": [
            {"areaId": a["area_id"], "warehouseId": a["warehouse_id"],
             "areaCode": a["area_code"], "areaName": a["area_name"] or a["area_code"]}
            for a in areas
        ],
        "locations": [
            {"locationId": l["location_id"], "areaId": l["area_id"],
             "locationCode": l["location_code"]}
            for l in locations
        ],
        "goods": [
            {"goodsId": g["goods_id"], "goodsCode": g["goods_code"],
             "goodsName": g["goods_name"], "unit": g["unit"] or "件",
             "safetyStock": g["min_stock"] or 0}
            for g in goods
        ],
        "inventory": [
            {"warehouseId": i["warehouse_id"], "goodsId": i["goods_id"],
             "locationId": i["location_id"], "batchNo": i["batch_no"] or "",
             "qty": i["qty"] or 0, "frozenQty": i["frozen_qty"] or 0}
            for i in inventory
        ],
        "ledger": [
            {"requestId": f"migrate-{l['log_id']}", "userId": 1,
             "documentType": "stock_in" if l["biz_type"] == 1 else "stock_out",
             "documentId": l["log_id"], "documentNo": l["biz_no"],
             "warehouseId": l["warehouse_id"], "goodsId": l["goods_id"],
             "locationId": l["location_id"], "batchNo": l["batch_no"] or "",
             "deltaQty": l["change_qty"] or 0,
             "qtyBefore": l["before_qty"] or 0, "qtyAfter": l["after_qty"] or 0,
             "reason": "旧库迁移"}
            for l in logs
        ],
        "documents": [
            {"documentNo": d["stock_in_no"], "documentType": "stock_in",
             "bizType": d["in_type"], "bizId": d["biz_id"],
             "warehouseId": d["warehouse_id"], "totalQty": d["total_qty"] or 0,
             "status": d["status"], "createBy": d["create_by"],
             "requestId": d["request_id"], "remark": d["remark"]}
            for d in stock_in
        ] + [
            {"documentNo": d["stock_out_no"], "documentType": "stock_out",
             "bizType": d["out_type"], "bizId": d["customer_id"],
             "warehouseId": d["warehouse_id"], "totalQty": d["total_qty"] or 0,
             "status": d["status"], "createBy": d["create_by"],
             "requestId": d["request_id"], "remark": d["remark"]}
            for d in stock_out
        ],
    }
    return {"snapshot": build_snapshot(payload), "payload": payload}


def build_snapshot(payload: dict) -> dict:
    """把迁移载荷压缩成与 /warehouse/reconcile 同口径的快照。"""
    inventory_sum: dict[tuple[int, int], list[int]] = {}
    for i in payload.get("inventory", []):
        key = (int(i["goodsId"]), int(i["warehouseId"]))
        acc = inventory_sum.setdefault(key, [0, 0])
        acc[0] += int(i["qty"])
        acc[1] += int(i["frozenQty"])
    ledger = payload.get("ledger", [])
    return {
        "warehouses": [
            {"warehouseCode": w["warehouseCode"], "warehouseName": w["warehouseName"]}
            for w in payload.get("warehouses", [])
        ],
        "goods": [
            {"goodsCode": g["goodsCode"], "goodsName": g["goodsName"],
             "safetyStock": int(g["safetyStock"] or 0)}
            for g in payload.get("goods", [])
        ],
        "inventory": [
            {"goodsId": k[0], "warehouseId": k[1], "qty": v[0], "frozenQty": v[1]}
            for k, v in sorted(inventory_sum.items())
        ],
        "ledger": {
            "count": len(ledger),
            "sumDelta": sum(int(l["deltaQty"]) for l in ledger),
        },
        "documents": {"count": len(payload.get("documents", []))},
    }


def compare_snapshots(source: dict, target: dict) -> dict:
    """比对 SQLite 快照与 PG 快照，返回结构化差异报告。"""
    differences: list[str] = []

    def _index(rows: list[dict], key: str) -> dict:
        return {str(r[key]): r for r in rows or []}

    src_wh, tgt_wh = _index(source.get("warehouses", []), "warehouseCode"), _index(target.get("warehouses", []), "warehouseCode")
    for code in sorted(set(src_wh) - set(tgt_wh)):
        differences.append(f"仓库缺失: {code}")
    for code in sorted(set(src_wh) & set(tgt_wh)):
        if src_wh[code].get("warehouseName") != tgt_wh[code].get("warehouseName"):
            differences.append(f"仓库名称不一致: {code}")

    src_goods, tgt_goods = _index(source.get("goods", []), "goodsCode"), _index(target.get("goods", []), "goodsCode")
    for code in sorted(set(src_goods) - set(tgt_goods)):
        differences.append(f"商品缺失: {code}")
    for code in sorted(set(src_goods) & set(tgt_goods)):
        if int(src_goods[code].get("safetyStock") or 0) != int(tgt_goods[code].get("safetyStock") or 0):
            differences.append(f"安全库存不一致: {code}")

    def _inv(rows: list[dict]) -> dict[tuple[int, int], dict]:
        return {(int(r["goodsId"]), int(r["warehouseId"])): r for r in rows or []}

    src_inv, tgt_inv = _inv(source.get("inventory", [])), _inv(target.get("inventory", []))
    for key in sorted(set(src_inv) - set(tgt_inv)):
        differences.append(f"库存汇总缺失: goods={key[0]}, warehouse={key[1]}")
    for key in sorted(set(src_inv) & set(tgt_inv)):
        a, b = src_inv[key], tgt_inv[key]
        if int(a["qty"]) != int(b["qty"]) or int(a["frozenQty"]) != int(b["frozenQty"]):
            differences.append(
                f"库存数量不一致: goods={key[0]}, warehouse={key[1]}, "
                f"sqlite=({a['qty']},{a['frozenQty']}), pg=({b['qty']},{b['frozenQty']})"
            )

    for field in ("ledger", "documents"):
        s, t = source.get(field) or {}, target.get(field) or {}
        for metric in (("count", "sumDelta") if field == "ledger" else ("count",)):
            if int(s.get(metric) or 0) != int(t.get(metric) or 0):
                differences.append(f"{field}.{metric} 不一致: sqlite={s.get(metric)}, pg={t.get(metric)}")

    return {
        "matched": len(differences) == 0,
        "differenceCount": len(differences),
        "differences": differences[:100],
        "source": source,
        "target": target,
    }


def _request(base_url: str, method: str, path: str, token: str | None, body: dict | None = None) -> dict:
    url = base_url.rstrip("/") + path
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = token if token.startswith("Bearer ") else "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {path} 失败（HTTP {exc.code}）: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接 SpringBoot {url}: {exc.reason}") from exc
    if int(result.get("code", 0)) != 0:
        raise RuntimeError(f"{method} {path} 业务失败: {result.get('msg')}")
    return result.get("data") or {}


def run(base_url: str, sqlite_path: Path, token: str, apply: bool = False) -> dict:
    """执行一次核对（可选先导入），返回结构化报告。"""
    with sqlite3.connect(str(sqlite_path)) as conn:
        collected = collect_sqlite_snapshot(conn)
    import_result = None
    if apply:
        import_result = _request(base_url, "POST", "/warehouse/migrate/import", token, collected["payload"])
    target_snapshot = _request(base_url, "GET", "/warehouse/reconcile", token)
    report = compare_snapshots(collected["snapshot"], target_snapshot)
    report["sqlite"] = str(sqlite_path)
    report["springboot"] = base_url
    report["applied"] = apply
    report["importResult"] = import_result
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SQLite → PostgreSQL 仓储数据迁移与一致性核对")
    parser.add_argument("--check", action="store_true", help="仅只读核对（默认）")
    parser.add_argument("--apply", action="store_true", help="先幂等导入缺失数据，再核对")
    parser.add_argument("--sqlite", type=Path, default=DEFAULT_SQLITE, help="SQLite 旧库路径")
    parser.add_argument("--springboot", default=DEFAULT_SPRINGBOOT, help="SpringBoot 基地址")
    parser.add_argument("--token", help="已登录 JWT（与 SpringBoot 共享 HS256 密钥）")
    parser.add_argument("--username", help="SpringBoot 管理员账号（需配合 --password）")
    parser.add_argument("--password", help="SpringBoot 管理员密码")
    parser.add_argument("--json-out", type=Path, help="把报告写入 JSON 文件")
    args = parser.parse_args(argv)

    if not args.sqlite.exists():
        print(f"SQLite 旧库不存在: {args.sqlite}", file=sys.stderr)
        return 2
    token = args.token
    if not token and args.username and args.password:
        login = _request(args.springboot, "POST", "/system/login", None,
                         {"username": args.username, "password": args.password})
        token = login.get("token")
    if not token:
        print("缺少认证信息：请提供 --token 或 --username/--password", file=sys.stderr)
        return 2

    try:
        report = run(args.springboot, args.sqlite, token, apply=args.apply)
    except Exception as exc:
        print(f"迁移核对失败: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(text, encoding="utf-8")
    return 0 if report["matched"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
