"""ES 客户端与通用请求：索引结构与对账策略由各领域模块自己定义。"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from typing import Any

import httpx

from kb.common.config import settings

log = logging.getLogger(__name__)

# 重建时按批读 PG、写 ES，避免一次把全库堆进内存
BULK_BATCH = 500
# API 与 worker 会同时启动；对账与重建用 advisory lock 串行化
SYNC_LOCK_KEY = 27492

_client: httpx.AsyncClient | None = None
# 退出阶段关掉之后不再重建：后台任务仍可能查 ES，重建出来的客户端没人回收
_closed = False


async def get_client() -> httpx.AsyncClient:
    """复用长连接客户端；默认超时按读路径给，写路径逐次覆盖成写超时。

    首次调用才建客户端；close() 之后抛 RuntimeError，不再重建。
    """
    global _client
    if _closed:
        raise RuntimeError("ES 客户端已关闭，进程正在退出")
    # 先落局部变量：全局变量在分支里赋值后，部分检查器仍按 AsyncClient | None 看待
    client = _client
    if client is None:
        client = httpx.AsyncClient(
            base_url=settings.elasticsearch_url.rstrip("/"),
            timeout=settings.es_search_timeout_s,
            # ES 是本地/内网 HTTP：连接池主要用来限制并发和复用 TCP。
            # 不显式配置时会用 httpx 默认池（上限偏大、空闲回收偏快），抖动时容易重连。
            limits=httpx.Limits(
                max_connections=20,
                max_keepalive_connections=10,
                keepalive_expiry=30,
            ),
            # trust_env 默认会读 HTTP_PROXY/ALL_PROXY：本机设了代理时，ES 请求会被
            # 转发到代理，启动对账直接失败。ES 是本地/内网地址，不该走系统代理。
            trust_env=False,
        )
        _client = client
    return client


async def close() -> None:
    """关闭连接客户端并停止重建。"""
    global _client, _closed
    _closed = True
    client = _client
    _client = None
    if client is not None:
        await client.aclose()


# ES 重启后池里可能留着已断的连接：换一条重发一次就成功。
# 只重试连接层错误；超时不重试，否则一轮问答的等待会翻倍。
_SEND_ATTEMPTS = 2


async def request(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> httpx.Response:
    """发一次 ES 请求；断连、协议错这类连接层失败换一条连接重试一次。"""
    attempts = 0
    while True:
        attempts += 1
        try:
            return await client.request(method, url, **kwargs)
        except httpx.TimeoutException:
            raise
        except httpx.TransportError as exc:
            if attempts >= _SEND_ATTEMPTS:
                raise
            log.warning("ES %s %s 连接异常，换一条连接重试：%s", method, url, exc)


async def wait_ready(client: httpx.AsyncClient, window: float = 30.0) -> None:
    """ES 可能比 API 晚就绪（容器冷启动要加载词典），给一段重试窗口。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + window
    last: Exception | None = None
    while True:
        try:
            if (await client.get("/")).status_code == 200:
                return
        except httpx.HTTPError as exc:
            last = exc
        else:
            last = RuntimeError("ES 未就绪")
        if loop.time() >= deadline:
            raise RuntimeError(f"ES 在 {window:.0f}s 内未就绪：{last}") from last
        await asyncio.sleep(1)


async def ensure_index(client: httpx.AsyncClient, index: str, body: dict) -> None:
    """索引不存在才创建。

    API 与 worker 可能同时启动、同时发现索引不存在；后到者收到的 400 是正常的
    并发创建，必须吞掉，否则一次正常启动会变成启动失败。
    """
    if (await request(client, "HEAD", f"/{index}")).status_code != 404:
        return
    resp = await client.put(f"/{index}", json=body, timeout=settings.es_write_timeout_s)
    if resp.status_code == 400 and "resource_already_exists_exception" in resp.text:
        log.info("ES 索引 %s 已由另一个进程创建", index)
        return
    resp.raise_for_status()
    log.info("创建 ES 索引 %s", index)


async def bulk_docs(
    index: str, docs: Sequence[tuple[str | int, dict]], *, wait_refresh: bool = True
) -> None:
    """通用批量写入：每个 (id, body) 一条，任一失败整体报错。

    启动期的整表补写不需要等 refresh，否则每批都要多等一个刷新周期。
    """
    if not docs:
        return
    client = await get_client()
    lines: list[str] = []
    for doc_id, body in docs:
        lines.append(json.dumps({"index": {"_id": doc_id}}))
        lines.append(json.dumps(body))
    resp = await request(
        client,
        "POST",
        f"/{index}/_bulk",
        params={"refresh": "wait_for" if wait_refresh else "false"},
        content=("\n".join(lines) + "\n").encode(),
        headers={"Content-Type": "application/x-ndjson"},
        timeout=settings.es_write_timeout_s,
    )
    resp.raise_for_status()
    payload = resp.json()
    if payload.get("errors"):
        # bulk 的每条结果是 {"index": {...}}，error 嵌在动作名下
        failed = sum(
            1 for item in payload["items"] if any(result.get("error") for result in item.values())
        )
        raise RuntimeError(f"ES 批量写入失败 {failed} 条（共 {len(docs)} 条）")


async def delete_by_query(
    index: str, query: dict, *, refresh: bool = True, include_unrefreshed: bool = False
) -> None:
    """按查询删文档；默认立即刷新。索引不存在时视为已清空。

    清理派生数据的旧条目（编辑重发丢掉的那几轮）可以关掉刷新：紧接着还会写入新条目，
    没有读方要求此刻可见，而每次强制刷新都是一次段合并开销。
    """
    client = await get_client()
    if include_unrefreshed:
        # 删除查询只看可搜索快照，先让尚未刷新的写入可见。
        visible = await request(
            client, "POST", f"/{index}/_refresh", timeout=settings.es_write_timeout_s
        )
        if visible.status_code == 404:
            return
        visible.raise_for_status()
    resp = await request(
        client,
        "POST",
        f"/{index}/_delete_by_query",
        params={"refresh": "true" if refresh else "false", "conflicts": "proceed"},
        json={"query": query},
        timeout=settings.es_write_timeout_s,
    )
    if resp.status_code != 404:
        resp.raise_for_status()
