"""pgvector 入参格式。

halfvec 是扩展类型，asyncpg 不认识；统一转成文本字面量再用 ::halfvec 显式转换。
"""


def vector_literal(vector: list[float]) -> str:
    """把浮点向量转成 pgvector 接受的文本字面量。"""
    return "[" + ",".join(f"{value:.6f}" for value in vector) + "]"
