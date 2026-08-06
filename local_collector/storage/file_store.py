"""Safe, date-partitioned local file storage."""

from __future__ import annotations

import hashlib
import mimetypes
import os
import re
import shutil
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from ..parsers.file_metadata_parser import FileMetadataParser
from .models import ReceivedFile, utc_now_iso


_UNSAFE = re.compile(r"[^\w.()\[\] -]", re.UNICODE)


def sanitize_filename(filename: str) -> str:
    name = unicodedata.normalize("NFKC", Path(filename).name)
    name = "".join(char for char in name if char.isprintable())
    name = _UNSAFE.sub("_", name).strip(" .")
    if not name or name in {".", ".."}:
        name = "received_file"
    stem, suffix = os.path.splitext(name)
    stem = stem[:160] or "received_file"
    return f"{stem}{suffix[:20]}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class LocalFileStore:
    def __init__(self, root: str | Path = "data/received") -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.metadata_parser = FileMetadataParser()

    def _target(self, filename: str, source_type: str) -> Path:
        safe_source = re.sub(r"[^a-zA-Z0-9_-]", "_", source_type) or "unknown"
        directory = self.root / datetime.now().strftime("%Y%m%d") / safe_source
        directory.mkdir(parents=True, exist_ok=True)
        safe_name = sanitize_filename(filename)
        target = directory / safe_name
        counter = 1
        while target.exists():
            target = directory / f"{Path(safe_name).stem}_{counter}{Path(safe_name).suffix}"
            counter += 1
        target = target.resolve()
        if self.root not in target.parents:
            raise ValueError("Resolved file path escaped the storage root")
        return target

    def save_file(self, source_path: str | Path, source_type: str) -> ReceivedFile:
        source = Path(source_path).resolve(strict=True)
        if not source.is_file():
            raise ValueError(f"Not a file: {source}")
        target = self._target(source.name, source_type)
        with source.open("rb") as incoming, target.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
        return self._build_record(target, source_type)

    def save_stream(
        self,
        stream: BinaryIO,
        filename: str,
        source_type: str,
        max_bytes: int | None = None,
    ) -> ReceivedFile:
        target = self._target(filename, source_type)
        try:
            with target.open("xb") as outgoing:
                total = 0
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    total += len(chunk)
                    if max_bytes is not None and total > max_bytes:
                        raise ValueError(f"文件超过上传上限 {max_bytes // (1024 * 1024)} MB")
                    outgoing.write(chunk)
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return self._build_record(target, source_type)

    def _build_record(self, target: Path, source_type: str) -> ReceivedFile:
        mime_type, _ = mimetypes.guess_type(target.name)
        return ReceivedFile(
            source_type=source_type,
            filename=target.name,
            mime_type=mime_type or "application/octet-stream",
            file_size=target.stat().st_size,
            sha256=sha256_file(target),
            storage_path=str(target),
            received_at=utc_now_iso(),
            metadata_json=self.metadata_parser.parse(target),
        )
