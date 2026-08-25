"""Validated contracts shared by ingestion, tools, Agent graph and desktop pet."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


QualityLevel = Literal["unknown", "low", "medium", "high"]
SensorKind = Literal[
    "ppg_vital",
    "environment",
    "posture",
    "activity_context",
    "sensor_health",
]
ActivityState = Literal["work", "rest", "exercise", "meal"]
AgentIntent = Literal[
    "current_state",
    "wellness_forecast",
    "metric_trend",
    "metric_comparison",
    "metric_relationship",
    "explanation",
    "sensor_status",
    "knowledge_qa",
    "visual_qa",
    "reminder_policy_read",
    "reminder_policy_write",
]
MetricName = Literal[
    "heart_rate_bpm",
    "rmssd_ms",
    "temperature_c",
    "humidity_percent",
    "posture_score",
    "screen_distance_cm",
]
EvidenceStatus = Literal["sufficient", "limited", "need_more", "unavailable"]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IntentTimeRange(StrictModel):
    """Normalized time scope used to parameterize deterministic history tools."""

    label: Literal[
        "current",
        "last_hour",
        "recent",
        "this_morning",
        "today",
        "yesterday",
        "last_7_days",
    ] = "current"
    hours: float = Field(default=1.0, gt=0.0, le=168.0)


class ReminderPolicyChange(StrictModel):
    enabled: bool | None = None
    interval_minutes: int | None = Field(default=None, ge=1, le=480)
    grace_seconds: int | None = Field(default=None, ge=1, le=600)
    mute_proactive: bool | None = None


class IntentBundle(StrictModel):
    """Validated semantic interpretation; it never grants arbitrary tool access."""

    raw_task: str = Field(default="", max_length=1000)
    intents: list[AgentIntent] = Field(default_factory=lambda: ["current_state"], max_length=10)
    metrics: list[MetricName] = Field(default_factory=list, max_length=6)
    time_ranges: list[IntentTimeRange] = Field(default_factory=list, max_length=4)
    requires_current_state: bool = True
    requires_knowledge: bool = False
    requires_chart_calibration: bool = False
    context_dependent: bool = False
    side_effect: Literal["set_reminder_policy"] | None = None
    reminder_change: ReminderPolicyChange | None = None
    matched_cues: list[str] = Field(default_factory=list, max_length=20)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class ToolCallRequest(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    arguments: dict[str, Any] = Field(default_factory=dict)


class EvidenceRequirement(StrictModel):
    """Evidence contract for one normalized intent."""

    intent: AgentIntent
    required_tools: list[str] = Field(default_factory=list, max_length=12)
    optional_tools: list[str] = Field(default_factory=list, max_length=12)
    required_metrics: list[MetricName] = Field(default_factory=list, max_length=6)
    minimum_quality: QualityLevel = "unknown"
    minimum_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    freshness_seconds: int | None = Field(default=None, ge=1, le=604800)
    minimum_samples: int = Field(default=0, ge=0, le=10000)
    allow_limited_answer: bool = True


class EvidenceReport(StrictModel):
    """Auditable result of checking observations against evidence contracts."""

    status: EvidenceStatus = "sufficient"
    satisfied: list[str] = Field(default_factory=list, max_length=40)
    missing: list[str] = Field(default_factory=list, max_length=40)
    ignored: list[str] = Field(default_factory=list, max_length=40)
    limitations: list[str] = Field(default_factory=list, max_length=40)
    next_tools: list[ToolCallRequest] = Field(default_factory=list, max_length=12)
    assessed_round: int = Field(default=0, ge=0, le=10)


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
    measurement_session_id: str | None = Field(default=None, max_length=100)
    point_measurement_complete: bool = False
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


class ActivityContextPayload(StrictModel):
    """User-declared work context; it is not an inferred presence signal."""

    source: str = "desktop_pet_declared"
    user_id: str = Field(default="local-user", min_length=1, max_length=100)
    activity_state: ActivityState
    activity_label: str = Field(min_length=1, max_length=20)
    session_id: str = Field(min_length=1, max_length=200)
    state_started_at: datetime
    state_elapsed_sec: float = Field(default=0.0, ge=0, le=604800)
    continuous_work_sec: float = Field(default=0.0, ge=0, le=604800)
    time_since_last_rest_sec: float | None = Field(default=None, ge=0, le=604800)
    last_rest_ended_at: datetime | None = None
    work_seconds_today: float = Field(default=0.0, ge=0, le=86400)
    rest_seconds_today: float = Field(default=0.0, ge=0, le=86400)
    exercise_seconds_today: float = Field(default=0.0, ge=0, le=86400)
    meal_seconds_today: float = Field(default=0.0, ge=0, le=86400)
    user_declared: bool = True
    last_update_time: str | None = None
    diagnostic_allowed: bool = False
    medical_claim_allowed: bool = False

    @model_validator(mode="after")
    def normalize_timestamps(self) -> "ActivityContextPayload":
        self.state_started_at = as_utc(self.state_started_at)
        if self.last_rest_ended_at is not None:
            self.last_rest_ended_at = as_utc(self.last_rest_ended_at)
        return self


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
    "activity_context": ActivityContextPayload,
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
        self.observed_at = as_utc(self.observed_at)
        self.received_at = as_utc(self.received_at)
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
    activity_stale_after_sec: int = Field(default=90, ge=30, le=3600)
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


class ReminderPolicy(StrictModel):
    """Persisted local desktop reminder policy controlled by settings or Agent tools."""

    schema_version: Literal["1.0"] = "1.0"
    enabled: bool = True
    activity_state: Literal["work"] = "work"
    interval_minutes: int = Field(default=45, ge=1, le=480)
    grace_seconds: int = Field(default=60, ge=1, le=600)
    mute_proactive: bool = False
    source: Literal["default", "agent", "api", "desktop_settings"] = "default"
    updated_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def normalize_updated_at(self) -> "ReminderPolicy":
        self.updated_at = as_utc(self.updated_at)
        return self


class FusionMetricSummary(StrictModel):
    """One numeric metric summarized over a time-aligned fusion window."""

    metric: str = Field(min_length=1, max_length=100)
    unit: str = Field(default="", max_length=32)
    latest: float | None = None
    mean: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    p10: float | None = None
    p90: float | None = None
    slope_per_minute: float | None = None
    sample_count: int = Field(default=0, ge=0)
    covered_minute_count: int = Field(default=0, ge=0)
    coverage_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    quality: QualityLevel = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    latest_observed_at: datetime | None = None


class FusionWindow(StrictModel):
    """A model-ready, time-aligned view of trusted feature events."""

    schema_version: Literal["1.0"] = "1.0"
    window_start: datetime
    window_end: datetime
    window_minutes: int = Field(ge=1, le=1440)
    generated_at: datetime = Field(default_factory=utc_now)
    required_sensor_kinds: list[SensorKind]
    present_sensor_kinds: list[SensorKind]
    missing_sensor_kinds: list[SensorKind]
    carried_forward_sensor_kinds: list[SensorKind] = Field(default_factory=list)
    carried_forward_age_seconds: dict[str, float] = Field(default_factory=dict)
    source_event_counts: dict[str, int] = Field(default_factory=dict)
    source_sensor_ids: dict[str, list[str]] = Field(default_factory=dict)
    metrics: dict[str, FusionMetricSummary] = Field(default_factory=dict)
    activity_context: ActivityContextPayload | None = None
    coverage_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    quality: QualityLevel = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class RiskHead(StrictModel):
    status: Literal["unknown", "low", "medium", "high"] = "unknown"
    probability: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    factors: list[str] = Field(default_factory=list, max_length=12)
    unknown_reasons: list[str] = Field(default_factory=list, max_length=12)
    evidence_minutes: int = Field(default=0, ge=0, le=1440)
    required_minutes: int = Field(default=0, ge=0, le=1440)
    explanation: str = Field(default="", max_length=500)


class RiskForecast(StrictModel):
    """Explainable office-wellness forecast; probabilities stay empty for rules."""

    schema_version: Literal["1.0"] = "1.0"
    forecast_id: str = Field(default_factory=lambda: str(uuid4()))
    generated_at: datetime = Field(default_factory=utc_now)
    window_start: datetime | None = None
    window_end: datetime
    window_minutes: int = Field(default=15, ge=1, le=120)
    horizon_minutes: int = Field(default=30, ge=1, le=240)
    model_version: str = Field(default="unimplemented", min_length=1, max_length=100)
    musculoskeletal: RiskHead = Field(default_factory=RiskHead)
    visual: RiskHead = Field(default_factory=RiskHead)
    thermal: RiskHead = Field(default_factory=RiskHead)
    physiological: RiskHead = Field(default_factory=RiskHead)
    break_priority: RiskHead = Field(default_factory=RiskHead)
    input_quality: QualityLevel = "unknown"
    input_coverage_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    missing_sensor_kinds: list[SensorKind] = Field(default_factory=list)
    source_sensor_ids: dict[str, list[str]] = Field(default_factory=dict)
    alert_eligible: bool = False
    cooldown_active: bool = False
    cooldown_remaining_sec: int = Field(default=0, ge=0, le=86400)
    recommendation: str = Field(default="", max_length=500)
    guardrail_notice: str = "仅用于办公健康趋势参考，不用于医疗诊断。"


class UserFeedback(StrictModel):
    """Local EMA label used to train and evaluate later prediction stages."""

    schema_version: Literal["1.0"] = "1.0"
    feedback_id: str = Field(default_factory=lambda: str(uuid4()))
    user_id: str = Field(default="local-user", min_length=1, max_length=100)
    observed_at: datetime = Field(default_factory=utc_now)
    trigger: Literal["random", "risk", "manual", "post_intervention"] = "manual"
    neck_shoulder_discomfort: int | None = Field(default=None, ge=0, le=10)
    eye_strain: int | None = Field(default=None, ge=0, le=10)
    mental_fatigue: int | None = Field(default=None, ge=0, le=10)
    thermal_sensation: int | None = Field(default=None, ge=-3, le=3)
    break_needed: bool | None = None
    intervention_helpful: int | None = Field(default=None, ge=0, le=10)
    related_forecast_id: str | None = Field(default=None, max_length=100)
    note: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def require_one_answer(self) -> "UserFeedback":
        self.observed_at = as_utc(self.observed_at)
        values = (
            self.neck_shoulder_discomfort,
            self.eye_strain,
            self.mental_fatigue,
            self.thermal_sensation,
            self.break_needed,
            self.intervention_helpful,
        )
        if all(value is None for value in values):
            raise ValueError("User feedback must contain at least one answer")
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
        "wellness_forecast",
        "ppg_analysis",
        "environment_analysis",
        "posture_analysis",
        "sensor_status",
        "knowledge_qa",
        "visual_qa",
        "reminder_policy",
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
    thread_id: str = Field(default="default", min_length=1, max_length=128)
    knowledge_response_mode: Literal["raw_chunks", "llm_refine"] = "llm_refine"


class AgentContextStats(StrictModel):
    budget: int = Field(default=12_000, ge=1)
    projected_tokens: int = Field(default=0, ge=0)
    current_request_tokens: int = Field(default=0, ge=0)
    recent_message_tokens: int = Field(default=0, ge=0)
    recent_message_pages_loaded: int = Field(default=0, ge=0)
    recent_message_rows_loaded: int = Field(default=0, ge=0)
    recent_message_scan_limit_reached: bool = False
    thread_summary_tokens: int = Field(default=0, ge=0)
    recalled_memory_tokens: int = Field(default=0, ge=0)
    tool_observation_tokens: int = Field(default=0, ge=0)
    rag_evidence_tokens: int = Field(default=0, ge=0)
    fixed_and_margin_tokens: int = Field(default=0, ge=0)
    remaining_tokens: int = Field(default=0, ge=0)
    recalled_memory_count: int = Field(default=0, ge=0)
    tool_rounds: int = Field(default=1, ge=0, le=10)
    compressed: bool = False


class AgentRunResponse(StrictModel):
    output: AgentFinalOutput
    trace: list[dict[str, Any]]
    thread_id: str = "default"
    context: AgentContextStats = Field(default_factory=AgentContextStats)
    intent: IntentBundle = Field(default_factory=IntentBundle)
    requirements: list[EvidenceRequirement] = Field(default_factory=list, max_length=12)
    evidence: EvidenceReport = Field(default_factory=EvidenceReport)


class IngestionResponse(StrictModel):
    accepted: bool = True
    event_id: int
    proactive_action: PetActionOutput | None = None
