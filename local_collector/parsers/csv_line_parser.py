"""Stateful CSV line parser supporting a header followed by sensor rows."""

from __future__ import annotations

import csv
from io import StringIO
from typing import Any

from ..storage.models import SensorSample, utc_now_iso


DEFAULT_FIELDS = ["timestamp", "sensor_type", "value", "unit"]


class CsvLineParser:
    name = "csv_line"

    def __init__(self) -> None:
        self.headers: list[str] | None = None

    def parse(self, line: str | bytes) -> dict[str, Any] | None:
        if isinstance(line, bytes):
            line = line.decode("utf-8", errors="replace")
        try:
            row = next(csv.reader(StringIO(line.strip())))
        except (csv.Error, StopIteration):
            return None
        if len(row) < 2:
            return None
        row = [cell.strip() for cell in row]
        normalized = [cell.lower() for cell in row]
        if "sensor_type" in normalized:
            self.headers = normalized
            return None
        headers = self.headers or DEFAULT_FIELDS[: len(row)]
        if len(row) > len(headers):
            headers += [f"field_{index}" for index in range(len(headers), len(row))]
        return dict(zip(headers, row))

    def to_sensor_sample(self, value: dict[str, Any], source_type: str = "bluetooth_serial") -> SensorSample | None:
        sensor_type = value.get("sensor_type")
        if not sensor_type:
            return None
        payload = {key: item for key, item in value.items() if key not in {"timestamp", "sensor_type"}}
        return SensorSample(
            source_type=source_type,
            sensor_type=str(sensor_type),
            timestamp=str(value.get("timestamp") or utc_now_iso()),
            value_json=payload,
        )

