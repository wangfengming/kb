"""解析 worker：arq，并发 2（见文档 §10.2）。"""

from typing import cast

from arq import cron, func
from arq.typing import WorkerCoroutine

from kb.chat.db import conversation_index, message_index_admin
from kb.common import es, observability
from kb.common.capabilities import log_capabilities
from kb.common.config import settings
from kb.common.db import close_engine, wait_for_db
from kb.common.lifecycle import release_all
from kb.common.logs import setup_logging
from kb.common.redis import redis_settings as tuned_redis_settings
from kb.documents.worker.ingest import ingest_document, reap_stale_documents
from kb.retrieval import es_index


async def on_startup(ctx: dict) -> None:
    setup_logging()
    log_capabilities()
    await wait_for_db()
    await es_index.ensure_index()
    await conversation_index.ensure_index()
    await message_index_admin.ensure_index()


async def on_shutdown(ctx: dict) -> None:
    await release_all(
        [
            ("Langfuse 观测", observability.shutdown),
            ("ES 客户端", es.close),
            ("数据库连接池", close_engine),
        ]
    )


class WorkerSettings:
    # 函数级超时/重试次数：解析失败不重试，可重试的供应商错误最多跑 ingest_max_tries 次
    functions = [
        # arq 的 WorkerCoroutine 把额外参数写成 *args/**kwargs，比任务签名宽；
        # mypy/pyright 有特例放过，PyCharm 严格判「形参列表不兼容」，这里显式收窄。
        func(
            cast(WorkerCoroutine, ingest_document),
            timeout=settings.ingest_job_timeout_s,
            max_tries=settings.ingest_max_tries,
        )
    ]
    # 每 15 分钟对账一次：任务已被 arq 丢弃、状态还停在中间态的文档标 failed
    cron_jobs = [
        # 同上：协议允许任意额外参数，严格检查器判任务签名不兼容
        cron(
            cast(WorkerCoroutine, reap_stale_documents),
            minute={0, 15, 30, 45},
            run_at_startup=True,
            max_tries=1,
        )
    ]
    # worker 的池由 arq 自己建，与 API 共用同一份参数来源
    redis_settings = tuned_redis_settings()
    max_jobs = 2
    job_timeout = settings.ingest_job_timeout_s
    keep_result = 3600
    # SIGTERM 后等任务收尾；0 会立刻取消，热重载时白跑一次解析
    job_completion_wait = settings.worker_job_completion_wait_s
    on_startup = on_startup
    on_shutdown = on_shutdown
