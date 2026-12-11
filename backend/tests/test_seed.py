"""评测语料自检：每道题的 expect_docs 都必须能在 fixtures 里找到对应文档。"""

from pathlib import Path

import pytest

from kb.common.config import settings
from kb.evals.metrics import doc_recall
from kb.evals.runner import load_cases
from kb.evals.seed import FIXTURES_DIR, _skip_existing, find_files, main, stage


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


def test_find_files_prunes_hidden_and_vendor_dirs(tmp_path):
    (tmp_path / "a.md").write_text("a", encoding="utf-8")
    (tmp_path / ".hidden.md").write_text("h", encoding="utf-8")
    for name in (".venv", "node_modules", "var", "__pycache__"):
        nested = tmp_path / name / "pkg"
        nested.mkdir(parents=True)
        (nested / "README.md").write_text("x", encoding="utf-8")

    assert [file.name for file in find_files([tmp_path])] == ["a.md"]


def test_find_files_rejects_bad_explicit_paths(tmp_path):
    unsupported = tmp_path / "a.bin"
    unsupported.write_text("x", encoding="utf-8")

    with pytest.raises(ValueError, match="不支持"):
        find_files([unsupported])
    with pytest.raises(ValueError, match="不存在"):
        find_files([tmp_path / "missing"])


def test_main_rejects_stub_embedding(monkeypatch, capsys):
    monkeypatch.setattr(settings, "embedding_provider", "stub")

    assert main([]) == 2
    assert "EMBEDDING_PROVIDER=stub" in capsys.readouterr().out


def test_skip_existing_flags_name_mismatch():
    result = _skip_existing(Path("kb-smoke2.docx"), "差旅制度.docx")

    assert result.state == "failed"
    assert "不一致" in result.detail


def test_stage_copies_instead_of_moving(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    source = tmp_path / "repo" / "kb-smoke.pdf"
    source.parent.mkdir()
    source.write_bytes(b"fixture")

    staged = stage(source)

    assert source.read_bytes() == b"fixture"
    assert staged.read_bytes() == b"fixture"
