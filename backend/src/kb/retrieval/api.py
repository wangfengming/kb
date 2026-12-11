"""检索页接口：直接跑召回链路，不经过对话编排。"""

from fastapi import APIRouter, Query
from pydantic import BaseModel

from kb.common.errors import Rejected
from kb.retrieval import retrieval

router = APIRouter(prefix="/api/search", tags=["search"])


class SearchHitOut(BaseModel):
    """一条召回切片。"""

    chunk_id: int
    doc_id: str
    doc_name: str
    page: int | None
    heading_path: str | None
    text: str
    score: float
    similarity: float

    @classmethod
    def from_hit(cls, hit: retrieval.Hit) -> "SearchHitOut":
        return cls(
            chunk_id=hit.id,
            doc_id=hit.doc_id,
            doc_name=hit.doc_name,
            page=hit.page,
            heading_path=hit.heading_path,
            text=hit.text,
            score=hit.score,
            similarity=hit.similarity,
        )


class SearchOut(BaseModel):
    """检索页响应：命中、降级说明、是否 rerank 与高亮词。"""

    query: str
    terms: list[str]
    summary: str
    reranked: bool
    hits: list[SearchHitOut]


@router.get("", response_model=SearchOut)
async def search_documents(
    q: str = Query(min_length=1, max_length=200),
    limit: int = Query(10, ge=1, le=20),
) -> SearchOut:
    """关键词与向量召回、RRF 融合与 rerank 后直接返回切片。"""
    query = q.strip()
    if not query:
        raise Rejected("检索词不能为空")
    outcome = await retrieval.search_for_display(query, limit)
    return SearchOut(
        query=query,
        terms=outcome.terms,
        summary=outcome.summary,
        reranked=outcome.reranked,
        hits=[SearchHitOut.from_hit(hit) for hit in outcome.hits],
    )
