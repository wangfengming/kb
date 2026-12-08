"""连接池与建表。"""

import asyncio
import json
from pathlib import Path

import asyncpg
from asyncpg.pool import PoolConnectionProxy

from kb.common.config import settings

# pool.acquire() 交出的是代理对象，不是 Connection，两者都要能传进来
Conn = asyncpg.Connection | PoolConnectionProxy

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    """返回全局连接池，首次调用时创建。"""
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            settings.database_url, min_size=1, max_size=8, init=_init_connection
        )
    return _pool


async def _init_connection(conn: asyncpg.Connection) -> None:
    """jsonb 默认读成字符串，前端拿到 '[...]' 会按字符长度算条数。

    注册编解码器后，jsonb 字段在 Python 侧就是 list / dict，写入也直接传对象。
    """
    for name in ("jsonb", "json"):
        await conn.set_type_codec(
            name,
            encoder=json.dumps,
            decoder=json.loads,
            schema="pg_catalog",
        )


async def close_pool() -> None:
    """关闭连接池；进程退出时调用。"""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def init_schema() -> None:
    """执行 schema.sql（幂等）。本地库用户即超级用户，可建扩展。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.execute(_schema_sql())


def _schema_sql() -> str:
    return (Path(__file__).resolve().parent.parent / "schema.sql").read_text(encoding="utf-8")


async def wait_for_db(timeout: float = 30) -> None:
    """数据库未就绪时重试，超时后抛出最后一次异常。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        try:
            await init_schema()
            return
        except (OSError, asyncpg.PostgresError):
            if loop.time() > deadline:
                raise
            await asyncio.sleep(1)

