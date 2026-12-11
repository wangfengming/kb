"""评测语料自检：每道题的 expect_docs 都必须能在 fixtures 里找到对应文档。"""

from pathlib import Path

from kb.common.config import settings
from kb.evals.metrics import doc_recall
from kb.evals.runner import load_cases
from kb.evals.seed import FIXTURES_DIR, find_files, stage


def _names(path: Path) -> list[str]:
    return [file.name for file in find_files([path])]


def test_dataset_fixtures_cover_expect_docs():
    names = _names(FIXTURES_DIR / "dataset")
    cases = load_cases(FIXTURES_DIR.parent / "dataset.jsonl")

    for case in cases:
        if case.expect_docs:
            assert doc_recall(case.expect_docs, names) == 1.0, case.question


def test_corpus_fixtures_cover_expect_docs():
    names = _names(FIXTURES_DIR / "corpus")
    cases = load_cases(FIXTURES_DIR.parent / "corpus.jsonl")

    for case in cases:
        if case.expect_docs:
            assert doc_recall(case.expect_docs, names) == 1.0, case.question


def test_find_files_skips_unsupported_and_dedupes(tmp_path):
    (tmp_path / "a.md").write_text("a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    (tmp_path / ".DS_Store").write_text("", encoding="utf-8")

    files = find_files([tmp_path, tmp_path / "a.md"])

    assert [file.name for file in files] == ["a.md", "b.txt"]


def test_stage_copies_instead_of_moving(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    source = tmp_path / "repo" / "kb-smoke.pdf"
    source.parent.mkdir()
    source.write_bytes(b"fixture")

    staged = stage(source)

    assert source.read_bytes() == b"fixture"
    assert staged.read_bytes() == b"fixture"
