"""真实 PostgreSQL 并发压测脚本测试（以可控桩验证竞态、幂等与一致性判定）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "pg_concurrency_benchmark.py"
_spec = importlib.util.spec_from_file_location("pg_concurrency_benchmark", SCRIPT)
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def test_latency_stats():
    assert bench.latency_stats([]) == {"avgMs": 0.0, "p50Ms": 0.0, "p95Ms": 0.0}
    stats = bench.latency_stats([10, 20, 30, 40, 50, 60, 70, 80, 90, 100])
    assert stats["avgMs"] == 55.0
    assert stats["p50Ms"] == 60.0
    assert stats["p95Ms"] == 100.0


def test_run_detects_oversell_and_idempotency(monkeypatch):
    """并发执行 20 抢 10：恰好 10 成功、库存归零、幂等只建 1 张。"""
    requests: list[tuple[str, str]] = []
    doc_seq = [100]
    stock = [10]
    batch = [""]
    attempts: dict[int, int] = {}
    by_request_id: dict[str, int] = {}

    def fake_request(base_url, method, path, token, body=None, timeout=20.0):
        requests.append((method, path))
        if path == "/warehouse/inventory/change":
            batch[0] = body["batchNo"]
            return {}
        if path == "/warehouse/documents/draft":
            rid = body.get("requestId")
            if rid in by_request_id:
                return {"documentId": by_request_id[rid], "documentNo": f"D{by_request_id[rid]}"}
            doc_seq[0] += 1
            by_request_id[rid] = doc_seq[0]
            return {"documentId": doc_seq[0], "documentNo": f"D{doc_seq[0]}"}
        if path.endswith("/submit") or path.endswith("/audit"):
            return {"status": 2}
        if path.endswith("/execute"):
            doc_id = int(path.split("/")[-2])
            attempts[doc_id] = attempts.get(doc_id, 0) + 1
            if stock[0] <= 0:
                raise RuntimeError("库存不足")
            stock[0] -= 1
            return {"status": 3}
        if path.startswith("/warehouse/inventory?"):
            return [{"qty": stock[0], "frozenQty": 0, "batchNo": batch[0]}]
        return {}

    monkeypatch.setattr(bench, "_request", fake_request)
    monkeypatch.setattr(bench, "pg_snapshot", lambda *_a, **_k: None)

    report = bench.run("http://localhost:8080", "jwt", buyers=20, stock=10, workers=8,
                       warehouse_id=1, goods_id=2, location_id=2)
    assert report["matched"] is True
    assert report["results"]["success"] == 10
    assert report["results"]["failed"] == 10
    assert report["results"]["finalQty"] == 0
    assert report["results"]["idempotentUniqueDocuments"] == 1
    assert report["timing"]["throughputPerS"] > 0


def test_run_reports_idempotency_failure(monkeypatch):
    """同一 requestId 建出多张单据时明确报告差异并返回 matched=False。"""
    seq = [0]

    def fake_request(base_url, method, path, token, body=None, timeout=20.0):
        if path == "/warehouse/documents/draft":
            seq[0] += 1
            return {"documentId": seq[0], "documentNo": f"D{seq[0]}"}
        if path.endswith("/submit") or path.endswith("/audit") or path.endswith("/execute"):
            return {"status": 3}
        if path.startswith("/warehouse/inventory?"):
            return [{"qty": 0, "frozenQty": 0}]
        return {}

    monkeypatch.setattr(bench, "_request", fake_request)
    monkeypatch.setattr(bench, "pg_snapshot", lambda *_a, **_k: {"qty": 0, "frozenQty": 0})
    report = bench.run("http://localhost:8080", "jwt", buyers=2, stock=0, workers=2,
                       warehouse_id=1, goods_id=2, location_id=2)
    assert report["matched"] is False
    assert any("幂等失败" in d for d in report["differences"])
