"""数据库连接：SQLAlchemy async 引擎（asyncpg 驱动）。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg
import sqlalchemy.exc as sa_exc
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from kb.common.config import settings

_engine: AsyncEngine | None = None


async def get_engine() -> AsyncEngine:
    """返回全局 async 引擎；底层驱动仍是 asyncpg。"""
    global _engine
    if _engine is None:
        dsn = settings.database_url
        if dsn.startswith("postgresql://"):
            dsn = dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
        # 常驻 4 + 溢出 4 = 8 条，和迁移前 asyncpg 的 max_size=8 对齐。
        # pool_size 同时是“留在池里的条数上限”，溢出连接归还即断开，
        # 写成 1 会让每条并发请求都现场建连（实测建连 3.7ms，复用查询 0.34ms）
        _engine = create_async_engine(
            dsn,
            pool_size=4,
            max_overflow=4,
            # 池满时 5s 内快速失败，不学默认值把请求挂 30s
            pool_timeout=5,
            # PG 重启或休眠唤醒后池里可能是死连接，取用前先探活
            pool_pre_ping=True,
            pool_recycle=1800,
            # 病态查询最多占连接 30s，别无限期钉住一条
            connect_args={"command_timeout": 30},
        )
    return _engine


@asynccontextmanager
async def get_conn() -> AsyncIterator[AsyncConnection]:
    """从引擎取一条连接；只读查询直接用，写操作自行包 begin() 提交。"""
    engine = await get_engine()
    async with engine.connect() as conn:
        yield conn


@asynccontextmanager
async def begin_conn() -> AsyncIterator[AsyncConnection]:
    """写事务：拿连接即开事务，块退出自动提交 / 异常回滚。

    SQLAlchemy 连接有 autobegin 语义：先执行过语句就不能再显式 begin，
    所以写操作必须从这个入口进，不要在 get_conn 的连接上补 begin()。
    """
    engine = await get_engine()
    async with engine.begin() as conn:
        yield conn


async def scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    """执行单条 text() 查询取第一列；健康检查这类一次性读用。"""
    async with get_conn() as conn:
        return (await conn.execute(text(sql), params or {})).scalar()


async def init_schema() -> None:
    """执行 schema.sql（幂等）。本地库用户即超级用户，可建扩展。

    SQLAlchemy 的 asyncpg 适配层走 PREPARE 协议，多语句脚本无法一次执行；
    建表只在启动时跑一次，这里直接用 asyncpg 连接。
    """
    sql = (Path(__file__).resolve().parent.parent / "schema.sql").read_text(encoding="utf-8")
    conn = await asyncpg.connect(settings.database_url)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


async def close_engine() -> None:
    """释放连接池；进程退出时调用。"""
    global _engine
    if _engine is not None:
        await _engine.dispose()
        _engine = None


async def wait_for_db(timeout: float = 30) -> None:
    """数据库未就绪时重试，超时后抛出最后一次异常。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        try:
            await init_schema()
            # 顺手预热引擎：建表走裸连接，第一条业务请求不必再付建池成本
            await scalar("SELECT 1")
            return
        except (OSError, asyncpg.PostgresError):
            pass
        except sa_exc.DBAPIError as exc:
            # 只有连接问题才值得等（库未起 / 认证慢）；SQL 本身的错误重试没有意义
            if not exc.is_disconnect and not isinstance(exc.orig, ConnectionError | OSError):
                raise
        if loop.time() > deadline:
            raise
        await asyncio.sleep(1)
