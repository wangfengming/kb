import asyncio

from langchain_core.tools import StructuredTool

from kb.chat import tools
from kb.chat.utils import tool_names
from kb.common.config import settings
from kb.common.errors import ProviderError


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


def _enable_web(monkeypatch, *, kb: bool) -> None:
    monkeypatch.setattr(settings, "web_search_enabled", True)
    monkeypatch.setattr(settings, "deepseek_api_key", "test")
    monkeypatch.setattr(settings, "kb_web_search_enabled", kb)


def test_kb_tools_hide_web_by_default(monkeypatch):
    """内部资料模式默认不联网，避免检索结果经搜索词外泄。"""
    _enable_web(monkeypatch, kb=False)

    names = tool_names("kb", "auto")
    assert "search_knowledge" in names
    assert "web_search" not in names


def test_kb_tools_include_web_only_when_explicitly_enabled(monkeypatch):
    _enable_web(monkeypatch, kb=True)

    assert "web_search" in tool_names("kb", "auto")
    assert "web_search" not in tool_names("kb", "off")


def test_web_intent_tools_are_unchanged(monkeypatch):
    _enable_web(monkeypatch, kb=False)

    assert tool_names("web", "auto") == ["web_search", "read_url"]
