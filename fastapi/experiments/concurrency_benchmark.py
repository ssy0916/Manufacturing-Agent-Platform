"""并发任务处理对比实验：串行 vs 多线程 vs asyncio（Semaphore + Queue）。

场景：批量导入 N 条商品数据，每条任务走真实 FastAPI 链路
（参数校验 -> 分类/编码唯一性检查 -> SQLite 写入，事务 BEGIN IMMEDIATE）。

两种负载：
- db：纯数据库写入，单条任务 = 一次 insertGoods；
- io：I/O 混合型，每条先模拟一次外部校验调用（可配置延迟），再写库。

三种执行方式：
- A 串行：一条处理完再处理下一条；
- B 多线程：ThreadPoolExecutor，按并发度扫描 1/2/4/8/16；
- C asyncio：Producer 投递 asyncio.Queue，K 个 Consumer 协程消费，
  Semaphore 限流，阻塞调用用 asyncio.to_thread 卸载到线程。

指标：总耗时、吞吐（任务/秒）、成功/失败数、平均 CPU%、峰值内存（RSS）。
结果：终端打印对比表，并写入 experiments/results/benchmark_<时间戳>.json。

用法（fastapi/ 目录下）：
    .venv/Scripts/python -m experiments.concurrency_benchmark
    .venv/Scripts/python -m experiments.concurrency_benchmark --tasks 1000 --io-latency-ms 10

实验使用独立数据库 data/wms_experiment.db，每次运行前重建，绝不触碰开发库。
"""

import argparse
import asyncio
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

# 保证以脚本方式直接运行也能找到应用模块
BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))

# 必须先于应用模块导入：指向独立实验库
EXPERIMENT_DB = BASE_DIR / "data" / "wms_experiment.db"
os.environ["DB_PATH"] = str(EXPERIMENT_DB)
os.environ.setdefault("TOKEN_SECRET", "experiment-only-secret")

from fastapi.testclient import TestClient  # noqa: E402

from core.database import engine, read_engine  # noqa: E402
from core.init_db import init_database  # noqa: E402
from main import app  # noqa: E402

try:
    import psutil
except ImportError:  # 未安装时仅缺失 CPU/内存指标，不影响计时与吞吐
    psutil = None

LEVELS = [1, 2, 4, 8, 16]


def reset_database() -> None:
    """重建实验库：删除旧文件（含 WAL/SHM），按应用初始化流程建表+播种。"""
    engine.dispose()
    read_engine.dispose()
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(EXPERIMENT_DB) + suffix)
        if path.exists():
            path.unlink()
    init_database()


def login_headers() -> dict:
    with TestClient(app) as client:
        resp = client.post("/auth/login", json={"username": "admin", "password": "admin123"})
        return {"Authorization": "Bearer " + resp.json()["data"]["token"]}


class ResourceSampler:
    """后台线程周期性采样当前进程的 CPU% 与 RSS，输出平均值与峰值。"""

    def __init__(self, interval: float = 0.05):
        self.interval = interval
        self.cpu_samples: list[float] = []
        self.rss_peak = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        proc = psutil.Process()
        proc.cpu_percent(None)  # 首次调用建立基准
        while not self._stop.is_set():
            self.cpu_samples.append(proc.cpu_percent(None))
            self.rss_peak = max(self.rss_peak, proc.memory_info().rss)
            time.sleep(self.interval)

    def __enter__(self):
        if psutil is not None:
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)

    @property
    def cpu_avg(self) -> float | None:
        return round(sum(self.cpu_samples) / len(self.cpu_samples), 1) if self.cpu_samples else None

    @property
    def rss_peak_mb(self) -> float | None:
        return round(self.rss_peak / 1024 / 1024, 1) if self.rss_peak else None


class Benchmark:
    """组织一次完整实验：构造任务 -> 三种方式执行 -> 汇总指标。"""

    def __init__(self, tasks: int, io_latency_ms: float):
        self.tasks = tasks
        self.io_latency = io_latency_ms / 1000
        self.headers = login_headers()
        self.run_id = uuid4().hex[:8]
        self._tls = threading.local()  # 每线程复用一个 TestClient，避免反复建连
        self._clients: list[TestClient] = []
        self._clients_lock = threading.Lock()

    # ---------- 任务定义 ----------

    def _client(self) -> TestClient:
        client = getattr(self._tls, "client", None)
        if client is None:
            # 不进入上下文：避免每线程重复跑 lifespan（Alembic 迁移），
            # 数据库已由 reset_database() 显式初始化
            client = TestClient(app)
            self._tls.client = client
            with self._clients_lock:
                self._clients.append(client)
        return client

    def _close_clients(self) -> None:
        """释放本线程池/事件循环用过的全部 TestClient。"""
        with self._clients_lock:
            clients, self._clients = self._clients, []
        for client in clients:
            client.close()
        self._tls.__dict__.clear()

    def _insert_goods(self, prefix: str, index: int, simulate_io: bool) -> bool:
        if simulate_io:
            time.sleep(self.io_latency)  # 模拟外部校验/API 调用等 I/O 等待
        resp = self._client().post(
            "/wms/goods/insertGoods",
            json={
                "goodsCode": f"BENCH-{prefix}-{index:06d}",
                "goodsName": f"并发实验商品 {index}",
                "categoryId": 1,
                "unit": "个",
            },
            headers=self.headers,
        )
        return resp.status_code == 200 and resp.json().get("code") == 200

    def _prefix(self, mode: str, concurrency: int, simulate_io: bool) -> str:
        """每种方式/并发度使用独立编码前缀，保证跨运行唯一。"""
        workload = "io" if simulate_io else "db"
        return f"{self.run_id}-{workload}-{mode[:2]}{concurrency}"

    # ---------- 三种执行方式 ----------

    def run_serial(self, simulate_io: bool) -> dict:
        prefix = self._prefix("serial", 1, simulate_io)
        try:
            with ResourceSampler() as sampler:
                start = time.perf_counter()
                success = sum(1 for i in range(self.tasks) if self._insert_goods(prefix, i, simulate_io))
                elapsed = time.perf_counter() - start
            return self._result("serial", 1, simulate_io, elapsed, success, sampler)
        finally:
            self._close_clients()

    def run_threads(self, workers: int, simulate_io: bool) -> dict:
        prefix = self._prefix("threads", workers, simulate_io)
        try:
            with ResourceSampler() as sampler:
                start = time.perf_counter()
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    success = sum(1 for ok in pool.map(lambda i: self._insert_goods(prefix, i, simulate_io), range(self.tasks)) if ok)
                elapsed = time.perf_counter() - start
            return self._result("threads", workers, simulate_io, elapsed, success, sampler)
        finally:
            self._close_clients()

    def run_asyncio(self, concurrency: int, simulate_io: bool) -> dict:
        """Producer -> asyncio.Queue -> K 个 Consumer，Semaphore 限流。"""
        prefix = self._prefix("asyncio", concurrency, simulate_io)

        async def driver() -> int:
            queue: asyncio.Queue[int] = asyncio.Queue(maxsize=concurrency * 2)
            semaphore = asyncio.Semaphore(concurrency)
            success = 0

            async def consume() -> None:
                nonlocal success
                while True:
                    index = await queue.get()
                    if index is None:
                        queue.task_done()
                        return
                    async with semaphore:
                        # SQLite/HTTP 客户端为同步调用，卸载到线程避免阻塞事件循环
                        if await asyncio.to_thread(self._insert_goods, prefix, index, simulate_io):
                            success += 1
                    queue.task_done()

            consumers = [asyncio.create_task(consume()) for _ in range(concurrency)]
            for i in range(self.tasks):
                await queue.put(i)
            for _ in consumers:
                await queue.put(None)  # 哨兵：通知 Consumer 退出
            await queue.join()
            await asyncio.gather(*consumers)
            return success

        try:
            with ResourceSampler() as sampler:
                start = time.perf_counter()
                success = asyncio.run(driver())
                elapsed = time.perf_counter() - start
            return self._result("asyncio", concurrency, simulate_io, elapsed, success, sampler)
        finally:
            self._close_clients()

    # ---------- 结果汇总 ----------

    def _result(self, mode: str, concurrency: int, simulate_io: bool, elapsed: float, success: int, sampler: ResourceSampler) -> dict:
        return {
            "workload": "io_mixed" if simulate_io else "db_write",
            "mode": mode,
            "concurrency": concurrency,
            "tasks": self.tasks,
            "elapsed_s": round(elapsed, 3),
            "throughput_per_s": round(self.tasks / elapsed, 1),
            "success": success,
            "failed": self.tasks - success,
            "cpu_avg_pct": sampler.cpu_avg,
            "rss_peak_mb": sampler.rss_peak_mb,
        }


def print_report(results: list[dict]) -> None:
    header = (
        f"{'负载':<10}{'方式':<10}{'并发':>4}{'任务':>6}{'耗时(s)':>10}{'吞吐(/s)':>10}{'成功':>6}{'失败':>6}{'CPU%':>8}{'峰值内存MB':>10}"
    )
    print("\n" + header)
    print("-" * len(header.encode("gbk", errors="replace")))
    for r in results:
        cpu = f"{r['cpu_avg_pct']:.1f}" if r["cpu_avg_pct"] is not None else "-"
        rss = f"{r['rss_peak_mb']:.1f}" if r["rss_peak_mb"] is not None else "-"
        print(
            f"{r['workload']:<10}{r['mode']:<10}{r['concurrency']:>4}{r['tasks']:>6}"
            f"{r['elapsed_s']:>10.3f}{r['throughput_per_s']:>10.1f}"
            f"{r['success']:>6}{r['failed']:>6}{cpu:>8}{rss:>10}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="串行/多线程/asyncio 并发处理对比实验")
    parser.add_argument("--tasks", type=int, default=1000, help="每种方式处理的任务数")
    parser.add_argument("--io-latency-ms", type=float, default=10.0, help="io 负载中每条任务模拟的外部调用延迟（毫秒）")
    parser.add_argument("--levels", type=int, nargs="*", default=LEVELS, help="多线程/asyncio 扫描的并发度")
    args = parser.parse_args()

    reset_database()
    print(f"实验库：{EXPERIMENT_DB}（已重建），任务数/方式：{args.tasks}，io 模拟延迟：{args.io_latency_ms}ms")

    results: list[dict] = []
    for simulate_io in (False, True):
        bench = Benchmark(args.tasks, args.io_latency_ms)
        workload = "io_mixed" if simulate_io else "db_write"
        print(f"\n[{workload}] serial ...", flush=True)
        results.append(bench.run_serial(simulate_io))
        for level in args.levels:
            print(f"[{workload}] threads x{level} ...", flush=True)
            results.append(bench.run_threads(level, simulate_io))
            print(f"[{workload}] asyncio x{level} ...", flush=True)
            results.append(bench.run_asyncio(level, simulate_io))

    print_report(results)

    out_dir = BASE_DIR / "experiments" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"benchmark_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out_file.write_text(
        json.dumps(
            {"tasks_per_mode": args.tasks, "io_latency_ms": args.io_latency_ms, "levels": args.levels, "results": results},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n结果已保存：{out_file}")


if __name__ == "__main__":
    main()
