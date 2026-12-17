"""退出阶段释放：单项失败不阻断其余资源，也不能覆盖原异常。"""

import asyncio
import logging

import pytest
from fastapi import FastAPI

from kb import main as main_module
from kb.common.lifecycle import release_all


class _BrokenRedis:
    """模拟 Redis 已断开：关闭时抛连接错误。"""

    async def aclose(self) -> None:
        raise ConnectionError("redis 已断开")


async def _broken_redis() -> _BrokenRedis:
    return _BrokenRedis()


async def _noop() -> None:
    return None


def _patch_startup(monkeypatch) -> None:
    """跳过真实建表与连服务，只留下退出阶段的观测点。"""
    monkeypatch.setattr(main_module, "setup_logging", lambda: None)
    monkeypatch.setattr(main_module, "log_capabilities", lambda: None)
    monkeypatch.setattr(main_module, "wait_for_db", _noop)
    monkeypatch.setattr(main_module.es_index, "ensure_index", _noop)
    monkeypatch.setattr(main_module.conversation_index, "ensure_index", _noop)
    monkeypatch.setattr(main_module.message_index_admin, "ensure_index", _noop)
    monkeypatch.setattr(main_module, "create_redis", _broken_redis)


def _patch_release(monkeypatch, closed: list[str]) -> None:
    def _recorder(name: str):
        async def _record() -> None:
            closed.append(name)

        return _record

    monkeypatch.setattr(main_module, "close_engine", _recorder("engine"))
    monkeypatch.setattr(main_module.es, "close", _recorder("es"))
    monkeypatch.setattr(main_module.providers, "close_client", _recorder("http"))
    monkeypatch.setattr(main_module.providers, "close_models", _recorder("models"))
    monkeypatch.setattr(main_module.observability, "shutdown", _recorder("observability"))


def test_lifespan_continues_after_redis_close_fails(monkeypatch, caplog):
    closed: list[str] = []
    _patch_startup(monkeypatch)
    _patch_release(monkeypatch, closed)

    async def _run() -> None:
        async with main_module.lifespan(FastAPI()):
            pass

    with caplog.at_level(logging.WARNING):
        asyncio.run(_run())

    assert closed == ["engine", "es", "http", "models", "observability"]
    assert "Redis 关闭失败" in caplog.text


def test_lifespan_keeps_body_exception(monkeypatch):
    _patch_startup(monkeypatch)
    _patch_release(monkeypatch, [])

    async def _run() -> None:
        async with main_module.lifespan(FastAPI()):
            raise RuntimeError("业务异常")

    with pytest.raises(RuntimeError, match="业务异常"):
        asyncio.run(_run())


def test_release_all_runs_every_step(caplog):
    done: list[str] = []

    async def _fail() -> None:
        raise OSError("关不掉")

    async def _ok() -> None:
        done.append("es")

    with caplog.at_level(logging.WARNING):
        asyncio.run(release_all([("Redis", _fail), ("ES 客户端", _ok)]))

    assert done == ["es"]
    assert "Redis 关闭失败" in caplog.text
