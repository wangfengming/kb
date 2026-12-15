"""启动期数据库等待：不连真实 PG，只验证预算、重试与异常语义。"""

import asyncio
import time

import pytest
import sqlalchemy.exc as sa_exc

from kb.common import db as db_module


def test_wait_for_db_returns_after_retry(monkeypatch):
    """第一次连不上、第二次成功：正常返回，建表被重试过一次。"""
    attempts: list[int] = []

    async def flaky_schema() -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("库还没起")

    async def ok_scalar(sql: str, params: dict | None = None) -> int:
        return 1

    monkeypatch.setattr(db_module, "init_schema", flaky_schema)
    monkeypatch.setattr(db_module, "scalar", ok_scalar)

    asyncio.run(db_module.wait_for_db(timeout=0.2, retry_interval=0.01))

    assert len(attempts) == 2


def test_wait_for_db_raises_last_error_on_timeout(monkeypatch):
    """预算耗尽抛真实原因；裸 raise 只会抛 RuntimeError，把「连不上」盖掉。"""

    async def down() -> None:
        raise OSError("连接被拒")

    monkeypatch.setattr(db_module, "init_schema", down)

    with pytest.raises(OSError, match="连接被拒"):
        asyncio.run(db_module.wait_for_db(timeout=0.05, retry_interval=0.01))


def test_wait_for_db_makes_no_attempt_without_budget(monkeypatch):
    """预算为 0 不发起尝试：给明确失败原因，而不是让 asyncpg 交回空超时。"""
    attempts: list[int] = []

    async def should_not_run() -> None:
        attempts.append(1)

    monkeypatch.setattr(db_module, "init_schema", should_not_run)

    with pytest.raises(TimeoutError, match="0s 内未就绪"):
        asyncio.run(db_module.wait_for_db(timeout=0))

    assert attempts == []


def test_wait_for_db_cuts_a_hanging_attempt(monkeypatch):
    """单轮卡住（DDL 等锁、连接半死）也必须在预算内被切断，不能无限等。"""

    async def hang() -> None:
        await asyncio.sleep(10)

    monkeypatch.setattr(db_module, "init_schema", hang)

    started = time.monotonic()
    with pytest.raises(TimeoutError):
        asyncio.run(db_module.wait_for_db(timeout=0.1, retry_interval=0.01))

    assert time.monotonic() - started < 1


def test_wait_for_db_fails_fast_on_sql_error(monkeypatch):
    """SQL 本身的错误重试没有意义，必须立刻抛出而不是等满预算。"""

    async def bad_sql() -> None:
        raise sa_exc.DBAPIError("CREATE TABLE x", {}, Exception("syntax error"))

    monkeypatch.setattr(db_module, "init_schema", bad_sql)

    with pytest.raises(sa_exc.DBAPIError, match="syntax error"):
        asyncio.run(db_module.wait_for_db(timeout=30))


def test_wait_for_db_retries_invalidated_connection(monkeypatch):
    """池里连接被服务端踢掉（PG 重启）属于连接问题：重试，不能当成 SQL 错误或
    在判定时抛 AttributeError。"""
    attempts: list[int] = []

    async def dead_conn() -> None:
        attempts.append(1)
        raise sa_exc.InterfaceError(
            "SELECT 1", {}, Exception("连接已断开"), connection_invalidated=True
        )

    monkeypatch.setattr(db_module, "init_schema", dead_conn)

    with pytest.raises(sa_exc.InterfaceError, match="连接已断开"):
        asyncio.run(db_module.wait_for_db(timeout=0.05, retry_interval=0.01))

    assert len(attempts) >= 1


def test_close_engine_stops_recreation(monkeypatch):
    """退出阶段后台任务仍可能写库：关池之后不能再建新池。"""
    disposed: list[bool] = []

    class _FakeEngine:
        async def dispose(self) -> None:
            disposed.append(True)

    monkeypatch.setattr(db_module, "_engine", _FakeEngine())
    monkeypatch.setattr(db_module, "_closed", False)

    asyncio.run(db_module.close_engine())

    assert disposed == [True]
    with pytest.raises(RuntimeError, match="已关闭"):
        asyncio.run(db_module.get_engine())
