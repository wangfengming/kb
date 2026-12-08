from kb.common.utils.storage import Storage


def test_content_addressed_storage(tmp_path):
    store = Storage(tmp_path)
    first = tmp_path / "a.txt"
    first.write_text("hello", encoding="utf-8")
    digest = store.digest(first)
    target = store.save_stream(first, digest, ".txt")
    assert target.exists()
    assert not first.exists()
    assert store.digest(target) == digest

    again = tmp_path / "b.txt"
    again.write_text("hello", encoding="utf-8")
    target2 = store.save_stream(again, digest, ".txt")
    assert target2 == target
    assert not again.exists()

