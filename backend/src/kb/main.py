"""应用装配：生命周期、异常映射、路由注册。"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from kb import models, observability, providers
from kb.chat import conversation_index
from kb.chat.api import router as chat_router
from kb.common import api as common_api
from kb.common import es
from kb.common.capabilities import log_capabilities
from kb.common.db import close_engine, wait_for_db
from kb.common.errors import NotFound, Rejected
from kb.common.logs import setup_logging
from kb.common.redis import create_redis
from kb.documents.api import router as documents_router
from kb.memory.api import router as memory_router
from kb.retrieval import es_index
from kb.retrieval.api import router as search_router

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """启动时探测可选依赖、建表并连 Redis，退出时释放连接。"""
    setup_logging()
    log_capabilities()
    await wait_for_db()
    await es_index.ensure_index()
    await conversation_index.ensure_index()
    app.state.redis = await create_redis()
    try:
        yield
    finally:
        # 先放连接池：任一外部客户端关闭失败都不该漏掉引擎释放
        await close_engine()
        await app.state.redis.aclose()
        await es.close()
        await providers.close_client()
        await models.close_models()
        await observability.shutdown()


app = FastAPI(title="知识库问答", lifespan=lifespan)
# noinspection bad-argument-type
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(documents_router)
app.include_router(chat_router)
app.include_router(memory_router)
app.include_router(search_router)
app.include_router(common_api.router)


@app.exception_handler(Rejected)
async def rejected_handler(request: Request, exc: Rejected) -> JSONResponse:
    """领域拒绝 → 对应状态码，message 原样给用户。"""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.exception_handler(NotFound)
async def not_found_handler(request: Request, exc: NotFound) -> JSONResponse:
    """资源不存在 → 404。"""
    return JSONResponse(status_code=404, content={"detail": str(exc)})
