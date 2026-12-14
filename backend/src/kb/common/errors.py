"""领域异常：service 抛出，api 统一映射成 HTTP 响应。"""


class NotFound(Exception):
    """资源不存在。"""


class Rejected(Exception):
    """请求不合法或超出限制；message 直接给用户看。"""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class ProviderError(Exception):
    """外部服务不可用；message 直接给用户看。

    retryable 区分「换个时间再来会好」与「配置/入参有问题」：
    入队的任务只在 retryable 时重试，避免把没配 KEY 这类永久错误重跑三遍。
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        # 供应商 429 带 Retry-After 时按它退避；None 表示用默认退避
        self.retry_after = retry_after
