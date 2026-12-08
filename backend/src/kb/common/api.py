"""通用接口：健康检查。"""

from fastapi import APIRouter, Request

from kb.common.config import settings
from kb.common.db import get_pool

router = APIRouter(prefix="/api", tags=["health"])


@router.get("/health")
async def health(request: Request) -> dict:
    """检查数据库与 Redis，并暴露当前 provider 模式。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    is_redis_up = bool(await request.app.state.redis.ping())
    return {
        "ok": is_redis_up,
        "embedding_provider": settings.embedding_provider,
        "rerank_provider": settings.rerank_provider,
        "llm_provider": settings.llm_provider,
        "web_search_enabled": settings.web_search_enabled,
    }

