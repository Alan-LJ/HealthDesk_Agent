"""Cheap metadata extraction that never requires optional document libraries."""

from __future__ import annotations

import csv
import mimetypes
from pathlib import Path
from typing import Any


class FileMetadataParser:
    name = "file_metadata"

    def parse(self, path: str | Path) -> dict[str, Any]:
        file_path = Path(path)
        mime_type, _ = mimetypes.guess_type(file_path.name)
        metadata: dict[str, Any] = {
            "extension": file_path.suffix.lower(),
            "mime_type": mime_type or "application/octet-stream",
        }
        if file_path.suffix.lower() == ".csv":
            try:
                with file_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
                    rows = []
                    for index, row in enumerate(csv.reader(handle)):
                        if index >= 20:
                            break
                        rows.append(row)
                metadata["csv_preview"] = rows
                metadata["preview_rows"] = len(rows)
            except OSError as exc:
                metadata["preview_error"] = str(exc)
        return metadata

