"""Watch a Windows Bluetooth receive folder and ingest stable files."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from ..storage.db import SQLiteStorage
from ..storage.file_store import LocalFileStore
from .base import BaseTransport


class BluetoothFileWatcherTransport(BaseTransport):
    def __init__(self, storage: SQLiteStorage, file_store: LocalFileStore, event_bus=None) -> None:
        super().__init__(event_bus)
        self.storage = storage
        self.file_store = file_store
        self._observer = None
        self._session_id: int | None = None
        self._processing: set[Path] = set()
        self._lock = threading.Lock()

    def start(self, directory: str | Path) -> None:
        watch_path = Path(directory).resolve()
        if not watch_path.is_dir():
            raise ValueError(f"监听目录不存在：{watch_path}")
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except ImportError as exc:
            raise RuntimeError("缺少 watchdog，请先安装 requirements.txt") from exc

        transport = self

        class Handler(FileSystemEventHandler):
            def on_created(self, event) -> None:
                if not event.is_directory:
                    transport._queue(Path(event.src_path))

            def on_moved(self, event) -> None:
                if not event.is_directory:
                    transport._queue(Path(event.dest_path))

        self._session_id = self.storage.create_session("bluetooth_file", {"directory": str(watch_path)})
        self._observer = Observer()
        self._observer.schedule(Handler(), str(watch_path), recursive=False)
        self._observer.start()
        self._running.set()
        self._status("watching", f"正在监听：{watch_path}")

    def _queue(self, path: Path) -> None:
        with self._lock:
            if path in self._processing:
                return
            self._processing.add(path)
        threading.Thread(target=self._ingest_when_stable, args=(path,), daemon=True).start()

    def _ingest_when_stable(self, path: Path) -> None:
        try:
            stable = 0
            previous = -1
            for _ in range(60):
                if not path.exists() or not path.is_file():
                    time.sleep(0.5)
                    continue
                size = path.stat().st_size
                if size == previous:
                    stable += 1
                    if stable >= 3:
                        break
                else:
                    stable = 0
                    previous = size
                time.sleep(0.5)
            else:
                raise TimeoutError(f"文件写入长时间未稳定：{path.name}")
            record = self.file_store.save_file(path, "bluetooth_file")
            self.storage.insert_received_file(record, self._session_id)
            self.events.emit("file", record)
            self._status("received", f"文件已入库：{record.filename}")
        except Exception as exc:
            self._error(f"文件入库失败：{path.name}：{exc}", exc)
        finally:
            with self._lock:
                self._processing.discard(path)

    def stop(self) -> None:
        self._running.clear()
        if self._observer:
            self._observer.stop()
            self._observer.join(timeout=5)
            self._observer = None
        if self._session_id:
            self.storage.finish_session(self._session_id)
            self._session_id = None
        self._status("stopped", "目录监听已停止")

