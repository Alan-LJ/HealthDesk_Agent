from datetime import datetime, timezone
from types import SimpleNamespace

from healthdesk_agent.posture import (
    CalibrationData,
    PostureAlertGate,
    PostureAngles,
    PostureEvaluationWindow,
    PostureMonitorConfig,
    PostureScorer,
    PostureSnapshot,
    _camera_index_candidates,
    analyze_camera_frame,
    evaluate_landmark_quality,
)
from healthdesk_agent.repository import AgentRepository
from healthdesk_agent.schemas import FeatureEnvelope
from healthdesk_agent.tools import HealthDeskTools


def test_positiondetect_weighted_score_is_relative_to_personal_baseline():
    scorer = PostureScorer(CalibrationData(2.0, 1.0, 0.5, 0.0))
    assert scorer.score(PostureAngles(2.0, 1.0, 0.5)) == 100
    assert scorer.score(PostureAngles(12.0, 9.0, 5.0)) < 50


class _FakeFrame:
    size = 16
    shape = (2, 2, 3)


class _FakeCv2:
    COLOR_BGR2GRAY = 1
    COLOR_BGRA2GRAY = 2

    def __init__(self, mean: float, contrast: float) -> None:
        self.mean = mean
        self.contrast = contrast

    @staticmethod
    def cvtColor(frame, _conversion):
        return frame

    def meanStdDev(self, _frame):
        return [[self.mean]], [[self.contrast]]


def test_camera_frame_gate_rejects_opened_but_black_frame():
    quality = analyze_camera_frame(_FakeCv2(0.1, 0.2), _FakeFrame())

    assert quality.usable is False
    assert "黑帧" in quality.hint


def test_camera_frame_gate_accepts_a_real_image_distribution():
    quality = analyze_camera_frame(_FakeCv2(96.0, 31.0), _FakeFrame())

    assert quality.usable is True


def test_camera_config_defaults_to_backend_and_index_fallback():
    config = PostureMonitorConfig.from_mapping({"posture_camera_index": 2})

    assert config.camera_backend == "auto"
    assert config.camera_auto_fallback is True
    assert _camera_index_candidates(2, True) == [2, 0, 1, 3]


def test_three_second_window_uses_median_angles():
    window = PostureEvaluationWindow(
        window_seconds=3.0,
        minimum_samples=5,
        maximum_sample_gap_seconds=1.2,
    )
    values = [1.0, 2.0, 100.0, 3.0, 4.0, 5.0]
    result = None
    for index, value in enumerate(values):
        result = window.add(
            PostureAngles(value, value + 1, value + 2),
            index * 0.7,
        )
    assert result is not None
    assert result.head_angle == 3.5


def test_posture_alert_gate_has_hysteresis_duration_and_cooldown():
    gate = PostureAlertGate(
        enter_score=50,
        exit_score=60,
        duration_seconds=5,
        cooldown_seconds=30,
    )
    assert gate.update(40, 0) is False
    assert gate.update(42, 4.9) is False
    assert gate.update(42, 5.0) is True
    assert gate.update(42, 10.0) is False
    assert gate.update(60, 11.0) is False
    assert gate.slouching is False


def test_posture_payload_never_claims_frame_retention():
    snapshot = PostureSnapshot(
        camera_index=0,
        person_detected=True,
        calibrated=True,
        posture_state="good",
        score=88,
        angles=PostureAngles(2.0, 1.0, 0.5),
        confidence=0.9,
        observed_at=datetime.now(timezone.utc).isoformat(),
    )
    payload = snapshot.to_payload()
    assert payload["frame_retained"] is False
    assert payload["scoring_mode"] == "upper_body_v2"
    assert payload["hip_landmarks_required"] is False
    validated = FeatureEnvelope(
        sensor_id="camera-0",
        sensor_kind="posture",
        observed_at=datetime.now(timezone.utc),
        quality="high",
        confidence=0.9,
        payload=payload,
    )
    assert validated.payload["neck_inclination_deg"] == 2.0


def test_posture_payload_exposes_local_quality_hint_without_a_frame():
    snapshot = PostureSnapshot(
        camera_index=0,
        person_detected=True,
        calibrated=True,
        posture_state="no_pose",
        score=None,
        angles=None,
        confidence=0.6,
        quality_hint="请让双肩完整进入画面。",
    )

    payload = snapshot.to_payload()
    assert payload["quality_hint"] == "请让双肩完整进入画面。"
    assert "frame" not in payload


def test_landmark_gate_tolerates_one_sided_occlusion():
    landmarks = [SimpleNamespace(visibility=0.0) for _ in range(25)]
    for index, visibility in {
        0: 0.9,
        2: 0.9,
        5: 0.9,
        7: 0.05,
        8: 0.95,
        11: 0.9,
        12: 0.9,
        23: 0.2,
        24: 0.9,
    }.items():
        landmarks[index].visibility = visibility

    quality = evaluate_landmark_quality(landmarks)
    assert quality.usable is True
    assert quality.confidence > 0.6


def test_landmark_gate_uses_the_better_visible_side_of_each_body_region():
    landmarks = [SimpleNamespace(visibility=0.0) for _ in range(25)]
    for index, visibility in {
        0: 0.55,
        2: 0.50,
        5: 0.45,
        7: 0.05,
        8: 0.55,
        11: 0.50,
        12: 0.10,
        23: 0.25,
        24: 0.05,
    }.items():
        landmarks[index].visibility = visibility

    quality = evaluate_landmark_quality(landmarks)
    assert quality.usable is True


def test_landmark_gate_allows_hips_to_be_outside_the_laptop_camera_crop():
    landmarks = [SimpleNamespace(visibility=0.9) for _ in range(25)]
    landmarks[23].visibility = 0.05
    landmarks[24].visibility = 0.05

    quality = evaluate_landmark_quality(landmarks)
    assert quality.usable is True
    assert "无需髋部" in quality.hint


def test_landmark_gate_still_requires_a_visible_shoulder_region():
    landmarks = [SimpleNamespace(visibility=0.9) for _ in range(13)]
    landmarks[11].visibility = 0.05
    landmarks[12].visibility = 0.05

    quality = evaluate_landmark_quality(landmarks)
    assert quality.usable is False
    assert "肩膀" in quality.hint


def test_upper_body_features_are_computed_without_hip_landmarks():
    landmarks = [
        SimpleNamespace(x=0.5, y=0.5, z=0.0, visibility=0.9)
        for _ in range(13)
    ]
    landmarks[0].x, landmarks[0].y = 0.50, 0.20
    landmarks[2].x, landmarks[2].y = 0.46, 0.22
    landmarks[5].x, landmarks[5].y = 0.54, 0.22
    landmarks[11].x, landmarks[11].y = 0.38, 0.50
    landmarks[12].x, landmarks[12].y = 0.62, 0.50

    features = PostureScorer().extract_angles(landmarks, image_aspect_ratio=4 / 3)

    assert features.neck_inclination == 0.0
    assert features.head_tilt == 0.0
    assert features.shoulder_tilt == 0.0
    assert 0.3 < features.head_scale_ratio < 0.4


def test_upper_body_baseline_round_trip_rejects_legacy_hip_based_baseline():
    baseline = CalibrationData(2.0, 1.0, 0.5, 123.0, 0.33)
    restored = CalibrationData.from_mapping(baseline.to_mapping())

    assert restored == baseline
    assert CalibrationData.from_mapping(
        {
            "head_angle": 2.0,
            "spine_angle": 1.0,
            "shoulder_angle": 0.5,
            "recorded_at": 123.0,
        }
    ) is None


def test_posture_feature_is_available_to_semantic_tool(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    repository.save_feature(
        FeatureEnvelope(
            sensor_id="camera-0",
            sensor_kind="posture",
            observed_at=datetime.now(timezone.utc),
            quality="high",
            confidence=0.9,
            payload={
                "person_detected": True,
                "calibrated": True,
                "posture_state": "bad",
                "score": 42,
                "head_angle_deg": 11.0,
                "spine_angle_deg": 7.0,
                "shoulder_angle_deg": 3.0,
                "alert_triggered": True,
                "signal_quality": "high",
                "confidence": 0.9,
            },
        )
    )
    tools = HealthDeskTools(repository)
    state = tools.get_posture_state()
    analysis = tools.analyze_current_health("请分析我的坐姿")
    assert state["feature"]["payload"]["score"] == 42
    assert state["privacy"]["frame_forwarded_to_agent"] is False
    assert analysis["task_type"] == "posture_analysis"
    assert "posture_bad" in analysis["risk_tags"]
    assert repository.metric_history("posture_score")[0]["value"] == 42
    repository.close()


def test_health_snapshot_keeps_a_recent_valid_score_during_landmark_dropout(tmp_path):
    repository = AgentRepository(tmp_path / "agent.db")
    now = datetime.now(timezone.utc)
    repository.save_feature(
        FeatureEnvelope(
            sensor_id="camera-0",
            sensor_kind="posture",
            observed_at=now,
            quality="high",
            confidence=0.9,
            payload={
                "person_detected": True,
                "calibrated": True,
                "posture_state": "good",
                "score": 91,
                "signal_quality": "high",
                "confidence": 0.9,
            },
        )
    )
    repository.save_feature(
        FeatureEnvelope(
            sensor_id="camera-0",
            sensor_kind="posture",
            observed_at=now,
            quality="medium",
            confidence=0.6,
            payload={
                "person_detected": True,
                "calibrated": True,
                "posture_state": "no_pose",
                "score": None,
                "signal_quality": "medium",
                "confidence": 0.6,
                "quality_hint": "请让双肩完整进入画面。",
            },
        )
    )

    snapshot = HealthDeskTools(repository).get_health_snapshot()
    assert snapshot["posture"]["payload"]["score"] is None
    assert snapshot["posture"]["last_valid_score"] == 91
    repository.close()
