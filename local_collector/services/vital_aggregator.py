"""Rolling 30/60-second heart-rate and RR aggregation."""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone

from ..storage.models import VitalTrend


@dataclass(frozen=True)
class _HeartRatePoint:
    at: float
    bpm: int


@dataclass(frozen=True)
class _RrPoint:
    at: float
    value_ms: float


class VitalAggregator:
    def __init__(self) -> None:
        self._heart_rates: deque[_HeartRatePoint] = deque()
        self._rr_intervals: deque[_RrPoint] = deque()
        self._last_update: float | None = None
        self._source = "ble_heart_rate"
        self._device_type = "optical_ppg_or_heart_rate"
        self._ppg_sample_rate_hz: int | None = None
        self._ppg_channel_count: int | None = None
        self._raw_ppg_available = False
        self._stream_mode = "unknown"
        self._lock = threading.RLock()

    def add_sample(
        self,
        heart_rate_bpm: int,
        rr_intervals_ms: list[float] | None = None,
        at: float | None = None,
        *,
        source: str | None = None,
        device_type: str | None = None,
        stream_mode: str = "heart_rate",
    ) -> VitalTrend:
        timestamp = datetime.now(timezone.utc).timestamp() if at is None else float(at)
        with self._lock:
            self._heart_rates.append(_HeartRatePoint(timestamp, int(heart_rate_bpm)))
            for value in rr_intervals_ms or []:
                if math.isfinite(value) and value > 0:
                    self._rr_intervals.append(_RrPoint(timestamp, float(value)))
            self._last_update = timestamp
            self._source = source or self._source
            self._device_type = device_type or self._device_type
            self._stream_mode = stream_mode
            if stream_mode != "ppg":
                self._raw_ppg_available = False
                self._ppg_sample_rate_hz = None
                self._ppg_channel_count = None
            self._prune(timestamp)
            return self._build(timestamp)

    def update_ppg_stream(
        self,
        sample_rate_hz: int,
        channel_count: int,
        at: float | None = None,
        *,
        reset_vitals: bool = False,
    ) -> VitalTrend:
        """Record fresh raw PPG availability without forwarding waveform samples."""

        timestamp = datetime.now(timezone.utc).timestamp() if at is None else float(at)
        with self._lock:
            if reset_vitals:
                self._heart_rates.clear()
                self._rr_intervals.clear()
            self._last_update = timestamp
            self._source = "polar_verity_sense"
            self._device_type = "optical_ppg"
            self._ppg_sample_rate_hz = int(sample_rate_hz)
            self._ppg_channel_count = int(channel_count)
            self._raw_ppg_available = True
            self._stream_mode = "ppg"
            self._prune(timestamp)
            return self._build(timestamp)

    def add_ppi_samples(
        self,
        heart_rate_bpm: int | None,
        pp_intervals_ms: list[float],
        at: float | None = None,
    ) -> VitalTrend:
        """Aggregate Verity Sense PMD PPI batches, including batches with HR=0."""

        timestamp = datetime.now(timezone.utc).timestamp() if at is None else float(at)
        with self._lock:
            if heart_rate_bpm is not None and heart_rate_bpm > 0:
                self._heart_rates.append(_HeartRatePoint(timestamp, int(heart_rate_bpm)))
            for value in pp_intervals_ms:
                if math.isfinite(value) and value > 0:
                    self._rr_intervals.append(_RrPoint(timestamp, float(value)))
            self._last_update = timestamp
            self._source = "polar_verity_sense"
            self._device_type = "optical_ppg"
            self._ppg_sample_rate_hz = None
            self._ppg_channel_count = None
            self._raw_ppg_available = False
            self._stream_mode = "ppi"
            self._prune(timestamp)
            return self._build(timestamp)

    def resume_heart_rate_stream(self, at: float | None = None) -> VitalTrend:
        """Leave PMD mode and wait for fresh standard BLE heart-rate samples."""

        timestamp = datetime.now(timezone.utc).timestamp() if at is None else float(at)
        with self._lock:
            self._ppg_sample_rate_hz = None
            self._ppg_channel_count = None
            self._raw_ppg_available = False
            self._stream_mode = "heart_rate"
            self._prune(timestamp)
            return self._build(timestamp)

    def trend(self, now: float | None = None) -> VitalTrend:
        timestamp = datetime.now(timezone.utc).timestamp() if now is None else float(now)
        with self._lock:
            self._prune(timestamp)
            return self._build(timestamp)

    def _prune(self, now: float) -> None:
        while self._heart_rates and now - self._heart_rates[0].at > 60:
            self._heart_rates.popleft()
        while self._rr_intervals and now - self._rr_intervals[0].at > 60:
            self._rr_intervals.popleft()

    def _build(self, now: float) -> VitalTrend:
        last_update_iso = datetime.fromtimestamp(self._last_update or now, timezone.utc).isoformat()
        if self._last_update is None:
            return VitalTrend(
                source=self._source,
                device_type=self._device_type,
                last_update_time=last_update_iso,
            )

        hr_60 = [point.bpm for point in self._heart_rates]
        hr_30 = [point.bpm for point in self._heart_rates if now - point.at <= 30]
        rr = [point.value_ms for point in self._rr_intervals]
        age = max(0.0, now - self._last_update)
        if age <= 10 and len(rr) >= 5:
            quality, confidence = "high", 0.95
        elif age <= 30:
            quality, confidence = "medium", 0.75
        else:
            quality, confidence = "low", 0.3

        return VitalTrend(
            source=self._source,
            device_type=self._device_type,
            heart_rate_bpm=hr_60[-1] if hr_60 else None,
            avg_hr_30s=sum(hr_30) / len(hr_30) if hr_30 else None,
            avg_hr_60s=sum(hr_60) / len(hr_60) if hr_60 else None,
            rr_intervals_ms=rr,
            rr_count_60s=len(rr),
            rmssd_ms=self.calculate_rmssd(rr),
            ppg_sample_rate_hz=self._ppg_sample_rate_hz,
            ppg_channel_count=self._ppg_channel_count,
            raw_ppg_available=self._raw_ppg_available,
            ppg_stream_mode=self._stream_mode,
            signal_quality=quality,
            confidence=confidence,
            last_update_time=last_update_iso,
        )

    @staticmethod
    def calculate_rmssd(rr_intervals_ms: list[float]) -> float | None:
        if len(rr_intervals_ms) < 2:
            return None
        differences = [right - left for left, right in zip(rr_intervals_ms, rr_intervals_ms[1:])]
        return math.sqrt(sum(value * value for value in differences) / len(differences))
