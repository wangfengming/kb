"""Redis 连接池：在 arq 默认参数上补读超时、连接上限与空闲探活。

arq 的 create_pool 只透传 RedisSettings 里的字段，socket_timeout 与
health_check_interval 传不进去，所以 API 侧自己拼池；worker 的池由 arq 建，
只能共用 RedisSettings 能表达的部分（连接上限）。
"""

from __future__ import annotations

import asyncio
import logging

from arq.connections import ArqRedis, RedisSettings
from redis.exceptions import RedisError

from kb.common.config import settings

log = logging.getLogger(__name__)


def redis_settings() -> RedisSettings:
    """Redis 参数：API 与 worker 共用来源，worker 侧由 arq 拿它建池。"""
    conf = RedisSettings.from_dsn(settings.redis_url)
    conf.max_connections = settings.redis_max_connections
    return conf


def build_client(conf: RedisSettings | None = None) -> ArqRedis:
    """按统一参数建客户端；不连服务，连接在第一条命令时懒建。"""
    conf = conf or redis_settings()
    return ArqRedis(
        host=conf.host,
        port=conf.port,
        unix_socket_path=conf.unix_socket_path,
        db=conf.database,
        username=conf.username,
        password=conf.password,
        encoding="utf8",
        ssl=conf.ssl,
        ssl_keyfile=conf.ssl_keyfile,
        ssl_certfile=conf.ssl_certfile,
        ssl_cert_reqs=conf.ssl_cert_reqs,
        ssl_ca_certs=conf.ssl_ca_certs,
        ssl_ca_data=conf.ssl_ca_data,
        ssl_check_hostname=conf.ssl_check_hostname,
        socket_connect_timeout=conf.conn_timeout,
        # Redis 活着但不响应时，单条命令最多等这么久，别把 HTTP 请求一起挂住
        socket_timeout=settings.redis_socket_timeout_s,
        # 空闲连接复用前先探活；redis-py 5 取连接时也会校验，这里多一层
        health_check_interval=settings.redis_health_check_interval_s,
        max_connections=conf.max_connections or settings.redis_max_connections,
        retry=conf.retry,
        retry_on_timeout=conf.retry_on_timeout,
        retry_on_error=conf.retry_on_error,
    )


async def create_redis(
    conf: RedisSettings | None = None, *, retries: int | None = None
) -> ArqRedis:
    """建池并确认可用；Redis 迟到时按 arq 的节奏重试，别让 API 起不来。"""
    conf = conf or redis_settings()
    remaining = conf.conn_retries if retries is None else retries
    while True:
        client = build_client(conf)
        try:
            await client.ping()
            return client
        # ConnectionError / TimeoutError 都是 OSError 的子类
        except (OSError, RedisError) as exc:
            # 失败的客户端也要关掉，别把连接留在池里
            await client.aclose()
            if remaining <= 0:
                raise
            log.warning("Redis 连接失败：%s，还剩 %d 次重试", exc, remaining)
            remaining -= 1
            await asyncio.sleep(conf.conn_retry_delay)
