"""Redis 连接池参数：只看建出来的池配置，不连服务。"""

import asyncio

import pytest
from arq.connections import RedisSettings
from redis.asyncio.connection import SSLConnection

from kb.common import redis as redis_module
from kb.common.config import settings


def test_build_client_applies_timeouts_and_cap():
    conf = RedisSettings.from_dsn("redis://127.0.0.1:6379/0")
    client = redis_module.build_client(conf)
    kwargs = client.connection_pool.connection_kwargs

    assert kwargs["socket_timeout"] == settings.redis_socket_timeout_s
    assert kwargs["socket_connect_timeout"] == conf.conn_timeout
    assert kwargs["health_check_interval"] == settings.redis_health_check_interval_s
    assert client.connection_pool.max_connections == settings.redis_max_connections


def test_redis_settings_caps_worker_pool():
    """worker 由 arq 建池，只能靠 RedisSettings 限制连接数。"""
    conf = redis_module.redis_settings()

    assert conf.max_connections == settings.redis_max_connections


def test_build_client_keeps_ssl_fields():
    """传进来的 SSL 配置不能被静默丢掉，否则 rediss + 客户端证书会连不上。"""
    conf = RedisSettings.from_dsn("rediss://127.0.0.1:6379/0")
    conf.ssl_ca_certs = "/tmp/ca.pem"
    conf.ssl_check_hostname = True
    pool = redis_module.build_client(conf).connection_pool
    kwargs = pool.connection_kwargs

    assert pool.connection_class is SSLConnection
    assert kwargs["ssl_ca_certs"] == "/tmp/ca.pem"
    assert kwargs["ssl_check_hostname"] is True


class _FakeClient:
    """只实现建池探测用到的两个方法。"""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.closed = 0

    async def ping(self) -> bool:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("redis 没起")
        return True

    async def aclose(self) -> None:
        self.closed += 1


def _conf() -> RedisSettings:
    """连一个必然没起的端口；重试间隔设 0，测试别真等。"""
    conf = RedisSettings.from_dsn("redis://127.0.0.1:6399/0")
    conf.conn_retry_delay = 0
    return conf


def test_create_redis_retries_and_closes_failed_clients(monkeypatch):
    first, second = _FakeClient(2), _FakeClient(0)
    queue = [first, second]
    monkeypatch.setattr(redis_module, "build_client", lambda conf=None: queue.pop(0))

    client = asyncio.run(redis_module.create_redis(_conf(), retries=3))

    assert client is second
    assert first.closed == 1


def test_create_redis_raises_after_retries(monkeypatch):
    clients = [_FakeClient(9) for _ in range(3)]
    queue = list(clients)
    monkeypatch.setattr(redis_module, "build_client", lambda conf=None: queue.pop(0))

    with pytest.raises(ConnectionError):
        asyncio.run(redis_module.create_redis(_conf(), retries=2))

    assert [client.closed for client in clients] == [1, 1, 1]
