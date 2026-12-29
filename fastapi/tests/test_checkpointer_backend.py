"""Checkpointer 后端切换测试：SQLite 默认零回归，PostgreSQL 可插拔。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from agent.graphs import checkpointer as ckpt_mod
from core.config import settings


def test_default_sqlite_checkpointer(monkeypatch):
    """默认 sqlite 后端返回 AsyncSqliteSaver。"""
    monkeypatch.setattr(settings, "checkpoint_backend", "sqlite")

    async def _run():
        assert ckpt_mod.checkpoint_backend() == "sqlite"
        async with ckpt_mod.checkpoint_session() as saver:
            assert isinstance(saver, AsyncSqliteSaver)

    asyncio.run(_run())


def test_invalid_backend_falls_back_to_sqlite(monkeypatch):
    """未知后端名安全降级为 sqlite，不阻断线上请求。"""
    monkeypatch.setattr(settings, "checkpoint_backend", "mysql")

    async def _run():
        assert ckpt_mod.checkpoint_backend() == "sqlite"
        async with ckpt_mod.checkpoint_session() as saver:
            assert isinstance(saver, AsyncSqliteSaver)

    asyncio.run(_run())


def test_postgres_requires_url(monkeypatch):
    """postgres 模式缺少连接串时显式报错，避免静默走本地库。"""
    monkeypatch.setattr(settings, "checkpoint_backend", "postgres")
    monkeypatch.setattr(settings, "checkpoint_postgres_url", None)
    assert ckpt_mod.checkpoint_backend() == "postgres"

    async def _run():
        with pytest.raises(RuntimeError, match="checkpoint_postgres_url"):
            async with ckpt_mod.checkpoint_session():
                pass

    asyncio.run(_run())


def test_postgres_uses_async_saver_and_setup(monkeypatch):
    """postgres 模式通过 AsyncPostgresSaver.from_conn_string 建连并自动 setup。"""
    calls: list[str] = []

    async def _noop():
        return None

    fake_saver = SimpleNamespace(setup=_noop)

    @asynccontextmanager
    async def fake_from_conn_string(url):
        calls.append(f"connect:{url}")
        yield fake_saver

    monkeypatch.setattr(settings, "checkpoint_backend", "postgres")
    monkeypatch.setattr(settings, "checkpoint_postgres_url", "postgresql://wms:wms@postgres:5432/wms")
    monkeypatch.setattr(
        "langgraph.checkpoint.postgres.aio.AsyncPostgresSaver.from_conn_string",
        staticmethod(fake_from_conn_string),
    )

    async def _run():
        async with ckpt_mod.checkpoint_session() as saver:
            assert saver is fake_saver
            await saver.setup()

    asyncio.run(_run())
    assert calls == ["connect:postgresql://wms:wms@postgres:5432/wms"]
