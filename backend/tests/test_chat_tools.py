import asyncio
from types import SimpleNamespace

from langchain_core.tools import StructuredTool

from kb.chat.generation import tools
from kb.chat.generation.evidence import Citations
from kb.chat.utils import tool_names
from kb.common.config import settings
from kb.common.errors import ProviderError
from kb.retrieval.types import Hit, SearchOutcome


async def _echo(query: str, top_k: int = 6) -> tuple[str, str]:
    return f"[1] {query}/{top_k}", "命中 1 段"


def _search_tool() -> StructuredTool:
    return StructuredTool.from_function(
        coroutine=_echo,
        name="search_knowledge",
        description="检索知识库",
        args_schema=tools.SearchKnowledgeArgs,
        response_format="content_and_artifact",
    )


def test_specs_use_pydantic_schema_and_skip_unknown_names():
    specs = tools.specs({"search_knowledge": _search_tool()}, ["search_knowledge", "missing"])

    assert len(specs) == 1
    function = specs[0]["function"]
    assert function["name"] == "search_knowledge"
    assert function["parameters"]["required"] == ["query"]
    assert function["parameters"]["properties"]["top_k"]["maximum"] == 12


def test_run_returns_text_and_artifact_summary():
    outcome = asyncio.run(tools.run(_search_tool(), '{"query": "制度", "top_k": 3}', "call_1"))

    assert outcome.text == "[1] 制度/3"
    assert outcome.summary == "命中 1 段"


def test_run_turns_bad_arguments_into_model_readable_text():
    assert "JSON" in asyncio.run(tools.run(_search_tool(), "not json")).text
    assert asyncio.run(tools.run(_search_tool(), "[1, 2]")).text == "参数必须是 JSON 对象"

    invalid = asyncio.run(tools.run(_search_tool(), '{"query": "x", "top_k": 99}')).text
    assert invalid.startswith("参数不合法：top_k")


def test_run_reports_unknown_tool():
    outcome = asyncio.run(tools.run(None, "{}"))

    assert outcome.summary == "未知工具"


def test_run_reports_provider_error_as_tool_text():
    async def boom(query: str, count: int = 5) -> tuple[str, str]:
        raise ProviderError("未配置 DASHSCOPE_API_KEY")

    tool = StructuredTool.from_function(
        coroutine=boom,
        name="web_search",
        description="联网搜索",
        args_schema=tools.WebSearchArgs,
        response_format="content_and_artifact",
    )

    outcome = asyncio.run(tools.run(tool, '{"query": "x"}'))

    assert outcome.text == "工具执行失败：未配置 DASHSCOPE_API_KEY"
    assert outcome.summary.startswith("失败：")


def test_run_turns_unexpected_exception_into_text():
    async def boom(query: str, top_k: int = 6) -> tuple[str, str]:
        raise KeyError("rows")

    tool = StructuredTool.from_function(
        coroutine=boom,
        name="search_knowledge",
        description="检索知识库",
        args_schema=tools.SearchKnowledgeArgs,
        response_format="content_and_artifact",
    )

    outcome = asyncio.run(tools.run(tool, '{"query": "x"}'))

    assert outcome.text.startswith("工具执行失败")
    assert outcome.summary == "工具异常"


def _hit(text: str) -> Hit:
    return Hit(
        id=1,
        doc_id="doc-1",
        doc_name="西游记.txt",
        page=None,
        heading_path=None,
        text=text,
        parent_text=None,
        score=0.5,
    )


def test_read_document_query_returns_matching_sections(monkeypatch):
    """长篇文档带 query 时，在单篇内检索相关段落，而不是只返回开头。"""
    row = SimpleNamespace(id="doc-1", name="西游记.txt", markdown="开头" * 1000)

    async def fake_find(name: str, doc_ids=None):
        return row

    async def fake_search(query: str, doc_ids=None, *, limit=None, follow_up=False):
        assert doc_ids == ["doc-1"]
        return SearchOutcome([_hit("老君倒出两股仙气，仍化为金、银二童子。")], "命中 1 段")

    monkeypatch.setattr(tools.documents_db, "find_markdown_by_name", fake_find)
    monkeypatch.setattr(tools, "search_documents", fake_search)
    tool = tools.build(Citations(), None)["read_document"]

    text, summary = asyncio.run(tool.coroutine("西游记.txt", "老君 收回 童子"))

    assert "两股仙气" in text
    assert summary == "命中 1 段"


def test_read_document_long_without_query_suggests_query(monkeypatch):
    row = SimpleNamespace(id="doc-1", name="西游记.txt", markdown="x" * 10000)

    async def fake_find(name: str, doc_ids=None):
        return row

    monkeypatch.setattr(tools.documents_db, "find_markdown_by_name", fake_find)
    tool = tools.build(Citations(), None)["read_document"]

    text, _ = asyncio.run(tool.coroutine("西游记.txt"))

    assert "建议带 query" in text


def _enable_web(monkeypatch, *, kb: bool) -> None:
    monkeypatch.setattr(settings, "web_search_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "test")
    monkeypatch.setattr(settings, "kb_web_search_enabled", kb)


def test_kb_tools_can_disable_web(monkeypatch):
    """需要完全切断 kb 出网时，web_search 不暴露给模型。"""
    _enable_web(monkeypatch, kb=False)

    names = tool_names("kb", "auto")
    assert "search_knowledge" in names
    assert "web_search" not in names


def test_kb_tools_include_web_when_kb_first_enabled(monkeypatch):
    _enable_web(monkeypatch, kb=True)

    assert "web_search" in tool_names("kb", "auto")
    assert "web_search" not in tool_names("kb", "off")


def test_web_intent_tools_are_unchanged(monkeypatch):
    _enable_web(monkeypatch, kb=False)

    assert tool_names("web", "auto") == ["web_search", "read_url"]
