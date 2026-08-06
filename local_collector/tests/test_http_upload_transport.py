import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

from local_collector.storage.db import SQLiteStorage
from local_collector.storage.file_store import LocalFileStore
from local_collector.transports.http_upload_transport import HttpUploadTransport


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_http_upload_round_trip(tmp_path: Path):
    storage = SQLiteStorage(tmp_path / "collector.db")
    transport = HttpUploadTransport(storage, LocalFileStore(tmp_path / "received"))
    port = _free_port()
    transport.start("127.0.0.1", port)
    root_url = f"http://127.0.0.1:{port}/"
    try:
        for _ in range(50):
            try:
                with urllib.request.urlopen(root_url, timeout=1) as response:
                    assert response.status == 200
                break
            except (OSError, urllib.error.URLError):
                time.sleep(0.05)
        else:
            raise AssertionError("HTTP upload server did not start")

        boundary = "healthdesk-test-boundary"
        content = b"heart_rate,76\n"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="sample.csv"\r\n'
            "Content-Type: text/csv\r\n\r\n"
        ).encode() + content + f"\r\n--{boundary}--\r\n".encode()
        request = urllib.request.Request(
            f"{root_url}upload",
            data=body,
            method="POST",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            assert response.status == 200

        assert storage.count("received_files") == 1
        stored = storage.recent_files(1)[0]
        assert Path(stored["storage_path"]).read_bytes() == content
    finally:
        transport.stop()
        storage.close()

