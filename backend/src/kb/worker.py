"""解析 worker：arq，并发 2（见文档 §10.2）。"""

from kb import observability
from kb.chat import conversation_index
from kb.common import es
from kb.common.capabilities import log_capabilities
from kb.common.db import close_engine, wait_for_db
from kb.common.logs import setup_logging
from kb.common.redis import redis_settings as tuned_redis_settings
from kb.documents.service import ingest_document
from kb.retrieval import es_index


async def on_startup(ctx: dict) -> None:
    setup_logging()
    log_capabilities()
    await wait_for_db()
    await es_index.ensure_index()
    await conversation_index.ensure_index()


async def on_shutdown(ctx: dict) -> None:
    await observability.shutdown()
    await es.close()
    await close_engine()


class WorkerSettings:
    functions = [ingest_document]
    # worker 的池由 arq 自己建，与 API 共用同一份参数来源
    redis_settings = tuned_redis_settings()
    max_jobs = 2
    job_timeout = 3600
    keep_result = 3600
    on_startup = on_startup
    on_shutdown = on_shutdown
