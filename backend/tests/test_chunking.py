from kb.common.utils.chunking import build_chunks
from kb.common.utils.parsing import Block


def test_heading_path_goes_into_chunk_text():
    chunks = build_chunks(
        [Block("heading", "经营分析", level=2), Block("text", "华北区增长明显。")], "Q3财报"
    )
    assert len(chunks) == 1
    assert chunks[0].text.startswith("《Q3财报》 > 经营分析")
    assert chunks[0].heading_path == "经营分析"
    assert chunks[0].parent_text is not None


def test_long_section_splits_with_overlap():
    text = "这是一句用于测试分块的中文句子。" * 80
    chunks = build_chunks([Block("text", text)], "手册")
    assert len(chunks) > 1
    assert all(len(c.text) < 600 for c in chunks)
    # 后一块开头应落在前一块的尾部重叠区
    tail = chunks[0].text[-60:]
    assert any(chunks[1].text.split("\n", 1)[1].startswith(tail[i : i + 20]) for i in range(0, 40))


def test_table_chunks_repeat_header():
    rows = ["| 区域 | 销售额 |", "|---|---|"] + [f"| 华北{i} | {100 + i} |" for i in range(120)]
    chunks = build_chunks([Block("table", "\n".join(rows))], "报表")
    assert len(chunks) > 1
    for chunk in chunks:
        assert "| 区域 | 销售额 |" in chunk.text


def test_nested_headings_build_path():
    blocks = [
        Block("heading", "一、总览", level=1),
        Block("text", "总览正文。"),
        Block("heading", "1.1 区域", level=2),
        Block("text", "区域正文。"),
    ]
    chunks = build_chunks(blocks, "年报")
    assert "一、总览 > 1.1 区域" in chunks[-1].text
