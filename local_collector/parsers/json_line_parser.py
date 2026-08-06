"""Defensive JSON Lines parsing for SPP sensor messages."""

from __future__ import annotations

import json
from typing import Any

from ..storage.models import SensorSample, utc_now_iso


class JsonLineParser:
    name = "json_line"

    def parse(self, line: str | bytes) -> dict[str, Any] | None:
        if isinstance(line, bytes):
            line = line.decode("utf-8", errors="replace")
        try:
            value = json.loads(line.strip())
        except (json.JSONDecodeError, TypeError, AttributeError):
            return None
        return value if isinstance(value, dict) else None

    def to_sensor_sample(self, value: dict[str, Any], source_type: str = "bluetooth_serial") -> SensorSample | None:
        sensor_type = value.get("sensor_type")
        if not isinstance(sensor_type, str) or not sensor_type.strip():
            return None
        timestamp = value.get("timestamp")
        if not isinstance(timestamp, str) or not timestamp.strip():
            timestamp = utc_now_iso()
        payload = {key: item for key, item in value.items() if key not in {"timestamp", "sensor_type"}}
        return SensorSample(
            source_type=source_type,
            sensor_type=sensor_type.strip(),
            timestamp=timestamp,
            value_json=payload,
            confidence=_optional_float(value.get("confidence")),
            quality=str(value["quality"]) if value.get("quality") is not None else None,
        )


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, min(result, 1.0))

