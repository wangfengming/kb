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
    """外部服务不可用；message 直接给用户看。"""
