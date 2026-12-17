"""Langfuse 观测：整轮问答、模型调用、工具与检索的追踪。

生产约束：
- 未配置 KEY 时全部降级为空操作，观测不能影响问答；
- 客户端初始化、上报、关闭失败只记日志，不向调用方抛异常；
- 上报内容按长度截断，避免把整篇文档写进观测库。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractContextManager, ExitStack, asynccontextmanager
from functools import cache, wraps
from types import TracebackType
from typing import TYPE_CHECKING, Any, Literal, ParamSpec, TypeVar, cast

from langchain_core.runnables import RunnableConfig

from kb.common.config import settings
from kb.common.pii import redact_value

if TYPE_CHECKING:
    from langchain_core.callbacks import BaseCallbackHandler

log = logging.getLogger(__name__)
P = ParamSpec("P")
R = TypeVar("R")
type ObservedType = Literal[
    "generation",
    "embedding",
    "span",
    "agent",
    "tool",
    "chain",
    "retriever",
    "evaluator",
    "guardrail",
]

_client: Any = None
_client_ready = False
_closed = False


def enabled() -> bool:
    """两个 KEY 都配了才启用；host 与采样率都有默认值。"""
    # 测试进程默认不导出：否则 pytest 夹具与 SSRF 用例会污染观测库
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return bool(
        settings.langfuse_tracing_enabled
        and settings.langfuse_public_key
        and settings.langfuse_secret_key
    )


def _mask(*, data: Any, **_: Any) -> Any:
    """导出前先脱敏再截断，限制单字段体积，也避免把手机号/身份证写进观测库。"""
    return _truncate(redact_value(data), max(0, settings.langfuse_max_chars))


def _truncate(value: Any, limit: int) -> Any:
    if isinstance(value, str):
        if not limit or len(value) <= limit:
            return value
        return value[:limit] + "…"
    if isinstance(value, dict):
        return {str(key): _truncate(item, limit) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_truncate(item, limit) for item in value]
    return value


def client() -> Any | None:
    """惰性构造客户端；未启用或构造失败返回 None，调用方按无观测处理。"""
    global _client, _client_ready
    if _closed:
        return None
    if _client_ready:
        return _client
    _client_ready = True
    if not enabled():
        return None
    try:
        from langfuse import Langfuse

        # OTel 资源在 SDK 初始化时读取；不设会变成 unknown_service:python3
        os.environ.setdefault("OTEL_SERVICE_NAME", settings.langfuse_service_name)
        _client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            host=settings.langfuse_host,
            environment=settings.langfuse_environment or None,
            release=settings.langfuse_release or None,
            sample_rate=settings.langfuse_sample_rate,
            timeout=settings.langfuse_timeout_s,
            tracing_enabled=settings.langfuse_tracing_enabled,
            mask=_mask,
        )
    except Exception as exc:  # noqa: BLE001 - 观测不可用不能阻断服务
        log.warning("Langfuse 初始化失败，观测已禁用：%s", exc)
        _client = None
    return _client


@cache
def _handler() -> BaseCallbackHandler | None:
    """LangChain 回调；复用一份实例，内部按 run 维护状态。"""
    if client() is None:
        return None
    try:
        from langfuse.langchain import CallbackHandler

        return CallbackHandler(public_key=settings.langfuse_public_key)
    except Exception as exc:  # noqa: BLE001 - 回调不可用只丢观测
        log.warning("Langfuse callback 不可用：%s", exc)
        return None


def langchain_config() -> RunnableConfig:
    """LangChain 调用配置；未启用返回空字典，调用方不需要分支。"""
    handler = _handler()
    if handler is None:
        return {}
    return {"callbacks": [handler]}


@asynccontextmanager
async def trace(
    name: str,
    *,
    session_id: str = "",
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    trace_name: str = "",
) -> AsyncIterator[Any | None]:
    """整轮请求的根 span；未启用时 yield None，子 span 自动挂到当前上下文。"""
    span_cm = _span_cm(name, session_id, tags, metadata, trace_name=trace_name)
    if span_cm is None:
        yield None
        return
    with span_cm as span:
        yield span


class SpanHandle:
    """手动开关的 span；用于无法用 with 包裹的异步生成器。"""

    def __init__(self, cm: AbstractContextManager[Any] | None, span: Any | None) -> None:
        self._cm = cm
        self._span = span

    def update(self, **fields: Any) -> None:
        if self._span is None:
            return
        try:
            self._span.update(**fields)
        except Exception as exc:  # noqa: BLE001 - 观测字段写失败不影响主流程
            log.warning("Langfuse span 更新失败：%s", exc)

    def close(self) -> None:
        if self._cm is None:
            return
        active = sys.exc_info()
        try:
            self._cm.__exit__(active[0], active[1], active[2])
        except Exception as exc:  # noqa: BLE001 - 关闭失败不影响主流程
            log.warning("Langfuse span 关闭失败：%s", exc)


class _SpanScope:
    """把 ExitStack 包成只 yield 实际 span 的上下文管理器。"""

    def __init__(self, stack: ExitStack, span: Any) -> None:
        self._stack = stack
        self._span = span

    def __enter__(self) -> Any:
        return self._span

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            self._stack.__exit__(exc_type, exc, tb)
        except Exception as close_exc:  # noqa: BLE001 - 导出失败不能影响业务异常
            log.warning("Langfuse span 关闭失败：%s", close_exc)


def open_span(
    name: str,
    *,
    session_id: str = "",
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    input: Any | None = None,
    trace_name: str = "",
    as_type: Literal["span", "generation"] = "span",
) -> SpanHandle:
    """手动开一个根 span；调用方必须在 finally 里 close。"""
    span_cm = _span_cm(
        name, session_id, tags, metadata, input=input, trace_name=trace_name, as_type=as_type
    )
    if span_cm is None:
        return SpanHandle(None, None)
    try:
        return SpanHandle(span_cm, span_cm.__enter__())
    except Exception as exc:  # noqa: BLE001 - 进不去就退化成无观测
        log.warning("Langfuse span 打开失败：%s", exc)
        return SpanHandle(None, None)


def _span_cm(
    name: str,
    session_id: str,
    tags: list[str] | None,
    metadata: dict[str, Any] | None,
    *,
    input: Any | None = None,
    trace_name: str = "",
    as_type: Literal["span", "generation"] = "span",
) -> AbstractContextManager[Any] | None:
    current = client()
    if current is None:
        return None
    try:
        with ExitStack() as stack:
            stack.enter_context(_attributes(session_id, tags, trace_name))
            span = stack.enter_context(
                current.start_as_current_observation(
                    as_type=as_type, name=name, metadata=metadata, input=input
                )
            )
            # pop_all 把已进入的上下文交给 _SpanScope，异常时由 with 自己回收
            return _SpanScope(stack.pop_all(), span)
    except Exception as exc:  # noqa: BLE001 - span 建不起来就退化成无观测
        log.warning("Langfuse span 创建失败：%s", exc)
        return None


def _attributes(
    session_id: str, tags: list[str] | None, trace_name: str
) -> AbstractContextManager[Any]:
    """trace 级属性：会话、标签与可读名称。"""
    from langfuse import propagate_attributes

    return propagate_attributes(
        session_id=session_id or None,
        tags=tags or None,
        trace_name=trace_name or None,
    )


def observed(
    name: str,
    *,
    as_type: ObservedType = "span",
    capture_input: bool = True,
    capture_output: bool = True,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """给非 LangChain 的外部调用加 span；未启用时零成本直通。"""

    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        return _wrapped_call(func, name, as_type, capture_input, capture_output)

    return decorator


def _wrapped_call[**P, R](
    func: Callable[P, R],
    name: str,
    as_type: ObservedType,
    capture_input: bool,
    capture_output: bool,
) -> Callable[P, R]:
    """协程函数保持协程身份：arq / FastAPI 会按 iscoroutinefunction 决定是否 await。"""

    def target() -> Callable[P, R]:
        if client() is None:
            return func
        return _cached_wrapper(func, name, as_type, capture_input, capture_output)

    if inspect.iscoroutinefunction(func):

        @wraps(func)
        async def async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
            # 协程分支上 R 的实际形态是 Awaitable，mypy 推不出来；下面两处 cast 只为告诉它
            return await cast("Callable[..., Awaitable[Any]]", target())(*args, **kwargs)

        return cast("Callable[P, R]", async_wrapper)

    @wraps(func)
    def sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        return target()(*args, **kwargs)

    return sync_wrapper


def _langfuse_wrapper[**P, R](
    func: Callable[P, R],
    name: str,
    as_type: ObservedType,
    capture_input: bool,
    capture_output: bool,
) -> Callable[P, R]:
    """装饰失败就直通：观测不能把业务调用变成异常。"""
    try:
        from langfuse import observe

        return observe(
            name=name,
            as_type=as_type,
            capture_input=capture_input,
            capture_output=capture_output,
        )(func)
    except Exception as exc:  # noqa: BLE001 - 装饰失败就直通
        log.warning("Langfuse observe 不可用，已跳过该 span：%s", exc)
        return func


def _cached_wrapper[**P, R](
    func: Callable[P, R],
    name: str,
    as_type: ObservedType,
    capture_input: bool,
    capture_output: bool,
) -> Callable[P, R]:
    """同一函数 + 同一观测参数只包一次，重复使用同一个 wrapper。"""
    return _wrap_once((func, name, as_type, capture_input, capture_output))


@cache
def _wrap_once(
    key: tuple[Callable[..., Any], str, ObservedType, bool, bool],
) -> Callable[..., Any]:
    """按定长元组缓存装饰结果：函数对象本身可哈希，同一调用点复用同一个 wrapper。"""
    func, name, as_type, capture_input, capture_output = key
    return _langfuse_wrapper(func, name, as_type, capture_input, capture_output)


def mark_error(message: str) -> None:
    """把当前 span 标成错误；未启用时无操作。"""
    current = _client
    if current is None:
        return
    try:
        current.update_current_span(level="ERROR", status_message=message[:200])
    except Exception as exc:  # noqa: BLE001 - 标记失败不影响主流程
        log.warning("Langfuse 错误标记失败：%s", exc)


def set_input(value: Any) -> None:
    """给当前 span 补一个可读输入；用于避免把大对象（向量等）整体序列化。"""
    current = _client
    if current is None:
        return
    try:
        current.update_current_span(input=value)
    except Exception as exc:  # noqa: BLE001 - 观测字段写失败不影响主流程
        log.warning("Langfuse 输入写入失败：%s", exc)


async def shutdown() -> None:
    """进程退出时冲刷队列并关闭客户端；失败只记日志。"""
    global _client, _client_ready, _closed
    # 关掉之后不再重建：退出阶段后台任务仍可能调 client()
    _closed = True
    current = _client
    _client = None
    _client_ready = False
    _handler.cache_clear()
    if current is None:
        return
    try:
        await asyncio.to_thread(current.flush)
        await asyncio.to_thread(current.shutdown)
    except Exception as exc:  # noqa: BLE001 - 退出阶段不能因为观测失败中断
        log.warning("Langfuse 关闭失败：%s", exc)


def reset() -> None:
    """清掉客户端缓存；仅供测试切换配置使用。"""
    global _client, _client_ready, _closed
    _client = None
    _client_ready = False
    _closed = False
    _handler.cache_clear()
