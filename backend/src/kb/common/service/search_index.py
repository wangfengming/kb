"""BM25 倒排索引：词项表、文档频率统计与增量维护。"""

from __future__ import annotations

import logging
from collections import Counter

from kb.common.db import Conn, get_pool
from kb.common.utils.text import token_counts

log = logging.getLogger(__name__)

# 一个切片平均几百个词项；批量写避免一次性把整篇文档的词项堆在内存里
TERM_BATCH = 5000
# 启动补齐可能被 API 与 worker 同时触发，用会话级 advisory lock 串行化
INDEX_LOCK_KEY = 27490
# 统计写入用事务级锁：增量更新与全量重建必须串行，否则 df 会漂
STATS_LOCK_KEY = 27491


async def index_chunks(
    conn: Conn, rows: list[tuple[int, str]], *, update_stats: bool = True
) -> None:
    """写入切片词项与长度；update_stats=False 用于重建前的批量回填。

    调用方负责事务边界；update_stats=True 只适用于新写入的切片（不会重复计 df）。
    """
    term_rows: list[tuple[int, str, int]] = []
    term_df: Counter[str] = Counter()
    lengths: list[tuple[int, int]] = []
    for chunk_id, text in rows:
        tokens = token_counts(text)
        lengths.append((chunk_id, sum(tokens.values())))
        term_rows.extend((chunk_id, term, tf) for term, tf in tokens.items())
        # df 是“包含该词项的切片数”，每个切片只计一次，不能用 tf
        term_df.update(tokens.keys())
    for start in range(0, len(term_rows), TERM_BATCH):
        await conn.executemany(
            """INSERT INTO chunk_terms (chunk_id, term, tf) VALUES ($1,$2,$3)
               ON CONFLICT (chunk_id, term) DO UPDATE SET tf = excluded.tf""",
            term_rows[start : start + TERM_BATCH],
        )
    await conn.executemany("UPDATE chunks SET term_count=$2 WHERE id=$1", lengths)
    if update_stats and term_df:
        await _lock_stats(conn)
        await _bump_terms(conn, term_df)
        await _bump_chunks(conn, len(rows), sum(length for _, length in lengths))


async def remove_doc_terms(conn: Conn, doc_id: str) -> None:
    """删除文档前调用：撤销该文档对 df 与平均长度的贡献。"""
    await _lock_stats(conn)
    rows = await conn.fetch(
        """SELECT ct.term, count(*) AS df
           FROM chunk_terms ct JOIN chunks c ON c.id = ct.chunk_id
           WHERE c.doc_id = $1
           GROUP BY ct.term""",
        doc_id,
    )
    totals = await conn.fetchrow(
        """SELECT count(*) AS chunks, COALESCE(sum(term_count), 0) AS terms
           FROM chunks WHERE doc_id = $1""",
        doc_id,
    )
    if rows:
        terms = [row["term"] for row in rows]
        await _bump_terms(conn, Counter({row["term"]: -row["df"] for row in rows}))
        # 只清理本次涉及的词项，避免每次删除都全表扫 term_stats
        await conn.execute(
            "DELETE FROM term_stats WHERE df <= 0 AND term = ANY($1::text[])", terms
        )
    if totals["chunks"]:
        await _bump_chunks(conn, -totals["chunks"], -int(totals["terms"]))


async def _bump_terms(conn: Conn, deltas: Counter[str]) -> None:
    """按词项增减 df；负数用于删除，df 归零的条目由调用方清理。"""
    rows = [(term, int(delta)) for term, delta in deltas.items() if delta]
    for start in range(0, len(rows), TERM_BATCH):
        await conn.executemany(
            """INSERT INTO term_stats (term, df) VALUES ($1,$2)
               ON CONFLICT (term) DO UPDATE SET df = term_stats.df + excluded.df""",
            rows[start : start + TERM_BATCH],
        )


async def _bump_chunks(conn: Conn, chunk_delta: int, term_delta: int) -> None:
    await conn.execute(
        """UPDATE search_stats SET
             chunk_count = chunk_count + $1,
             sum_terms = sum_terms + $2,
             avg_terms = CASE WHEN chunk_count + $1 > 0
                              THEN (sum_terms + $2)::real / (chunk_count + $1)
                              ELSE 0 END,
             updated_at = now()
           WHERE id = 1""",
        chunk_delta,
        term_delta,
    )


async def _lock_stats(conn: Conn) -> None:
    """事务级锁，提交/回滚自动释放；同一事务内重复获取没有问题。"""
    await conn.execute("SELECT pg_advisory_xact_lock($1)", STATS_LOCK_KEY)


async def rebuild_stats(conn: Conn) -> None:
    """全量重建 df 与平均长度；只用于启动补齐/修复，正常增删走增量。"""
    await _lock_stats(conn)
    await conn.execute("DELETE FROM term_stats")
    await conn.execute(
        "INSERT INTO term_stats (term, df) SELECT term, count(*) FROM chunk_terms GROUP BY term"
    )
    await conn.execute(
        """INSERT INTO search_stats (id, chunk_count, sum_terms, avg_terms, updated_at)
           SELECT 1, count(*), COALESCE(sum(term_count), 0), COALESCE(avg(term_count), 0), now()
           FROM chunks
           ON CONFLICT (id) DO UPDATE
           SET chunk_count=excluded.chunk_count, sum_terms=excluded.sum_terms,
               avg_terms=excluded.avg_terms, updated_at=now()"""
    )


async def ensure_index() -> None:
    """启动时补齐旧库的词项与统计；索引完整时只做一次计数。"""
    pool = await get_pool()
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", INDEX_LOCK_KEY):
            log.info("另一个进程正在补齐 BM25 索引，跳过")
            return
        try:
            rows = await conn.fetch(
                """SELECT c.id, c.text FROM chunks c
                   WHERE c.term_count = 0 AND c.text <> ''
                   ORDER BY c.id"""
            )
            if rows:
                log.info("补齐 %s 个切片的 BM25 词项", len(rows))
                async with conn.transaction():
                    await index_chunks(
                        conn, [(row["id"], row["text"]) for row in rows], update_stats=False
                    )
                    await rebuild_stats(conn)
                return

            totals = await conn.fetchrow(
                """SELECT count(*) AS chunks, COALESCE(sum(term_count), 0) AS terms
                   FROM chunks"""
            )
            stats = await conn.fetchrow(
                "SELECT chunk_count, sum_terms FROM search_stats WHERE id=1"
            )
            indexed = await conn.fetchval("SELECT EXISTS (SELECT 1 FROM term_stats)")
            # 统计缺失、切片数/词项总数不一致、或词项表为空时重算
            if (
                stats is None
                or stats["chunk_count"] != totals["chunks"]
                or stats["sum_terms"] != totals["terms"]
                or not indexed
            ):
                async with conn.transaction():
                    await rebuild_stats(conn)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", INDEX_LOCK_KEY)
