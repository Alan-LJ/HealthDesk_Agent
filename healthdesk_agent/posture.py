"""Local posture assessment adapted from Alan-LJ/PositionDetect.

Only pose landmarks and derived scores are processed. Frames are used in memory
for the optional local preview and are never saved or sent to HealthDesk Agent.
"""

from __future__ import annotations

import math
import os
import queue
import statistics
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
DEFAULT_POSE_MODEL_PATH = APP_DIR / "models" / "pose_landmarker_lite.task"
POSE_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/pose_landmarker/"
    "pose_landmarker_lite/float16/latest/pose_landmarker_lite.task"
)
os.environ.setdefault(
    "MPLCONFIGDIR",
    str(PROJECT_ROOT / "data" / "desktop_pet" / ".runtime-cache" / "matplotlib"),
)

POSTURE_LANDMARK_INDEXES = (7, 8, 11, 12, 23, 24)
SCORE_WEIGHTS = {"head": 0.35, "spine": 0.45, "shoulder": 0.20}
PENALTY_COEFFICIENTS = {"head": 12.0, "spine": 18.0, "shoulder": 30.0}


@dataclass(frozen=True, slots=True)
class PostureAngles:
    head_angle: float
    spine_angle: float
    shoulder_angle: float

    def to_payload(self) -> dict[str, float]:
        return {
            "head_angle_deg": round(self.head_angle, 3),
            "spine_angle_deg": round(self.spine_angle, 3),
            "shoulder_angle_deg": round(self.shoulder_angle, 3),
        }


@dataclass(frozen=True, slots=True)
class CalibrationData:
    head_angle: float
    spine_angle: float
    shoulder_angle: float
    recorded_at: float

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> "CalibrationData | None":
        if not value:
            return None
        try:
            return cls(
                head_angle=float(value["head_angle"]),
                spine_angle=float(value["spine_angle"]),
                shoulder_angle=float(value["shoulder_angle"]),
                recorded_at=float(value.get("recorded_at", time.time())),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def to_mapping(self) -> dict[str, float]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class LandmarkQuality:
    """Group-aware landmark quality used by the posture capture gate.

    MediaPipe can assign one partially occluded landmark a low visibility even
    when the corresponding body region remains stable. Treating the minimum of
    all six points as the whole-frame confidence made valid seated poses look as
    if no person was present. The grouped score is tolerant of one-sided
    occlusion while still requiring ears, shoulders and hips to be usable.
    """

    confidence: float
    usable: bool
    hint: str


def evaluate_landmark_quality(landmarks: Sequence[Any] | None) -> LandmarkQuality:
    if landmarks is None or len(landmarks) <= max(POSTURE_LANDMARK_INDEXES):
        return LandmarkQuality(0.0, False, "未检测到人体，请保持上半身在画面中央。")

    def group(indexes: tuple[int, int]) -> float:
        values = [
            max(
                0.0,
                min(1.0, float(getattr(landmarks[index], "visibility", 0.0) or 0.0)),
            )
            for index in indexes
        ]
        # A seated front view often hides one ear, shoulder or hip behind hair,
        # clothing or the desk edge. MediaPipe still estimates both coordinates,
        # so use the better observed side for the capture gate instead of letting
        # one low-visibility landmark reject the complete frame.
        return max(values)

    ears = group((7, 8))
    shoulders = group((11, 12))
    hips = group((23, 24))
    confidence = max(0.0, min(1.0, ears * 0.25 + shoulders * 0.40 + hips * 0.35))
    usable = ears >= 0.35 and shoulders >= 0.45 and hips >= 0.20 and confidence >= 0.38
    if ears < 0.35:
        hint = "头部关键点不稳定，请正对摄像头并避免遮挡耳侧。"
    elif shoulders < 0.45:
        hint = "肩膀关键点不稳定，请让双肩完整进入画面。"
    elif hips < 0.20:
        hint = "髋部关键点不稳定，请将摄像头稍向下调整或坐远一些。"
    elif confidence < 0.38:
        hint = "关键点仍在稳定，请保持自然正坐。"
    else:
        hint = "耳部、肩部和髋部关键点稳定。"
    return LandmarkQuality(confidence, usable, hint)


@dataclass(frozen=True, slots=True)
class _Point:
    x: float
    y: float
    z: float
    world: tuple[float, float, float] | None = None


def _midpoint(a: _Point, b: _Point) -> _Point:
    world = None
    if a.world is not None and b.world is not None:
        world = tuple((left + right) / 2 for left, right in zip(a.world, b.world))
    return _Point((a.x + b.x) / 2, (a.y + b.y) / 2, (a.z + b.z) / 2, world)


def _vertical_angle_2d(a: _Point, b: _Point, aspect_ratio: float) -> float:
    dx = (a.x - b.x) * aspect_ratio
    dy = a.y - b.y
    distance = math.hypot(dx, dy)
    if distance < 1e-6:
        return 0.0
    return abs(math.degrees(math.asin(min(1.0, abs(dx) / distance))))


def _horizontal_angle_2d(a: _Point, b: _Point, aspect_ratio: float) -> float:
    dx = (a.x - b.x) * aspect_ratio
    dy = a.y - b.y
    distance = math.hypot(dx, dy)
    if distance < 1e-6:
        return 0.0
    return abs(math.degrees(math.asin(min(1.0, abs(dy) / distance))))


def _vertical_angle_3d(a: _Point, b: _Point) -> float | None:
    if a.world is None or b.world is None:
        return None
    dx, dy, dz = (left - right for left, right in zip(a.world, b.world))
    distance = math.sqrt(dx * dx + dy * dy + dz * dz)
    if distance < 1e-6:
        return 0.0
    return math.degrees(math.acos(min(1.0, abs(dy) / distance)))


def _horizontal_angle_3d(a: _Point, b: _Point) -> float | None:
    if a.world is None or b.world is None:
        return None
    dx, dy, dz = (left - right for left, right in zip(a.world, b.world))
    horizontal = math.hypot(dx, dz)
    if math.hypot(horizontal, dy) < 1e-6:
        return 0.0
    return math.degrees(math.atan2(abs(dy), horizontal))


class PostureScorer:
    """Weighted baseline-relative scoring ported from PositionDetect."""

    def __init__(self, baseline: CalibrationData | None = None) -> None:
        self.baseline = baseline

    def set_baseline(self, baseline: CalibrationData) -> None:
        self.baseline = baseline

    @staticmethod
    def _point(normalized: Any, world: Any | None) -> _Point:
        world_value = None
        if world is not None:
            world_value = (float(world.x), float(world.y), float(world.z))
        return _Point(float(normalized.x), float(normalized.y), float(normalized.z), world_value)

    def extract_angles(
        self,
        normalized_landmarks: Sequence[Any],
        world_landmarks: Sequence[Any] | None = None,
        image_aspect_ratio: float = 4 / 3,
    ) -> PostureAngles:
        if len(normalized_landmarks) <= max(POSTURE_LANDMARK_INDEXES):
            raise ValueError("Missing required pose landmarks")
        if not math.isfinite(image_aspect_ratio) or image_aspect_ratio <= 0:
            image_aspect_ratio = 4 / 3

        points: dict[int, _Point] = {}
        for index in POSTURE_LANDMARK_INDEXES:
            normalized = normalized_landmarks[index]
            world = (
                world_landmarks[index]
                if world_landmarks is not None and len(world_landmarks) > index
                else None
            )
            points[index] = self._point(normalized, world)

        mid_ear = _midpoint(points[7], points[8])
        mid_shoulder = _midpoint(points[11], points[12])
        mid_hip = _midpoint(points[23], points[24])
        return PostureAngles(
            head_angle=_vertical_angle_3d(mid_ear, mid_shoulder)
            if mid_ear.world is not None and mid_shoulder.world is not None
            else _vertical_angle_2d(mid_ear, mid_shoulder, image_aspect_ratio),
            spine_angle=_vertical_angle_3d(mid_shoulder, mid_hip)
            if mid_shoulder.world is not None and mid_hip.world is not None
            else _vertical_angle_2d(mid_shoulder, mid_hip, image_aspect_ratio),
            shoulder_angle=_horizontal_angle_3d(points[11], points[12])
            if points[11].world is not None and points[12].world is not None
            else _horizontal_angle_2d(points[11], points[12], image_aspect_ratio),
        )

    def score(self, angles: PostureAngles) -> int:
        baseline = self.baseline or CalibrationData(1.5, 1.0, 0.5, 0.0)

        def dimension(current: float, reference: float, penalty: float) -> float:
            return max(0.0, 100.0 - abs(current - reference) * penalty)

        value = (
            dimension(angles.head_angle, baseline.head_angle, PENALTY_COEFFICIENTS["head"])
            * SCORE_WEIGHTS["head"]
            + dimension(
                angles.spine_angle,
                baseline.spine_angle,
                PENALTY_COEFFICIENTS["spine"],
            )
            * SCORE_WEIGHTS["spine"]
            + dimension(
                angles.shoulder_angle,
                baseline.shoulder_angle,
                PENALTY_COEFFICIENTS["shoulder"],
            )
            * SCORE_WEIGHTS["shoulder"]
        )
        return max(0, min(100, round(value)))


class PostureEvaluationWindow:
    """Median filter over a three-second scoring window."""

    def __init__(
        self,
        window_seconds: float = 3.0,
        minimum_samples: int = 5,
        maximum_sample_gap_seconds: float = 1.2,
    ) -> None:
        self.window_seconds = window_seconds
        self.minimum_samples = minimum_samples
        self.maximum_sample_gap_seconds = maximum_sample_gap_seconds
        self.samples: list[PostureAngles] = []
        self.window_started_at: float | None = None
        self.last_sample_at: float | None = None

    def reset(self) -> None:
        self.samples.clear()
        self.window_started_at = None
        self.last_sample_at = None

    def add(self, angles: PostureAngles, timestamp: float) -> PostureAngles | None:
        if not math.isfinite(timestamp):
            return None
        if self.last_sample_at is not None and (
            timestamp <= self.last_sample_at
            or timestamp - self.last_sample_at > self.maximum_sample_gap_seconds
        ):
            self.reset()
        if self.window_started_at is None:
            self.window_started_at = timestamp
        self.last_sample_at = timestamp
        self.samples.append(angles)
        if timestamp - self.window_started_at < self.window_seconds:
            return None
        result = None
        if len(self.samples) >= self.minimum_samples:
            result = PostureAngles(
                statistics.median(sample.head_angle for sample in self.samples),
                statistics.median(sample.spine_angle for sample in self.samples),
                statistics.median(sample.shoulder_angle for sample in self.samples),
            )
        self.reset()
        return result


class PostureAlertGate:
    """Hysteresis plus duration/cooldown, matching PositionDetect semantics."""

    def __init__(
        self,
        enter_score: int = 50,
        exit_score: int = 60,
        duration_seconds: float = 5.0,
        cooldown_seconds: float = 300.0,
    ) -> None:
        self.enter_score = enter_score
        self.exit_score = max(enter_score, exit_score)
        self.duration_seconds = duration_seconds
        self.cooldown_seconds = cooldown_seconds
        self.slouching = False
        self.slouch_started_at: float | None = None
        self.last_alert_at = float("-inf")

    def reset(self) -> None:
        self.slouching = False
        self.slouch_started_at = None

    def update(self, score: int, now: float) -> bool:
        if not self.slouching and score < self.enter_score:
            self.slouching = True
            self.slouch_started_at = now
        elif self.slouching and score >= self.exit_score:
            self.reset()
            return False
        if not self.slouching:
            return False
        if self.slouch_started_at is None:
            self.slouch_started_at = now
        duration_passed = now - self.slouch_started_at >= self.duration_seconds
        cooldown_passed = now - self.last_alert_at >= self.cooldown_seconds
        if duration_passed and cooldown_passed:
            self.last_alert_at = now
            self.slouch_started_at = now
            return True
        return False


@dataclass(frozen=True, slots=True)
class PostureMonitorConfig:
    camera_index: int = 0
    sample_fps: float = 5.0
    frame_width: int = 640
    frame_height: int = 480
    calibration_samples: int = 15
    slouch_duration_seconds: float = 5.0
    cooldown_seconds: float = 300.0
    baseline: CalibrationData | None = None
    model_path: Path = DEFAULT_POSE_MODEL_PATH

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "PostureMonitorConfig":
        configured_model = str(value.get("posture_model_path", "")).strip()
        model_path = Path(configured_model).expanduser() if configured_model else DEFAULT_POSE_MODEL_PATH
        return cls(
            camera_index=max(0, int(value.get("posture_camera_index", 0))),
            sample_fps=max(2.0, min(10.0, float(value.get("posture_sample_fps", 5.0)))),
            frame_width=max(320, int(value.get("posture_frame_width", 640))),
            frame_height=max(240, int(value.get("posture_frame_height", 480))),
            calibration_samples=max(10, min(60, int(value.get("posture_calibration_samples", 15)))),
            slouch_duration_seconds=max(
                2.0, min(60.0, float(value.get("posture_slouch_threshold_sec", 5.0)))
            ),
            cooldown_seconds=max(
                30.0, min(3600.0, float(value.get("posture_cooldown_min", 5.0)) * 60.0)
            ),
            baseline=CalibrationData.from_mapping(value.get("posture_baseline")),
            model_path=model_path,
        )


@dataclass(frozen=True, slots=True)
class PostureSnapshot:
    camera_index: int
    person_detected: bool
    calibrated: bool
    posture_state: str
    score: int | None
    angles: PostureAngles | None
    confidence: float
    alert_triggered: bool = False
    observed_at: str = ""
    calibration_sample_count: int = 0
    calibration_sample_target: int = 0
    quality_hint: str = ""

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "source": "positiondetect_local",
            "camera_index": self.camera_index,
            "person_detected": self.person_detected,
            "calibrated": self.calibrated,
            "posture_state": self.posture_state,
            "score": self.score,
            "evaluation_window_sec": 3.0,
            "alert_triggered": self.alert_triggered,
            "signal_quality": (
                "high" if self.confidence >= 0.75 else "medium" if self.confidence >= 0.45 else "low"
            ),
            "confidence": round(self.confidence, 3),
            "quality_hint": self.quality_hint,
            "last_update_time": self.observed_at,
            "frame_retained": False,
            "diagnostic_allowed": False,
            "medical_claim_allowed": False,
        }
        if self.angles is not None:
            payload.update(self.angles.to_payload())
        else:
            payload.update(
                {"head_angle_deg": None, "spine_angle_deg": None, "shoulder_angle_deg": None}
            )
        return payload


def _camera_backend(cv2: Any) -> int:
    return cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY


def discover_cameras(max_devices: int = 6) -> list[int]:
    try:
        import cv2
    except ModuleNotFoundError as exc:
        raise RuntimeError("坐姿依赖尚未安装，请先运行 scripts/install_posture.ps1。") from exc
    found: list[int] = []
    for index in range(max(1, int(max_devices))):
        capture = cv2.VideoCapture(index, _camera_backend(cv2))
        try:
            if not capture.isOpened():
                continue
            ok, frame = capture.read()
            if ok and frame is not None and frame.size:
                found.append(index)
        finally:
            capture.release()
    return found


class CameraPostureWorker:
    """Run MediaPipe Pose Landmarker outside the Tk main thread."""

    def __init__(
        self,
        config: PostureMonitorConfig,
        event_queue: queue.Queue[tuple[str, Any]],
    ) -> None:
        self.config = config
        self.event_queue = event_queue
        self._stop_event = threading.Event()
        self._recalibrate_event = threading.Event()
        self._preview_enabled = threading.Event()
        self._thread: threading.Thread | None = None
        self._capture: Any = None
        self._preview_png: bytes | None = None
        self._preview_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="healthdesk-posture", daemon=True
        )
        self._thread.start()

    def stop(self, timeout: float = 2.5) -> None:
        self._stop_event.set()
        capture = self._capture
        if capture is not None:
            try:
                capture.release()
            except Exception:
                pass
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=max(0.0, timeout))

    def request_recalibration(self) -> None:
        self._recalibrate_event.set()

    def set_preview_enabled(self, enabled: bool) -> None:
        if enabled:
            self._preview_enabled.set()
        else:
            self._preview_enabled.clear()
            with self._preview_lock:
                self._preview_png = None

    def latest_preview_png(self) -> bytes | None:
        with self._preview_lock:
            return self._preview_png

    def _emit(self, kind: str, payload: Any = None) -> None:
        self.event_queue.put((kind, payload))

    @staticmethod
    def _median_calibration(samples: Sequence[PostureAngles]) -> CalibrationData:
        return CalibrationData(
            statistics.median(sample.head_angle for sample in samples),
            statistics.median(sample.spine_angle for sample in samples),
            statistics.median(sample.shoulder_angle for sample in samples),
            time.time(),
        )

    @staticmethod
    def _draw_preview(cv2: Any, frame: Any, landmarks: Sequence[Any] | None, snapshot: PostureSnapshot) -> bytes | None:
        preview = frame.copy()
        if landmarks:
            height, width = preview.shape[:2]
            connections = ((7, 11), (8, 12), (11, 12), (11, 23), (12, 24), (23, 24))
            for left, right in connections:
                a, b = landmarks[left], landmarks[right]
                cv2.line(
                    preview,
                    (int(a.x * width), int(a.y * height)),
                    (int(b.x * width), int(b.y * height)),
                    (14, 165, 233),
                    2,
                )
            for index in POSTURE_LANDMARK_INDEXES:
                point = landmarks[index]
                cv2.circle(preview, (int(point.x * width), int(point.y * height)), 4, (34, 197, 94), -1)
        label = (
            f"CALIBRATING {snapshot.calibration_sample_count}/{snapshot.calibration_sample_target}"
            if not snapshot.calibrated
            else f"POSTURE {snapshot.score if snapshot.score is not None else '--'}"
        )
        cv2.putText(preview, label, (18, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255), 2)
        ok, encoded = cv2.imencode(".png", preview)
        return bytes(encoded) if ok else None

    def _run(self) -> None:
        capture = None
        landmarker = None
        try:
            try:
                import cv2
                import mediapipe as mp
            except ModuleNotFoundError as exc:
                raise RuntimeError("坐姿依赖尚未安装，请先运行 scripts/install_posture.ps1。") from exc
            if not self.config.model_path.exists():
                raise RuntimeError(
                    "缺少 pose_landmarker_lite.task，请先运行 scripts/install_posture.ps1。"
                )
            capture = cv2.VideoCapture(self.config.camera_index, _camera_backend(cv2))
            self._capture = capture
            if not capture.isOpened():
                raise RuntimeError(f"无法打开摄像头 {self.config.camera_index}。")
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.config.frame_width)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.config.frame_height)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)

            options = mp.tasks.vision.PoseLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(model_asset_path=str(self.config.model_path)),
                running_mode=mp.tasks.vision.RunningMode.VIDEO,
                num_poses=1,
                min_pose_detection_confidence=0.5,
                min_pose_presence_confidence=0.5,
                min_tracking_confidence=0.5,
            )
            landmarker = mp.tasks.vision.PoseLandmarker.create_from_options(options)
            scorer = PostureScorer(self.config.baseline)
            evaluation = PostureEvaluationWindow()
            alert_gate = PostureAlertGate(
                duration_seconds=self.config.slouch_duration_seconds,
                cooldown_seconds=self.config.cooldown_seconds,
            )
            calibration_samples: list[PostureAngles] = []
            started_at = time.monotonic()
            last_timestamp_ms = -1
            last_no_pose_emit = 0.0
            last_usable_pose_at: float | None = None
            latest_snapshot = PostureSnapshot(
                self.config.camera_index,
                False,
                scorer.baseline is not None,
                "unknown",
                None,
                None,
                0.0,
                observed_at=datetime.now(timezone.utc).isoformat(),
                calibration_sample_target=self.config.calibration_samples,
            )
            self._emit(
                "started",
                "摄像头已启动。请自然正坐完成个人基线校准。"
                if scorer.baseline is None
                else "摄像头已启动，已加载个人正坐姿基线。",
            )

            while not self._stop_event.is_set():
                loop_started = time.monotonic()
                ok, frame = capture.read()
                if not ok or frame is None or not frame.size:
                    if self._stop_event.is_set():
                        break
                    raise RuntimeError("摄像头读取失败或已断开。")
                if self._recalibrate_event.is_set():
                    self._recalibrate_event.clear()
                    scorer.baseline = None
                    calibration_samples.clear()
                    evaluation.reset()
                    alert_gate.reset()
                    self._emit("calibrating", "请保持自然正坐约 3 秒。")

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                timestamp_ms = max(last_timestamp_ms + 1, int((loop_started - started_at) * 1000))
                last_timestamp_ms = timestamp_ms
                result = landmarker.detect_for_video(mp_image, timestamp_ms)
                landmarks = result.pose_landmarks[0] if result.pose_landmarks else None
                world = result.pose_world_landmarks[0] if result.pose_world_landmarks else None
                landmark_quality = evaluate_landmark_quality(landmarks)

                if landmarks is None or not landmark_quality.usable:
                    # A webcam commonly loses one landmark for a frame or two.
                    # Keep the active three-second window during brief dropouts;
                    # PostureEvaluationWindow resets itself when the usable-sample
                    # gap exceeds its continuity limit.
                    if (
                        last_usable_pose_at is None
                        or loop_started - last_usable_pose_at
                        > evaluation.maximum_sample_gap_seconds
                    ):
                        evaluation.reset()
                        alert_gate.reset()
                    if loop_started - last_no_pose_emit >= 1.0:
                        latest_snapshot = PostureSnapshot(
                            self.config.camera_index,
                            landmarks is not None,
                            scorer.baseline is not None,
                            "no_pose" if scorer.baseline is not None else "calibrating",
                            None,
                            None,
                            landmark_quality.confidence,
                            observed_at=datetime.now(timezone.utc).isoformat(),
                            calibration_sample_count=len(calibration_samples),
                            calibration_sample_target=self.config.calibration_samples,
                            quality_hint=landmark_quality.hint,
                        )
                        self._emit("snapshot", latest_snapshot)
                        last_no_pose_emit = loop_started
                else:
                    last_usable_pose_at = loop_started
                    quality = landmark_quality.confidence
                    angles = scorer.extract_angles(
                        landmarks,
                        world,
                        frame.shape[1] / max(1, frame.shape[0]),
                    )
                    if scorer.baseline is None:
                        calibration_samples.append(angles)
                        latest_snapshot = PostureSnapshot(
                            self.config.camera_index,
                            True,
                            False,
                            "calibrating",
                            None,
                            angles,
                            quality,
                            observed_at=datetime.now(timezone.utc).isoformat(),
                            calibration_sample_count=len(calibration_samples),
                            calibration_sample_target=self.config.calibration_samples,
                            quality_hint=landmark_quality.hint,
                        )
                        self._emit("snapshot", latest_snapshot)
                        if len(calibration_samples) >= self.config.calibration_samples:
                            baseline = self._median_calibration(calibration_samples)
                            scorer.set_baseline(baseline)
                            calibration_samples.clear()
                            self._emit("calibrated", baseline)
                            baseline_angles = PostureAngles(
                                baseline.head_angle,
                                baseline.spine_angle,
                                baseline.shoulder_angle,
                            )
                            latest_snapshot = PostureSnapshot(
                                self.config.camera_index,
                                True,
                                True,
                                "good",
                                100,
                                baseline_angles,
                                quality,
                                observed_at=datetime.now(timezone.utc).isoformat(),
                                calibration_sample_count=self.config.calibration_samples,
                                calibration_sample_target=self.config.calibration_samples,
                                quality_hint=landmark_quality.hint,
                            )
                            self._emit("snapshot", latest_snapshot)
                    else:
                        evaluated = evaluation.add(angles, loop_started)
                        if evaluated is not None:
                            score = scorer.score(evaluated)
                            alert = alert_gate.update(score, loop_started)
                            if alert_gate.slouching:
                                state = "bad"
                            elif score < 70:
                                state = "attention"
                            else:
                                state = "good"
                            latest_snapshot = PostureSnapshot(
                                self.config.camera_index,
                                True,
                                True,
                                state,
                                score,
                                evaluated,
                                quality,
                                alert,
                                datetime.now(timezone.utc).isoformat(),
                                self.config.calibration_samples,
                                self.config.calibration_samples,
                                landmark_quality.hint,
                            )
                            self._emit("snapshot", latest_snapshot)
                            if alert:
                                self._emit("alert", latest_snapshot)

                if self._preview_enabled.is_set():
                    png = self._draw_preview(cv2, frame, landmarks, latest_snapshot)
                    with self._preview_lock:
                        self._preview_png = png

                elapsed = time.monotonic() - loop_started
                self._stop_event.wait(max(0.0, 1.0 / self.config.sample_fps - elapsed))
        except Exception as exc:
            if not self._stop_event.is_set():
                self._emit("error", str(exc))
        finally:
            if capture is not None:
                capture.release()
            self._capture = None
            if landmarker is not None:
                try:
                    landmarker.close()
                except Exception:
                    pass
            self._emit("stopped")
