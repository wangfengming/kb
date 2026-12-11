from kb.evals import mine_chat


def test_doc_names_dedupes_and_skips_web_sources():
    sources = [
        {"source_type": "document", "doc_name": "制度.pdf"},
        {"source_type": "document", "doc_name": "制度.pdf"},
        {"source_type": "document", "doc_name": "简历.pdf"},
        {"source_type": "web", "title": "新闻"},
    ]

    assert mine_chat._doc_names(sources) == ["制度.pdf", "简历.pdf"]


def test_sources_accepts_json_string_and_ignores_bad_rows():
    raw = '[{"source_type": "document", "doc_name": "制度.pdf"}, "bad"]'

    assert mine_chat._doc_names(mine_chat._sources(raw)) == ["制度.pdf"]
    assert mine_chat._sources("not json") == []


def test_skip_filters_greetings_and_long_questions():
    assert mine_chat._skip("你好") is True
    assert mine_chat._skip("你可以做什么？") is True
    assert mine_chat._skip("转正合议流程是什么") is False
    assert mine_chat._skip("问" * 501) is True


def test_clean_collapses_whitespace():
    assert mine_chat._clean("  转正\n合议   流程  ") == "转正 合议 流程"
