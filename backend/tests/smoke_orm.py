"""ORM 迁移 smoke 验证：连真实 PG 验证关键行为，不属于 pytest 套件。"""

import asyncio
import uuid

from sqlalchemy import insert, select, text

from kb.chat.models import Conversation, ConversationUsage, Message
from kb.common.db import get_conn, get_engine, init_schema


async def main() -> None:
    await init_schema()
    conv_id = str(uuid.uuid4())

    engine = await get_engine()

    async with get_conn() as conn:
        # 1. text() 命名参数 + jsonb 读回类型
        row = (
            await conn.execute(
                # text() 的 :name 参数与 PG 的 ::cast 语法冲突，cast 统一写 CAST 形式
                text("SELECT CAST('[1, 2]' AS jsonb) AS v, CAST(:a AS int) AS a"),
                {"a": 42},
            )
        ).one()
        assert row.v == [1, 2] and isinstance(row.v, list), f"jsonb 读回 {type(row.v)}"

        # 2. ORM 写 jsonb + 读回（写事务用 engine.begin，autobegin 后不能显式 begin）
        async with engine.begin() as wconn:
            await wconn.execute(insert(Conversation).values(id=conv_id, title="smoke"))
            await wconn.execute(
                insert(Message).values(
                    conversation_id=conv_id,
                    role="assistant",
                    content="hi",
                    sources=[{"a": 1}],
                    trace=[{"step": "x"}],
                    latency_ms={"total": 1},
                    usage={"prompt_tokens": 3},
                )
            )
        row = (
            await conn.execute(
                select(Message.sources, Message.trace, Message.usage).where(
                    Message.conversation_id == conv_id
                )
            )
        ).one()
        assert row.sources == [{"a": 1}], f"sources={row.sources!r}"
        assert row.usage == {"prompt_tokens": 3}

        # 3. text() 读 jsonb（无类型信息的结果）
        row2 = (
            await conn.execute(
                text("SELECT sources, trace, usage FROM messages WHERE conversation_id = :c"),
                {"c": conv_id},
            )
        ).one()
        print("text() jsonb types:", type(row2.sources), type(row2.trace), type(row2.usage))

        # 4. upsert on_conflict_do_update
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        async with engine.begin() as wconn:
            stmt = pg_insert(ConversationUsage).values(
                conversation_id=conv_id,
                input_tokens=10,
                output_tokens=5,
                cache_hit_tokens=1,
                cache_miss_tokens=9,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=[ConversationUsage.conversation_id],
                set_={
                    "input_tokens": ConversationUsage.input_tokens + 10,
                    "output_tokens": ConversationUsage.output_tokens + 5,
                },
            )
            await wconn.execute(stmt)
        val = (
            await conn.execute(
                select(ConversationUsage.input_tokens).where(
                    ConversationUsage.conversation_id == conv_id
                )
            )
        ).scalar_one()
        assert val == 10, val

        # 5. ILIKE autoescape
        kw = "100%_"
        row = (
            await conn.execute(
                select(Conversation.id).where(Conversation.title.contains(kw, autoescape=True))
            )
        ).all()
        assert row == [], row
        row = (
            await conn.execute(select(Conversation.id).where(Conversation.title.contains("smoke")))
        ).first()
        assert row is not None

    # 6. 事务 + SET LOCAL（vector_search 形状：engine.begin 拿连接即开事务）
    async with engine.begin() as tconn:
        await tconn.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        await tconn.execute(text("SELECT 1"))

    # 7. 单连接两段式（模拟 _recall 形状：向量召回、回表各短取一次连接）
    async with engine.connect() as c1:
        assert (await c1.execute(text("SELECT 1"))).scalar_one() == 1
    async with engine.connect() as c2:
        assert (await c2.execute(text("SELECT 2"))).scalar_one() == 2

    # 8. 池容量：并发 4 条归还后都留在池里，不再反复建连
    async def hold(_: int) -> None:
        async with engine.connect():
            await asyncio.sleep(0.05)

    await asyncio.gather(*(hold(i) for i in range(4)))
    assert engine.pool.checkedin() == 4, engine.pool.status()

    # 9. halfvec 参数 cast（text 形状）+ 清理
    async with get_conn() as conn:
        async with conn.begin():
            await conn.execute(
                text("DELETE FROM messages WHERE conversation_id = :c"), {"c": conv_id}
            )
            await conn.execute(
                text("DELETE FROM conversation_usage WHERE conversation_id = :c"),
                {"c": conv_id},
            )
            await conn.execute(text("DELETE FROM conversations WHERE id = :c"), {"c": conv_id})
    await (await get_engine()).dispose()
    print("SMOKE OK")


if __name__ == "__main__":
    asyncio.run(main())
