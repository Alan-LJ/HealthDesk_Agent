"""Validated data contracts shared by every collector layer."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class CollectorModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RawPacket(CollectorModel):
    source_type: str
    device_name: str | None = None
    device_address: str | None = None
    timestamp: str = Field(default_factory=utc_now_iso)
    payload_hex: str | None = None
    payload_text: str | None = None
    payload_len: int | None = None
    channel: str | None = None
    parser_name: str = "raw"
    parsed_json: dict[str, Any] | None = None


class ReceivedFile(CollectorModel):
    source_type: str
    filename: str
    mime_type: str | None = None
    file_size: int = Field(ge=0)
    sha256: str
    storage_path: str
    received_at: str = Field(default_factory=utc_now_iso)
    metadata_json: dict[str, Any] | None = None


class SensorSample(CollectorModel):
    source_type: str
    sensor_type: str
    timestamp: str = Field(default_factory=utc_now_iso)
    value_json: dict[str, Any]
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    quality: str | None = None


class PolarH10Sample(CollectorModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    device_address: str | None = None
    heart_rate_bpm: int = Field(ge=0, le=65535)
    rr_intervals_ms: list[float] = Field(default_factory=list)
    sensor_contact_status: str = "unknown"
    energy_expended: int | None = None
    raw_payload_hex: str


class PolarVerityPpgFrame(CollectorModel):
    """One decoded Verity Sense PMD PPG frame kept in the Collector only."""

    timestamp: str = Field(default_factory=utc_now_iso)
    device_address: str | None = None
    pmd_timestamp_ns: int = Field(ge=0)
    sample_rate_hz: int = Field(gt=0)
    frame_type: int = Field(ge=0, le=127)
    compressed: bool = False
    channels: list[list[int]] = Field(default_factory=list)
    ambient: list[int] = Field(default_factory=list)
    raw_payload_hex: str


class VitalTrend(CollectorModel):
    source: str = "ble_heart_rate"
    device_type: str = "optical_ppg_or_heart_rate"
    heart_rate_bpm: int | None = None
    avg_hr_30s: float | None = None
    avg_hr_60s: float | None = None
    rr_intervals_ms: list[float] = Field(default_factory=list)
    rr_count_60s: int = 0
    rmssd_ms: float | None = None
    ppg_sample_rate_hz: int | None = Field(default=None, gt=0)
    ppg_channel_count: int | None = Field(default=None, ge=0)
    raw_ppg_available: bool = False
    ppg_stream_mode: Literal["heart_rate", "ppg", "ppi", "unknown"] = "unknown"
    signal_quality: Literal["unknown", "low", "medium", "high"] = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    last_update_time: str = Field(default_factory=utc_now_iso)
    diagnostic_allowed: bool = False
    medical_claim_allowed: bool = False


class EnvironmentReading(CollectorModel):
    """Latest normalized BLE Environmental Sensing values for one device."""

    source: str = "ble_environment"
    device_name: str | None = None
    device_address: str | None = None
    measurement_session_id: str | None = None
    point_measurement_complete: bool = False
    measurement_mode: Literal[
        "continuous", "periodic_snapshot", "point_measurement"
    ] = "continuous"
    refresh_interval_sec: int | None = Field(default=None, ge=30, le=86400)
    temperature_c: float | None = Field(default=None, ge=-100.0, le=500.0)
    humidity_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    signal_quality: Literal["unknown", "low", "medium", "high"] = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    last_update_time: str = Field(default_factory=utc_now_iso)
    diagnostic_allowed: bool = False
    medical_claim_allowed: bool = False
