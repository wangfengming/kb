"""文档相关测试的公共替身：行对象与常用异步桩。"""

from datetime import UTC, datetime


class DocRow:
    """文档行：to_view 与任务去重读的就是这些字段。"""

    def __init__(
        self,
        *,
        doc_id: str = "11111111-1111-1111-1111-111111111111",
        name: str = "制度.pdf",
        status: str = "pending",
        version: int = 1,
        storage_key: str = "abc.pdf",
    ) -> None:
        self.id = doc_id
        self.name = name
        self.mime = "application/pdf"
        self.size_bytes = 1
        self.storage_key = storage_key
        self.status = status
        self.progress = 0
        self.error = None
        self.page_count = None
        self.ocr_pages = 0
        self.embedding_model = "stub"
        self.embedding_dim = 8
        self.version = version
        now = datetime.now(UTC)
        self.created_at = now
        self.updated_at = now


def returns(value):
    """返回固定值的异步桩。"""

    async def call(*args, **kwargs):
        return value

    return call


def boom(*args, **kwargs):
    raise AssertionError("不该被调用")


def status_recorder():
    """记录 set_status 调用；返回 (记录列表, 异步桩)。"""
    seen: list[tuple[int, str, str | None]] = []

    async def record(doc_id, version, status, progress, error=None):
        seen.append((version, status, error))

    return seen, record
