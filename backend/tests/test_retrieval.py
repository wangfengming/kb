from kb.common.service.retrieval import kw_patterns


def test_cjk_bigrams():
    patterns = kw_patterns("华北区销售额")
    assert "%华北%" in patterns
    assert "%售额%" in patterns


def test_latin_word_kept_whole():
    patterns = kw_patterns("RGB-2024 型号")
    assert "%RGB-2024%" in patterns


def test_patterns_capped():
    patterns = kw_patterns("一" * 200)
    assert len(patterns) <= 32

