"""回答引用校验：编号必须来自本轮证据，有证据就要标注。"""

from kb.chat.generation import citation_check
from kb.chat.generation.citation_check import check_answer
from kb.chat.utils import Trace


def test_numbers_are_deduplicated_and_kept():
    report = check_answer("先看 [1]，再看 [2][1]", total=3)

    assert report.used == (1, 2)
    assert report.unknown == ()
    assert report.is_missing is False


def test_out_of_range_number_is_reported():
    report = check_answer("见 [4]", total=3)

    assert report.used == ()
    assert report.unknown == (4,)
    assert report.is_missing is True


def test_zero_index_is_unknown():
    assert check_answer("见 [0]", total=3).unknown == (0,)


def test_three_digit_references_are_checked():
    report = check_answer("见 [1]、[100]、[101]", total=100)

    assert report.used == (1, 100)
    assert report.unknown == (101,)


def test_arbitrarily_long_citation_is_unknown_without_parsing_large_integer():
    report = check_answer("[1] [" + "9" * 5000 + "]", total=1)

    assert report.used == (1,)
    assert report.unknown == ("999999999999999999…",)


def test_answer_without_citation_is_missing_when_evidence_exists():
    assert check_answer("直接回答，没有标注", total=2).is_missing is True


def test_no_evidence_cannot_be_missing():
    assert check_answer("没有引用", total=0).is_missing is False


def test_markdown_link_is_not_a_citation():
    """[文档](url) 不是引用编号；有证据时仍算漏标。"""
    assert check_answer("[文档](https://example.com)", total=1).is_missing is True


def test_note_skips_when_there_is_no_evidence():
    """闲聊或纯说明的回答里，方括号可能只是列表编号，不做判断。"""
    trace = Trace()

    citation_check.note(trace, "可以这样理解：[1] 先做 A [2] 再做 B", 0)

    assert trace.steps == []


def test_note_records_out_of_range_number():
    trace = Trace()

    citation_check.note(trace, "见 [3]", 2)

    assert trace.steps[-1].title == "引用校验"
    assert "[3]" in trace.steps[-1].detail


def test_note_records_missing_citation_with_evidence():
    trace = Trace()

    citation_check.note(trace, "直接回答，没有标注", 2)

    assert trace.steps[-1].title == "引用校验"
    assert "2 段证据" in trace.steps[-1].detail
