"""Validated contracts shared by ingestion, tools, Agent graph and desktop pet."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


QualityLevel = Literal["unknown", "low", "medium", "high"]
SensorKind = Literal["ppg_vital", "environment", "posture", "sensor_health"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PpgVitalPayload(StrictModel):
    source: str = "ble_heart_rate"
    device_type: str = "optical_ppg"
    heart_rate_bpm: int | None = Field(default=None, ge=0, le=300)
    avg_hr_30s: float | None = Field(default=None, ge=0, le=300)
    avg_hr_60s: float | None = Field(default=None, ge=0, le=300)
    rr_intervals_ms: list[float] = Field(default_factory=list, max_length=300)
    rr_count_60s: int = Field(default=0, ge=0, le=1000)
    rmssd_ms: float | None = Field(default=None, ge=0, le=5000)
    ppg_sample_rate_hz: int | None = Field(default=None, gt=0)
    ppg_channel_count: int | None = Field(default=None, ge=0)
    raw_ppg_available: bool = False
    ppg_stream_mode: Literal["heart_rate", "ppg", "ppi", "unknown"] = "unknown"
    signal_quality: QualityLevel = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    last_update_time: str | None = None
    diagnostic_allowed: bool = False
    medical_claim_allowed: bool = False


class EnvironmentPayload(StrictModel):
    source: str = "ble_environment"
    device_name: str | None = None
    device_address: str | None = None
    temperature_c: float | None = Field(default=None, ge=-100, le=500)
    humidity_percent: float | None = Field(default=None, ge=0, le=100)
    signal_quality: QualityLevel = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    last_update_time: str | None = None
    diagnostic_allowed: bool = False
    medical_claim_allowed: bool = False


class PosturePayload(StrictModel):
    """A privacy-preserving posture result; camera frames never enter the Agent."""

    source: str = "positiondetect_local"
    camera_index: int = Field(default=0, ge=0, le=32)
    person_detected: bool = False
    calibrated: bool = False
    posture_state: Literal[
        "calibrating", "good", "attention", "bad", "no_pose", "unknown"
    ] = "unknown"
    score: int | None = Field(default=None, ge=0, le=100)
    scoring_mode: Literal["upper_body_v2", "legacy_full_body"] = "legacy_full_body"
    hip_landmarks_required: bool = True
    neck_inclination_deg: float | None = Field(default=None, ge=0, le=180)
    head_tilt_deg: float | None = Field(default=None, ge=0, le=180)
    shoulder_tilt_deg: float | None = Field(default=None, ge=0, le=180)
    head_scale_ratio: float | None = Field(default=None, ge=0, le=10)
    head_angle_deg: float | None = Field(default=None, ge=0, le=180)
    spine_angle_deg: float | None = Field(default=None, ge=0, le=180)
    shoulder_angle_deg: float | None = Field(default=None, ge=0, le=180)
    evaluation_window_sec: float = Field(default=3.0, ge=0.5, le=30)
    alert_triggered: bool = False
    signal_quality: QualityLevel = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    quality_hint: str = Field(default="", max_length=240)
    screen_distance_cm: float | None = Field(default=None, ge=10, le=300)
    screen_distance_raw_cm: float | None = Field(default=None, ge=10, le=300)
    screen_distance_calibrated: bool = False
    screen_distance_quality: QualityLevel = "unknown"
    screen_distance_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    screen_distance_sample_count: int = Field(default=0, ge=0, le=1000)
    screen_distance_attention_cm: float = Field(default=50.0, ge=25, le=100)
    screen_distance_too_close: bool | None = None
    iris_diameter_px: float | None = Field(default=None, ge=0, le=1000)
    binocular_difference_ratio: float | None = Field(default=None, ge=0, le=10)
    head_yaw_deg: float | None = Field(default=None, ge=-180, le=180)
    head_pitch_deg: float | None = Field(default=None, ge=-180, le=180)
    head_roll_deg: float | None = Field(default=None, ge=-180, le=180)
    screen_distance_hint: str = Field(default="", max_length=240)
    last_update_time: str | None = None
    frame_retained: bool = False
    diagnostic_allowed: bool = False
    medical_claim_allowed: bool = False


class SensorHealthPayload(StrictModel):
    connected: bool
    battery_percent: int | None = Field(default=None, ge=0, le=100)
    rssi: int | None = Field(default=None, ge=-150, le=20)
    error: str | None = None
    recording_active: bool | None = None
    alarm_flags: list[
        Literal[
            "temperature_high",
            "temperature_low",
            "humidity_high",
            "humidity_low",
        ]
    ] = Field(default_factory=list, max_length=4)


PAYLOAD_MODELS = {
    "ppg_vital": PpgVitalPayload,
    "environment": EnvironmentPayload,
    "posture": PosturePayload,
    "sensor_health": SensorHealthPayload,
}


class FeatureEnvelope(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    sensor_id: str = Field(min_length=1, max_length=200)
    sensor_kind: SensorKind
    observed_at: datetime
    received_at: datetime = Field(default_factory=utc_now)
    sequence: int | None = Field(default=None, ge=0)
    quality: QualityLevel = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    payload: dict[str, Any]

    @model_validator(mode="after")
    def validate_payload(self) -> "FeatureEnvelope":
        model = PAYLOAD_MODELS[self.sensor_kind].model_validate(self.payload)
        self.payload = model.model_dump(mode="json")
        if self.observed_at.tzinfo is None:
            self.observed_at = self.observed_at.replace(tzinfo=timezone.utc)
        else:
            self.observed_at = self.observed_at.astimezone(timezone.utc)
        if self.received_at.tzinfo is None:
            self.received_at = self.received_at.replace(tzinfo=timezone.utc)
        else:
            self.received_at = self.received_at.astimezone(timezone.utc)
        return self


class AgentThresholds(StrictModel):
    ppg_attention_high_bpm: int = Field(default=100, ge=40, le=220)
    ppg_alert_high_bpm: int = Field(default=120, ge=50, le=240)
    ppg_attention_low_bpm: int = Field(default=45, ge=20, le=100)
    temperature_low_c: float = Field(default=22.0, ge=-20, le=40)
    temperature_high_c: float = Field(default=26.0, ge=0, le=60)
    humidity_low_percent: float = Field(default=40.0, ge=0, le=100)
    humidity_high_percent: float = Field(default=60.0, ge=0, le=100)
    posture_attention_score: int = Field(default=50, ge=0, le=100)
    posture_recovery_score: int = Field(default=60, ge=0, le=100)
    posture_reminder_score: int = Field(default=80, ge=0, le=100)
    posture_reminder_duration_sec: int = Field(default=60, ge=5, le=3600)
    posture_reminder_max_gap_sec: int = Field(default=10, ge=2, le=120)
    screen_distance_attention_cm: float = Field(default=50.0, ge=25, le=100)
    ppg_stale_after_sec: int = Field(default=20, ge=5, le=3600)
    environment_stale_after_sec: int = Field(default=300, ge=30, le=86400)
    posture_stale_after_sec: int = Field(default=12, ge=3, le=3600)
    proactive_cooldown_sec: int = Field(default=300, ge=10, le=86400)

    @model_validator(mode="after")
    def validate_ranges(self) -> "AgentThresholds":
        if self.ppg_alert_high_bpm < self.ppg_attention_high_bpm:
            raise ValueError("ppg_alert_high_bpm must be >= ppg_attention_high_bpm")
        if self.temperature_high_c <= self.temperature_low_c:
            raise ValueError("temperature_high_c must be greater than temperature_low_c")
        if self.humidity_high_percent <= self.humidity_low_percent:
            raise ValueError("humidity_high_percent must be greater than humidity_low_percent")
        if self.posture_recovery_score < self.posture_attention_score:
            raise ValueError("posture_recovery_score must be >= posture_attention_score")
        return self


class PetActionOutput(StrictModel):
    emotion: Literal[
        "calm", "happy", "concerned", "tired", "encouraging", "alert"
    ] = "calm"
    animation: Literal["idle", "wave", "breathe", "stretch", "drink", "alert"] = "idle"
    message: str = Field(max_length=240)
    priority: int = Field(default=1, ge=0, le=5)
    interruptible: bool = True
    reason: str = ""


class AgentFinalOutput(StrictModel):
    task_type: Literal[
        "health_snapshot",
        "ppg_analysis",
        "environment_analysis",
        "posture_analysis",
        "sensor_status",
        "knowledge_qa",
    ]
    risk_tags: list[str] = Field(default_factory=list)
    summary: str
    recommendations: list[str] = Field(default_factory=list, max_length=8)
    pet_action: PetActionOutput
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    sources: list[str] = Field(default_factory=list)
    tools_used: list[str] = Field(default_factory=list)
    guardrail_notice: str = "仅用于办公健康趋势参考，不用于医疗诊断。"
    runtime: str = "local_deterministic"
    orchestration: str = "langgraph"
    trace_id: str
    stop: bool = True


class AgentRunRequest(StrictModel):
    task: str = Field(default="请分析我当前的办公健康状态", min_length=1, max_length=1000)
    user_id: str = Field(default="local-user", min_length=1, max_length=100)
    knowledge_response_mode: Literal["raw_chunks", "llm_refine"] = "llm_refine"


class AgentRunResponse(StrictModel):
    output: AgentFinalOutput
    trace: list[dict[str, Any]]


class IngestionResponse(StrictModel):
    accepted: bool = True
    event_id: int
    proactive_action: PetActionOutput | None = None
