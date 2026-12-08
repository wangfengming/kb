"""长期记忆的提示词与纯函数。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

KIND_LABELS = {"profile": "画像", "preference": "偏好", "context": "背景"}

MIN_CONTENT_CHARS = 4
MAX_CONTENT_CHARS = 120
MAX_EXTRACT_ITEMS = 3

# 用户主动谈自己时才值得多花一次模型调用；命中了再让模型判断要不要记
SELF_DISCLOSURE = re.compile(
    r"(记住|以后|今后|每次|我是|我在|我负责|我习惯|我偏好|我喜欢|我希望|"
    r"不要|别用|统一用|请你用|请你按)"
)

EXTRACT_PROMPT = """从用户这句话里挑出值得长期记住的信息，只输出 JSON。

值得记：
- profile：稳定的身份、角色、职责、所在团队
- preference：对回答方式的偏好与要求（结论先行、表格、语言、长度、不要做什么）
- context：会持续一段时间的项目、目标、关注点

不要记：
- 一次性的问题本身、临时情绪
- 文档里的知识或事实（它们在知识库里，不在记忆里）
- 无法脱离本轮对话理解的片段

没有值得记的就输出 {{"memories": []}}。
content 用第三人称陈述用户，能独立理解，不超过 80 字。
已有记忆里若已有同一条，不要重复输出；措辞变化或前后冲突时，用 replace_id 指向它来更新。
replace_id 只能取下面列出的 id，不能编造。

输出格式：
{{"memories": [
  {{"kind": "preference", "content": "用户希望先看结论", "replace_id": null}}
]}}

已有记忆：
{existing}

对话上下文（只用于理解最新一句，不要从这里提取）：
{context}

最新一句（用户）：
{question}
"""


@dataclass
class MemoryDraft:
    """一条待入库的记忆。"""

    kind: str
    content: str
    replace_id: str | None = None


def should_extract(message: str) -> bool:
    """消息里出现自我披露信号时才值得抽取。"""
    return bool(SELF_DISCLOSURE.search(message))


def parse_drafts(raw: str, known_ids: set[str] | None = None) -> list[MemoryDraft]:
    """解析抽取结果；模型多说了话或格式不对时返回空列表，不抛异常。"""
    payload = _load_json(raw)
    items = payload.get("memories") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []

    drafts: list[MemoryDraft] = []
    seen: set[str] = set()
    known = known_ids or set()
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        content = normalize_content(str(item.get("content") or ""))
        if kind not in KIND_LABELS or not content or content in seen:
            continue
        replace_id = str(item.get("replace_id") or "").strip()
        if replace_id not in known:
            replace_id = ""
        drafts.append(MemoryDraft(kind, content, replace_id or None))
        seen.add(content)
        if len(drafts) >= MAX_EXTRACT_ITEMS:
            break
    return drafts


def normalize_content(raw: str) -> str | None:
    """统一空白与引号；过短、过长或明显是问句的内容丢弃。"""
    text = re.sub(r"\s+", " ", raw).strip().strip("\"'“”「」")
    if not MIN_CONTENT_CHARS <= len(text) <= MAX_CONTENT_CHARS:
        return None
    if text.endswith(("？", "?")):
        return None
    return text


IDENTITY_NOTE = (
    "以下信息由用户本人在此前的对话中确认，可作为当前提问者的身份；"
    "资料中与该身份对应的记录，就是提问者本人的记录。"
)


def render_for_prompt(items: list) -> str:
    """把记忆拼成 system prompt：画像=提问者身份，其余=偏好与背景。"""
    if not items:
        return ""
    profiles = [item for item in items if item.kind == "profile"]
    others = [item for item in items if item.kind != "profile"]
    blocks: list[str] = []
    if profiles:
        lines = "\n".join(f"- {item.content}" for item in profiles)
        blocks.append(
            f"## 当前用户身份\n{IDENTITY_NOTE}\n{lines}"
            "\n身份里包含姓名或工号时，用户用「我」询问个人记录就直接用它检索，不要反问用户是谁。"
            '\n不要把"记忆"这个词说出来，直接当作已知身份使用。'
        )
    if others:
        lines = "\n".join(
            f"- [{KIND_LABELS.get(item.kind, item.kind)}] {item.content}" for item in others
        )
        blocks.append(
            "## 关于用户的其他长期记忆\n"
            + lines
            + "\n这些只用来调整表达方式和默认假设，不是文档事实依据；与当前问题无关就忽略，"
            '不要声称自己"记得"，也不要提及记忆本身。'
        )
    return "\n\n".join(blocks)


def render_identity(items: list) -> str:
    """改写追问时用的身份摘要：只列画像，不混杂偏好。"""
    lines = [f"- {item.content}" for item in items if item.kind == "profile"]
    return "\n".join(lines) if lines else "（暂无）"


def render_existing(items: list) -> str:
    """抽取时把相近的已有记忆一并给模型，用于判断重复与冲突。"""
    if not items:
        return "（暂无）"
    return "\n".join(
        f"- id={item.id} [{KIND_LABELS.get(item.kind, item.kind)}] {item.content}" for item in items
    )


def summary(items: list) -> str:
    """给轨迹用的一句话：命中多少条、各是什么类型。"""
    if not items:
        return "没有可用的记忆"
    counts: dict[str, int] = {}
    for item in items:
        label = KIND_LABELS.get(item.kind, item.kind)
        counts[label] = counts.get(label, 0) + 1
    detail = "、".join(f"{label} {count} 条" for label, count in counts.items())
    return f"命中 {len(items)} 条：{detail}"


def _load_json(raw: str) -> dict:
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        value = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}
