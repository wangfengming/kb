"""pgvector 入参格式。

halfvec 是扩展类型；ORM 列直接传 list[float]，text() 场景统一转文本字面量
再显式 CAST 成 halfvec。
"""


def vector_literal(vector: list[float]) -> str:
    """把浮点向量转成 pgvector 接受的文本字面量。"""
    return "[" + ",".join(f"{value:.6f}" for value in vector) + "]"
