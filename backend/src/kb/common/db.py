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
# 退出阶段关池之后不再重建：后台任务仍可能写库，重建出来的池没人回收
_closed = False
# 脚本位置在导入期算好：init_schema 是 async 函数，Path.resolve 属阻塞调用
_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "schema.sql"


async def get_engine() -> AsyncEngine:
    """返回全局 async 引擎；底层驱动仍是 asyncpg。

    首次调用才建池；close_engine() 之后抛 RuntimeError，不再重建。
    """
    global _engine
    if _closed:
        raise RuntimeError("数据库连接池已关闭，进程正在退出")
    # 先落局部变量：全局变量在分支里赋值后，部分检查器仍按 AsyncEngine | None 看待
    engine = _engine
    if engine is None:
        dsn = settings.database_url
        if dsn.startswith("postgresql://"):
            dsn = dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
        # 常驻 4 + 溢出 4 = 8 条，和迁移前 asyncpg 的 max_size=8 对齐。
        # pool_size 同时是“留在池里的条数上限”，溢出连接归还即断开，
        # 写成 1 会让每条并发请求都现场建连（实测建连 3.7ms，复用查询 0.34ms）
        engine = create_async_engine(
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
        _engine = engine
    return engine


@asynccontextmanager
async def get_conn() -> AsyncIterator[AsyncConnection]:
    """从引擎取一条连接；只读查询用，写操作走 begin_conn。"""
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
    """执行 schema.sql（幂等）、按需建扩展与表；失败原样抛出，重试由调用方决定。

    建表只在启动时跑一次，用裸 asyncpg 连接：SQLAlchemy 适配层走 PREPARE 协议，
    多语句脚本无法一次执行。
    """
    sql = await asyncio.to_thread(_SCHEMA_PATH.read_text, encoding="utf-8")
    conn = await asyncpg.connect(settings.database_url)
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


async def close_engine() -> None:
    """释放连接池并停止重建；进程退出时调用。"""
    global _engine, _closed
    _closed = True
    engine = _engine
    _engine = None
    if engine is not None:
        await engine.dispose()


# 参数是跨重试的总预算：每一轮已用 asyncio.timeout(remaining) 分片包裹，
# 超出预算要抛最后一次真实异常，不能整体包一层 atimeout 统一转成 TimeoutError
async def wait_for_db(
    timeout: float = 30,  # noqa: ASYNC109
    retry_interval: float = 1.0,
) -> None:
    """等数据库就绪并建表，总预算 timeout 秒；成功返回时池已预热。

    整轮尝试（建连、建表、预热）与重试间隔都受剩余预算约束，预算耗尽即抛最后一次
    异常；timeout 不大于 0 时不发起任何尝试。连接类失败按 retry_interval 重试，
    SQL 本身的错误重试没有意义、立即抛出。
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    last_exc: BaseException | None = None
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise last_exc or TimeoutError(f"数据库 {timeout}s 内未就绪")
        try:
            # 整轮套一层预算：DDL 等锁、连接半死都不会拖过 timeout
            async with asyncio.timeout(remaining):
                await init_schema()
                # 顺手预热引擎：建表走裸连接，第一条业务请求不必再付建池成本
                await scalar("SELECT 1")
            return
        except (OSError, asyncpg.PostgresError) as exc:
            last_exc = exc
        except sa_exc.DBAPIError as exc:
            # connection_invalidated 是 SQLAlchemy 标记连接已废的信号（PG 重启后池里的死连接）
            if not (exc.connection_invalidated or isinstance(exc.orig, OSError)):
                raise
            last_exc = exc
        await asyncio.sleep(min(retry_interval, deadline - loop.time()))
