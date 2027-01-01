"""
测试基础设施：独立的 SQLite 测试库 data/wms_test.db，绝不触碰开发库 data/wms.db。

- 在任何应用模块导入前把 DB_PATH 指向测试库（环境变量优先于 .env）；
- 强制关闭真实 LLM 密钥并固定本地 Embedding，保证测试确定性、离线可跑且不产生外部调用费用；
- 删除旧测试库文件后，用与应用首次启动相同的 init_database() 自动建表并写入演示数据；
- 测试通过 TestClient 走真实 FastAPI 中间件、依赖注入与 SQLite 事务（BEGIN IMMEDIATE）；
- 会话结束释放连接池并清理测试库文件（含 -wal/-shm）。
"""

import gc
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEST_DB_FILE = ROOT / "data" / "wms_test.db"
TEST_CHECKPOINT_FILE = ROOT / "data" / "ai_checkpoint_test.db"
os.environ["DB_PATH"] = str(TEST_DB_FILE)
os.environ["CHECKPOINT_DB_PATH"] = str(TEST_CHECKPOINT_FILE)
os.environ["TOKEN_SECRET"] = "test-only-secret-do-not-use-in-production"
# 测试隔离：不读取本地 .env 的真实密钥、禁止访问远程 Embedding（环境变量优先于 .env）。
# LLM_API_KEY 给占位值仅用于 ChatOpenAI 构造（空值会直接抛 Missing credentials），
# 随后把旧识单 llm_extract 替换为立即失败，确保测试不产生任何外部 API 调用。
os.environ["LLM_API_KEY"] = "sk-test-offline-only"
os.environ["LLM_API_BASE"] = "http://127.0.0.1:1/v1"
os.environ["RAG_EMBEDDING_MODE"] = "local"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from core.database import engine, read_engine  # noqa: E402
from core.init_db import init_database  # noqa: E402
from main import app  # noqa: E402

# 旧识单链路（core.automation -> agent.document_parser.extract_structured_items -> llm_extract）
# 默认直接失败并走规则回退，保证测试离线、确定、零外部费用。
import agent.document_parser as _document_parser  # noqa: E402


def _offline_llm_extract(_text: str):
    raise _document_parser.DocumentParseError("test offline: external LLM disabled")


_document_parser.llm_extract = _offline_llm_extract


def _remove_test_db(*, strict: bool = True) -> None:
    """删除测试库文件及 WAL/SHM 伴生文件（含 LangGraph Checkpointer 测试库）。

    Windows 下连接关闭后文件句柄可能短暂残留，先 dispose + GC，再带重试删除；
    会话结束清理时若仍有句柄未释放（进程退出即回收），降级为警告而非让整套测试报错。
    """
    engine.dispose()
    read_engine.dispose()
    gc.collect()
    for _ in range(25):
        try:
            for base in (TEST_DB_FILE, TEST_CHECKPOINT_FILE):
                for suffix in ("", "-wal", "-shm"):
                    path = Path(str(base) + suffix)
                    if path.exists():
                        path.unlink()
            return
        except PermissionError:
            time.sleep(0.2)
    if strict:
        for base in (TEST_DB_FILE, TEST_CHECKPOINT_FILE):  # 启动前必须删净，失败则显式报错
            for suffix in ("", "-wal", "-shm"):
                path = Path(str(base) + suffix)
                if path.exists():
                    path.unlink()
    else:
        print("警告：测试库文件句柄在 Windows 下暂未释放，进程退出后由系统回收", flush=True)


def _prepare_test_database() -> None:
    """重建测试库：先清空旧文件，再自动建表（含索引/约束）与演示数据。"""
    engine.dispose()  # 防御：Windows 下被连接占用的文件无法删除
    _remove_test_db(strict=True)
    init_database()


_prepare_test_database()


@pytest.fixture(scope="session", autouse=True)
def _test_db_cleanup():
    """测试会话结束：关闭连接池并清理测试库文件，开发库不受影响。"""
    yield
    engine.dispose()
    _remove_test_db(strict=False)


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def admin_headers(client):
    resp = client.post("/auth/login", json={"username": "admin", "password": "admin123"})
    assert resp.json()["code"] == 200
    return {"Authorization": "Bearer " + resp.json()["data"]["token"]}


@pytest.fixture(scope="session")
def user_headers(client):
    resp = client.post("/auth/login", json={"username": "user", "password": "user123"})
    assert resp.json()["code"] == 200
    return {"Authorization": "Bearer " + resp.json()["data"]["token"]}


def inventory_row(warehouse_id, location_id, goods_id, batch_no=""):
    """读取库存快照 (qty, frozen_qty)。"""
    with engine.connect() as conn:
        return conn.execute(
            text("""
                SELECT qty, frozen_qty FROM inventory
                WHERE warehouse_id = :w AND location_id = :l
                  AND goods_id = :g AND batch_no = :b
            """),
            {"w": warehouse_id, "l": location_id, "g": goods_id, "b": batch_no},
        ).first()


def log_count(biz_no):
    with engine.connect() as conn:
        return conn.execute(
            text("SELECT COUNT(*) FROM inventory_log WHERE biz_no = :no"), {"no": biz_no}
        ).scalar()


def order_status(table, order_id):
    with engine.connect() as conn:
        return conn.execute(
            text(f"SELECT status FROM {table} WHERE {'stock_in_id' if table == 'stock_in' else 'stock_out_id'} = :id"),
            {"id": order_id},
        ).scalar()


def last_order_id(table):
    with engine.connect() as conn:
        column = "stock_in_id" if table == "stock_in" else "stock_out_id"
        return conn.execute(text(f"SELECT MAX({column}) FROM {table}")).scalar()


def create_document(client, headers, kind, items, **master):
    """创建并提交审核一张单据，返回单据 ID 与单号。"""
    prefix = "/wms/stockIn/" if kind == "in" else "/wms/stockOut/"
    defaults = {"warehouseId": 1, "remark": "pytest"}
    if kind == "in":
        defaults.update({"inType": 4})
    else:
        defaults.update({"outType": 4})
    defaults.update(master)
    payload = {**defaults, "itemList": items}
    resp = client.post(prefix + ("insertStockIn" if kind == "in" else "insertStockOut"),
                       json=payload, headers=headers)
    assert resp.json()["code"] == 200, resp.text
    doc_id = last_order_id("stock_in" if kind == "in" else "stock_out")
    table = "stock_in" if kind == "in" else "stock_out"
    with engine.connect() as conn:
        no = conn.execute(
            text(f"SELECT {'stock_in_no' if kind == 'in' else 'stock_out_no'} FROM {table} WHERE "
                 f"{'stock_in_id' if kind == 'in' else 'stock_out_id'} = :id"),
            {"id": doc_id},
        ).scalar()
    assert client.put(prefix + ("submitStockIn" if kind == "in" else "submitStockOut") + f"/{doc_id}",
                      headers=headers).json()["code"] == 200
    assert client.put(prefix + ("auditStockIn" if kind == "in" else "auditStockOut") + f"/{doc_id}",
                      headers=headers).json()["code"] == 200
    return doc_id, no


def execute_document(client, headers, kind, doc_id):
    prefix = "/wms/stockIn/" if kind == "in" else "/wms/stockOut/"
    action = "executeStockIn" if kind == "in" else "executeStockOut"
    return client.put(prefix + action + f"/{doc_id}", headers=headers)
