"""旧库迁移与一致性核对脚本测试（SQLite 采集、差异识别、导入后核对）。"""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "migrate_to_postgres.py"
_spec = importlib.util.spec_from_file_location("migrate_to_postgres", SCRIPT)
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)


def _legacy_db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    conn.executescript("""
        CREATE TABLE warehouse (warehouse_id INT, warehouse_code TEXT, warehouse_name TEXT);
        CREATE TABLE area (area_id INT, warehouse_id INT, area_code TEXT, area_name TEXT);
        CREATE TABLE location (location_id INT, area_id INT, location_code TEXT);
        CREATE TABLE goods (goods_id INT, goods_code TEXT, goods_name TEXT, unit TEXT, min_stock INT);
        CREATE TABLE inventory (warehouse_id INT, location_id INT, goods_id INT, batch_no TEXT,
                                qty INT, frozen_qty INT);
        CREATE TABLE inventory_log (log_id INT, biz_type INT, biz_no TEXT, warehouse_id INT,
                                    location_id INT, goods_id INT, batch_no TEXT,
                                    before_qty INT, change_qty INT, after_qty INT, create_time TEXT);
        CREATE TABLE stock_in (stock_in_id INT, stock_in_no TEXT, in_type INT, biz_id INT,
                               warehouse_id INT, total_qty INT, status INT, create_by TEXT,
                               create_time TEXT, remark TEXT, request_id TEXT);
        CREATE TABLE stock_out (stock_out_id INT, stock_out_no TEXT, out_type INT, customer_id INT,
                                warehouse_id INT, total_qty INT, status INT, create_by TEXT,
                                create_time TEXT, remark TEXT, request_id TEXT);
    """)
    conn.executemany("INSERT INTO warehouse VALUES (?,?,?)", [(1, "WH01", "主仓")])
    conn.executemany("INSERT INTO area VALUES (?,?,?,?)", [(1, 1, "A01", "A区")])
    conn.executemany("INSERT INTO location VALUES (?,?,?)", [(100, 1, "A-01")])
    conn.executemany("INSERT INTO goods VALUES (?,?,?,?,?)", [(10, "G10", "螺丝", "盒", 5)])
    conn.executemany("INSERT INTO inventory VALUES (?,?,?,?,?,?)", [
        (1, 100, 10, "", 30, 2), (1, 100, 10, "B1", 10, 0),
    ])
    conn.executemany("INSERT INTO inventory_log VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        (1, 1, "IN-1", 1, 100, 10, "", 0, 40, 40, "2026-01-01"),
    ])
    conn.executemany("INSERT INTO stock_in VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        (1, "IN-1", 1, None, 1, 40, 3, "admin", "2026-01-01", "", "req-1"),
    ])
    conn.executemany("INSERT INTO stock_out VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        (1, "OUT-1", 2, 1, 1, 5, 3, "admin", "2026-01-02", "", "req-2"),
    ])
    conn.commit()
    return conn


def test_collect_and_compare_snapshots(tmp_path):
    """SQLite 采集口径与 PG 快照一致；篡改目标后能精确报出差异。"""
    db = tmp_path / "legacy.db"
    with _legacy_db(db) as conn:
        collected = migrate.collect_sqlite_snapshot(conn)
    src = collected["snapshot"]
    payload = collected["payload"]
    assert payload["goods"][0]["safetyStock"] == 5
    assert payload["ledger"][0]["requestId"] == "migrate-1"
    assert len(payload["documents"]) == 2
    assert src["inventory"] == [{"goodsId": 10, "warehouseId": 1, "qty": 40, "frozenQty": 2}]
    assert src["ledger"] == {"count": 1, "sumDelta": 40}

    import copy
    assert migrate.compare_snapshots(src, copy.deepcopy(src))["matched"] is True

    target = copy.deepcopy(src)
    target["inventory"][0]["qty"] = 39
    target["ledger"]["count"] = 0
    target["goods"][0]["safetyStock"] = 9
    report = migrate.compare_snapshots(src, target)
    assert report["matched"] is False
    assert report["differenceCount"] == 3
    assert any("库存数量不一致" in d for d in report["differences"])
    assert any("ledger.count 不一致" in d for d in report["differences"])
    assert any("安全库存不一致" in d for d in report["differences"])


def test_run_applies_then_reconciles(monkeypatch, tmp_path):
    """--apply 先幂等导入载荷，再用 /warehouse/reconcile 快照核对。"""
    db = tmp_path / "legacy.db"
    with _legacy_db(db) as conn:
        collected = migrate.collect_sqlite_snapshot(conn)
    calls: list[tuple[str, str]] = []

    def fake_request(base_url, method, path, token, body=None):
        calls.append((method, path))
        if path.endswith("/migrate/import"):
            assert body == collected["payload"]
            return {"inserted": {"warehouses": 1}, "skipped": {"warehouses": 0}}
        assert token == "jwt-token"
        return collected["snapshot"]

    monkeypatch.setattr(migrate, "_request", fake_request)
    report = migrate.run("http://localhost:8080", db, "jwt-token", apply=True)
    assert report["matched"] is True
    assert calls == [("POST", "/warehouse/migrate/import"), ("GET", "/warehouse/reconcile")]
    assert report["importResult"]["inserted"]["warehouses"] == 1
