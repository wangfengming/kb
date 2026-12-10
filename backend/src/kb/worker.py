"""解析 worker：arq，并发 2（见文档 §10.2）。"""

from arq.connections import RedisSettings

from kb.common.config import settings
from kb.common.db import close_pool, wait_for_db
from kb.common.service import es_index
from kb.documents.service import ingest_document


async def on_startup(ctx) -> None:
    await wait_for_db()
    await es_index.ensure_index()


async def on_shutdown(ctx) -> None:
    await es_index.close()
    await close_pool()


class WorkerSettings:
    functions = [ingest_document]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 2
    job_timeout = 3600
    keep_result = 3600
    on_startup = on_startup
    on_shutdown = on_shutdown
