"""应用装配：生命周期、异常映射、路由注册。"""

import logging
from contextlib import asynccontextmanager

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from kb import providers
from kb.chat.api import router as chat_router
from kb.common import api as common_api
from kb.common.config import settings
from kb.common.db import close_engine, wait_for_db
from kb.common.errors import NotFound, Rejected
from kb.documents.api import router as documents_router
from kb.memory.api import router as memory_router
from kb.retrieval import es_index

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """启动时建表并连 Redis，退出时释放连接。"""
    await wait_for_db()
    await es_index.ensure_index()
    app.state.redis = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    try:
        yield
    finally:
        # 先放连接池：任一外部客户端关闭失败都不该漏掉引擎释放
        await close_engine()
        await app.state.redis.close()
        await es_index.close()
        await providers.close_client()


app = FastAPI(title="知识库问答", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(documents_router)
app.include_router(chat_router)
app.include_router(memory_router)
app.include_router(common_api.router)


@app.exception_handler(Rejected)
async def rejected_handler(request: Request, exc: Rejected) -> JSONResponse:
    """领域拒绝 → 对应状态码，message 原样给用户。"""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.exception_handler(NotFound)
async def not_found_handler(request: Request, exc: NotFound) -> JSONResponse:
    """资源不存在 → 404。"""
    return JSONResponse(status_code=404, content={"detail": str(exc)})
