from pathlib import Path

from local_collector.storage.file_store import LocalFileStore, sanitize_filename


def test_file_store_save_and_hash(tmp_path: Path):
    incoming = tmp_path / "incoming.txt"
    incoming.write_bytes(b"healthdesk")
    store = LocalFileStore(tmp_path / "received")

    result = store.save_file(incoming, "file_watch")

    assert Path(result.storage_path).read_bytes() == b"healthdesk"
    assert result.file_size == 10
    assert result.sha256 == "2424f32cb88932860b84cc51d145b86771796af3e7d9a46ffa82cdf63e5a6fcc"


def test_file_store_deduplicates_names(tmp_path: Path):
    incoming = tmp_path / "same.csv"
    incoming.write_text("a,b\n1,2\n", encoding="utf-8")
    store = LocalFileStore(tmp_path / "received")
    first = store.save_file(incoming, "http_upload")
    second = store.save_file(incoming, "http_upload")
    assert first.filename == "same.csv"
    assert second.filename == "same_1.csv"


def test_sanitize_filename_blocks_path_traversal():
    assert sanitize_filename("../../secret.txt") == "secret.txt"
    assert "/" not in sanitize_filename("folder/name.txt")
