"""共享 HTTP 客户端与重试策略：只重试「换时间再试会好」的失败。"""

from __future__ import annotations

import asyncio
import logging
import time

import httpx

from kb.common.errors import ProviderError

# 正常外部调用远低于这个值；只有明显变慢才单独记录，避免日志被刷屏
SLOW_CALL_MS = 800
# 失败重试的退避基数；测试里改成 0，避免用例真的睡
RETRY_BASE_DELAY_S = 0.5

log = logging.getLogger(__name__)

_client: httpx.AsyncClient | None = None
# 退出阶段关掉之后不再重建：后台任务仍可能发请求，重建出来的池没人回收
_closed = False


def client() -> httpx.AsyncClient:
    """复用共享长连接客户端；close_client() 之后抛 ProviderError，不再重建。"""
    global _client
    if _closed:
        raise ProviderError("HTTP 客户端已关闭，进程正在退出")
    # 先落局部变量：全局变量在分支里赋值后，部分检查器仍按 AsyncClient | None 看待
    http_client = _client
    if http_client is None:
        http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(60, connect=10),
            # httpx 默认的 keep-alive 很短：检索空闲一两分钟后，下一条 query 要重新
            # 建连（DNS + TCP + TLS）；解析抖动或网络慢时会把首条检索拖到 1s 以上。
            limits=httpx.Limits(
                max_connections=20,
                max_keepalive_connections=10,
                keepalive_expiry=300,
            ),
        )
        _client = http_client
    return http_client


async def close_client() -> None:
    """关闭共享客户端并停止重建；进程退出时调用。"""
    global _client, _closed
    _closed = True
    http_client = _client
    _client = None
    if http_client is not None:
        await http_client.aclose()


async def _post_json(url: str, body: dict, headers: dict, what: str) -> dict:
    """POST 一次并解析 JSON；只重试「换时间再试会好」的失败。

    429 与 5xx/网络错误重试，4xx（KEY 错、参数错）直接抛，避免把永久错误
    重试三遍；429 优先按供应商给的 Retry-After 退避。
    """
    last: Exception | None = None
    for attempt in range(3):
        started = time.perf_counter()
        try:
            resp = await client().post(url, json=body, headers=headers)
            elapsed = (time.perf_counter() - started) * 1000
            if resp.status_code >= 500:
                raise ProviderError(f"{what}服务 {resp.status_code}", retryable=True)
            if resp.status_code == 429:
                raise ProviderError(
                    f"{what}触发限流 429",
                    retryable=True,
                    retry_after=_retry_after(resp),
                )
            if resp.status_code >= 400:
                detail = resp.text[:300]
                raise ProviderError(f"{what}调用失败 {resp.status_code}: {detail}")
            if elapsed >= SLOW_CALL_MS:
                log.warning("%s 请求慢：%.0fms（第 %d 次）", what, elapsed, attempt + 1)
            try:
                return resp.json()
            except ValueError as exc:
                raise ProviderError(f"{what}返回的不是 JSON", retryable=True) from exc
        except (httpx.HTTPError, ProviderError) as exc:
            elapsed = (time.perf_counter() - started) * 1000
            last = exc
            retryable = exc.retryable if isinstance(exc, ProviderError) else True
            if not retryable:
                log.warning("%s 调用失败：%.0fms %s", what, elapsed, exc)
                raise
            if attempt >= 2:
                break
            delay = RETRY_BASE_DELAY_S * (attempt + 1)
            if isinstance(exc, ProviderError) and exc.retry_after is not None:
                delay = min(exc.retry_after, 10.0)
            log.warning(
                "%s 第 %d 次失败：%.0fms，%.1fs 后重试：%s", what, attempt + 1, elapsed, delay, exc
            )
            await asyncio.sleep(delay)
    raise ProviderError(f"{what}请求失败：{last}", retryable=True)


def _retry_after(resp: httpx.Response) -> float | None:
    """供应商 429 的 Retry-After（秒）；缺失或非数字时返回 None 走默认退避。"""
    value = resp.headers.get("retry-after", "").strip()
    if value.isdigit():
        return float(value)
    return None
