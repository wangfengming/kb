"""把工具调用转换为问答轨迹的标题和展示键。"""

from __future__ import annotations

import json

TOOL_LABELS = {
    "search_knowledge": "检索知识库",
    "read_document": "读取文档",
    "web_search": "联网搜索",
    "read_url": "读取链接",
}

# 同一个工具按范围分开展示：界面上要能分清「翻本会话」和「搜别的会话」
HISTORY_STEP_LABELS = {
    "session": ("回顾本会话历史", "search_history_session"),
    "all": ("回顾其他会话", "search_history_all"),
}


def step_label(name: str, raw_args: str) -> tuple[str, str]:
    """轨迹标题与展示键；同一工具可按参数细分，返回 (标题, 展示键)。"""
    if name == "search_history":
        return HISTORY_STEP_LABELS["all" if _scope_of(raw_args) == "all" else "session"]
    return TOOL_LABELS.get(name, name), name


def args_label(raw_args: str) -> str:
    """坏参数也显示在轨迹中，是否执行由工具层判定。"""
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return raw_args[:200]
    if not isinstance(args, dict):
        return raw_args[:200]
    return "，".join(f"{key}={value}" for key, value in args.items())[:200]


def _scope_of(raw_args: str) -> str | None:
    """从工具参数里取 scope；解析不出来时按工具默认值（session）处理。"""
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return None
    return args.get("scope") if isinstance(args, dict) else None
