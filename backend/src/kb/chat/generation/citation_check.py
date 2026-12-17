"""回答引用校验：编号必须来自本轮工具结果，有证据就应当标注。

流式输出已经发给用户，事后无法撤回，所以这里只做确定性检查并写进轨迹与评测，
不触发重新生成；claim 级核验需要额外一次模型调用，只在评测里按需跑。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from kb.chat.utils import Trace

log = logging.getLogger(__name__)

# 只认整段小方括号里的数字；[文档](url) 这类链接不会被当成引用
CITATION = re.compile(r"\[([0-9]+)\]")


@dataclass(frozen=True)
class CitationReport:
    """一次回答的引用校验结果。"""

    used: tuple[int, ...]
    unknown: tuple[int | str, ...]
    # 有证据却一个合法引用都没有
    is_missing: bool


def check_answer(answer: str, total: int) -> CitationReport:
    """校验回答里的 [n]：越界编号与「有证据却零引用」都算不合规。

    允许重复标注同一编号；total 是本轮引用条数，为 0 时无从判断是否该标注。
    """
    labels = {item.lstrip("0") or "0" for item in CITATION.findall(answer)}
    found = {int(item) for item in labels if len(item) <= 18}
    used = tuple(sorted(number for number in found if 1 <= number <= total))
    unknown = tuple(sorted(number for number in found if number < 1 or number > total))
    oversized = sorted({f"{item[:18]}…" for item in labels if len(item) > 18})
    return CitationReport(used, (*unknown, *oversized), bool(total) and not used)


def note(trace: Trace, answer: str, total: int) -> None:
    """把校验结果写进轨迹；正文已经发出，这里不改回答。

    本轮没有任何引用编号时（闲聊、只说明来源）不判断，避免把列表编号当成引用。
    """
    if not total:
        return
    report = check_answer(answer, total)
    if report.unknown:
        detail = "回答引用了不存在的编号：" + "、".join(f"[{item}]" for item in report.unknown)
        trace.add("thinking", "引用校验", detail)
        log.warning("回答引用越界（本轮引用 %s 条）：%s", total, detail)
    elif report.is_missing:
        # 明确说「资料里没有」的回答不标注引用是合理的，所以这里只陈述事实，不断言错误
        trace.add("thinking", "引用校验", f"本轮有 {total} 段证据，回答没有标注引用")
