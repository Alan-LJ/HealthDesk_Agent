"""Thread-safe latest-value aggregation for BLE temperature/humidity sensors."""

from __future__ import annotations

import threading
from datetime import datetime, timezone

from ..storage.models import EnvironmentReading


class EnvironmentAggregator:
    def __init__(
        self,
        *,
        measurement_mode: str = "point_measurement",
        refresh_interval_sec: int | None = None,
    ) -> None:
        self._temperature_c: float | None = None
        self._humidity_percent: float | None = None
        self._last_update: float | None = None
        self._device_name: str | None = None
        self._device_address: str | None = None
        self._measurement_session_id: str | None = None
        self._point_measurement_complete = False
        self._measurement_mode = measurement_mode
        self._refresh_interval_sec = refresh_interval_sec
        self._lock = threading.RLock()

    @property
    def measurement_mode(self) -> str:
        return self._measurement_mode

    @property
    def refresh_interval_sec(self) -> int | None:
        return self._refresh_interval_sec

    def begin_point_measurement(
        self,
        measurement_session_id: str,
        *,
        device_name: str | None = None,
        device_address: str | None = None,
    ) -> None:
        """Reset the public snapshot for a newly connected ESS device."""

        with self._lock:
            self._temperature_c = None
            self._humidity_percent = None
            self._last_update = None
            self._device_name = device_name
            self._device_address = device_address
            self._measurement_session_id = str(measurement_session_id)
            self._point_measurement_complete = False

    def update(
        self,
        *,
        temperature_c: float | None = None,
        humidity_percent: float | None = None,
        device_name: str | None = None,
        device_address: str | None = None,
        measurement_session_id: str | None = None,
        at: float | None = None,
    ) -> EnvironmentReading:
        timestamp = datetime.now(timezone.utc).timestamp() if at is None else float(at)
        with self._lock:
            if (
                measurement_session_id is not None
                and str(measurement_session_id) != self._measurement_session_id
            ):
                self.begin_point_measurement(
                    str(measurement_session_id),
                    device_name=device_name,
                    device_address=device_address,
                )
            if measurement_session_id is not None and self._point_measurement_complete:
                return self._build(timestamp)
            if temperature_c is not None:
                self._temperature_c = float(temperature_c)
            if humidity_percent is not None:
                self._humidity_percent = float(humidity_percent)
            self._device_name = device_name or self._device_name
            self._device_address = device_address or self._device_address
            self._last_update = timestamp
            if measurement_session_id is not None:
                self._measurement_session_id = str(measurement_session_id)
                self._point_measurement_complete = (
                    self._temperature_c is not None
                    and self._humidity_percent is not None
                )
            return self._build(timestamp)

    def reading(self, now: float | None = None) -> EnvironmentReading:
        timestamp = datetime.now(timezone.utc).timestamp() if now is None else float(now)
        with self._lock:
            return self._build(timestamp)

    def _build(self, now: float) -> EnvironmentReading:
        updated = self._last_update or now
        if self._last_update is None:
            quality, confidence = "unknown", 0.0
        else:
            age = max(0.0, now - self._last_update)
            complete = self._temperature_c is not None and self._humidity_percent is not None
            if age <= 30 and complete:
                quality, confidence = "high", 0.95
            elif age <= 300:
                quality, confidence = "medium", 0.75
            else:
                quality, confidence = "low", 0.3
        return EnvironmentReading(
            device_name=self._device_name,
            device_address=self._device_address,
            measurement_session_id=self._measurement_session_id,
            point_measurement_complete=self._point_measurement_complete,
            measurement_mode=self._measurement_mode,
            refresh_interval_sec=self._refresh_interval_sec,
            temperature_c=self._temperature_c,
            humidity_percent=self._humidity_percent,
            signal_quality=quality,
            confidence=confidence,
            last_update_time=datetime.fromtimestamp(updated, timezone.utc).isoformat(),
        )
