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
# HP 5MP/IR combinations can negotiate an unusable DXVA transform while still
# reporting that the Media Foundation capture opened. OpenCV documents this
# switch as the compatibility path for MSMF initialization.
os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")

SCORING_MODE = "upper_body_v2"
FACE_LANDMARK_INDEXES = (0, 2, 5)
SHOULDER_LANDMARK_INDEXES = (11, 12)
POSTURE_LANDMARK_INDEXES = (
    *FACE_LANDMARK_INDEXES,
    7,
    8,
    *SHOULDER_LANDMARK_INDEXES,
)
SCORE_WEIGHTS = {
    "neck_inclination": 0.42,
    "head_tilt": 0.18,
    "head_scale": 0.25,
    "shoulder_tilt": 0.15,
}
PENALTY_COEFFICIENTS = {
    "neck_inclination": 9.0,
    "head_tilt": 8.0,
    "head_scale": 250.0,
    "shoulder_tilt": 12.0,
}


@dataclass(frozen=True, slots=True)
class PostureAngles:
    """Upper-body features that remain observable in a laptop-camera crop."""

    neck_inclination: float
    head_tilt: float
    shoulder_tilt: float
    head_scale_ratio: float = 0.0

    # Compatibility aliases for callers created before upper_body_v2. They no
    # longer imply that a spine/hip segment was measured.
    @property
    def head_angle(self) -> float:
        return self.neck_inclination

    @property
    def spine_angle(self) -> float:
        return self.head_tilt

    @property
    def shoulder_angle(self) -> float:
        return self.shoulder_tilt

    def to_payload(self) -> dict[str, Any]:
        return {
            "scoring_mode": SCORING_MODE,
            "hip_landmarks_required": False,
            "neck_inclination_deg": round(self.neck_inclination, 3),
            "head_tilt_deg": round(self.head_tilt, 3),
            "shoulder_tilt_deg": round(self.shoulder_tilt, 3),
            "head_scale_ratio": round(self.head_scale_ratio, 4),
            # Retain safe legacy fields for older Agent databases/clients.
            "head_angle_deg": round(self.neck_inclination, 3),
            "spine_angle_deg": None,
            "shoulder_angle_deg": round(self.shoulder_tilt, 3),
        }


@dataclass(frozen=True, slots=True)
class CalibrationData:
    neck_inclination: float
    head_tilt: float
    shoulder_tilt: float
    recorded_at: float
    head_scale_ratio: float = 0.0
    mode: str = SCORING_MODE

    @property
    def head_angle(self) -> float:
        return self.neck_inclination

    @property
    def spine_angle(self) -> float:
        return self.head_tilt

    @property
    def shoulder_angle(self) -> float:
        return self.shoulder_tilt

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any] | None) -> "CalibrationData | None":
        if not value:
            return None
        # Old baselines measured shoulder-to-hip torso inclination and cannot
        # be mixed with the new upper-body feature meanings. Force one clean
        # recalibration after upgrading.
        if value.get("mode") != SCORING_MODE:
            return None
        try:
            return cls(
                neck_inclination=float(value["neck_inclination"]),
                head_tilt=float(value["head_tilt"]),
                shoulder_tilt=float(value["shoulder_tilt"]),
                recorded_at=float(value.get("recorded_at", time.time())),
                head_scale_ratio=float(value["head_scale_ratio"]),
                mode=SCORING_MODE,
            )
        except (KeyError, TypeError, ValueError):
            return None

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class LandmarkQuality:
    """Group-aware landmark quality used by the posture capture gate.

    MediaPipe can assign one partially occluded landmark a low visibility even
    when the corresponding body region remains stable. Treating the minimum of
    every body point as the whole-frame confidence made laptop-camera crops look
    as if no person was present. The upper-body gate requires only a stable face
    and shoulder region; hip visibility is deliberately irrelevant.
    """

    confidence: float
    usable: bool
    hint: str


def evaluate_landmark_quality(landmarks: Sequence[Any] | None) -> LandmarkQuality:
    if landmarks is None or len(landmarks) <= max(POSTURE_LANDMARK_INDEXES):
        return LandmarkQuality(0.0, False, "未检测到人体，请保持上半身在画面中央。")

    def group(indexes: tuple[int, ...]) -> float:
        values = [
            max(
                0.0,
                min(1.0, float(getattr(landmarks[index], "visibility", 0.0) or 0.0)),
            )
            for index in indexes
        ]
        # A seated front view often hides one ear or shoulder behind hair or
        # clothing. MediaPipe still estimates both coordinates,
        # so use the better observed side for the capture gate instead of letting
        # one low-visibility landmark reject the complete frame.
        return max(values)

    face = group(FACE_LANDMARK_INDEXES)
    shoulders = group(SHOULDER_LANDMARK_INDEXES)
    confidence = max(0.0, min(1.0, face * 0.45 + shoulders * 0.55))
    usable = face >= 0.35 and shoulders >= 0.42 and confidence >= 0.40
    if face < 0.35:
        hint = "头部关键点不稳定，请正对摄像头并让眼睛、鼻子保持入镜。"
    elif shoulders < 0.42:
        hint = "肩膀关键点不稳定，请让双肩完整进入画面。"
    elif confidence < 0.40:
        hint = "关键点仍在稳定，请保持自然正坐。"
    else:
        hint = "头部和双肩关键点稳定，无需髋部入镜。"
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


def _centroid(points: Sequence[_Point]) -> _Point:
    count = max(1, len(points))
    return _Point(
        sum(point.x for point in points) / count,
        sum(point.y for point in points) / count,
        sum(point.z for point in points) / count,
    )


def _distance_2d(a: _Point, b: _Point, aspect_ratio: float) -> float:
    return math.hypot((a.x - b.x) * aspect_ratio, a.y - b.y)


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
    """Personal-baseline upper-body scoring for a normal laptop camera crop."""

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

        eye_center = _midpoint(points[2], points[5])
        face_anchor = _centroid((points[0], eye_center))
        mid_shoulder = _midpoint(points[11], points[12])
        shoulder_width = _distance_2d(points[11], points[12], image_aspect_ratio)
        if shoulder_width < 1e-5:
            raise ValueError("Shoulder landmarks are too close for posture scoring")
        eye_width = _distance_2d(points[2], points[5], image_aspect_ratio)
        return PostureAngles(
            neck_inclination=_vertical_angle_2d(
                face_anchor, mid_shoulder, image_aspect_ratio
            ),
            head_tilt=_horizontal_angle_2d(
                points[2], points[5], image_aspect_ratio
            ),
            shoulder_tilt=_horizontal_angle_2d(
                points[11], points[12], image_aspect_ratio
            ),
            head_scale_ratio=eye_width / shoulder_width,
        )

    def score(self, angles: PostureAngles) -> int:
        baseline = self.baseline or CalibrationData(1.5, 1.0, 0.5, 0.0, 0.25)

        def dimension(current: float, reference: float, penalty: float) -> float:
            return max(0.0, 100.0 - abs(current - reference) * penalty)

        # A larger face/shoulder ratio than the user's upright baseline is a
        # useful monocular cue for the head moving toward the laptop camera.
        # A small dead zone prevents normal landmark jitter from being penalized.
        forward_head_difference = max(
            0.0, angles.head_scale_ratio - baseline.head_scale_ratio - 0.03
        )
        forward_head_score = max(
            0.0,
            100.0 - forward_head_difference * PENALTY_COEFFICIENTS["head_scale"],
        )
        value = (
            dimension(
                angles.neck_inclination,
                baseline.neck_inclination,
                PENALTY_COEFFICIENTS["neck_inclination"],
            )
            * SCORE_WEIGHTS["neck_inclination"]
            + dimension(
                angles.head_tilt,
                baseline.head_tilt,
                PENALTY_COEFFICIENTS["head_tilt"],
            )
            * SCORE_WEIGHTS["head_tilt"]
            + forward_head_score * SCORE_WEIGHTS["head_scale"]
            + dimension(
                angles.shoulder_tilt,
                baseline.shoulder_tilt,
                PENALTY_COEFFICIENTS["shoulder_tilt"],
            )
            * SCORE_WEIGHTS["shoulder_tilt"]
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
                statistics.median(sample.neck_inclination for sample in self.samples),
                statistics.median(sample.head_tilt for sample in self.samples),
                statistics.median(sample.shoulder_tilt for sample in self.samples),
                statistics.median(sample.head_scale_ratio for sample in self.samples),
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
    camera_backend: str = "auto"
    camera_auto_fallback: bool = True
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
        camera_backend = str(value.get("posture_camera_backend", "auto")).strip().lower()
        if camera_backend not in {"auto", "msmf", "dshow", "any"}:
            camera_backend = "auto"
        return cls(
            camera_index=max(0, int(value.get("posture_camera_index", 0))),
            camera_backend=camera_backend,
            camera_auto_fallback=bool(value.get("posture_camera_auto_fallback", True)),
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
                {
                    "scoring_mode": SCORING_MODE,
                    "hip_landmarks_required": False,
                    "neck_inclination_deg": None,
                    "head_tilt_deg": None,
                    "shoulder_tilt_deg": None,
                    "head_scale_ratio": None,
                    "head_angle_deg": None,
                    "spine_angle_deg": None,
                    "shoulder_angle_deg": None,
                }
            )
        return payload


@dataclass(frozen=True, slots=True)
class CameraFrameQuality:
    """Cheap validation that prevents an opened-but-black camera from running."""

    usable: bool
    mean_luma: float
    contrast: float
    hint: str


@dataclass(frozen=True, slots=True)
class CameraSelection:
    index: int
    backend_id: int
    backend_name: str
    frame_width: int
    frame_height: int


def analyze_camera_frame(cv2: Any, frame: Any) -> CameraFrameQuality:
    if frame is None or not getattr(frame, "size", 0):
        return CameraFrameQuality(False, 0.0, 0.0, "摄像头没有返回图像帧")
    try:
        if len(frame.shape) == 2:
            gray = frame
        elif frame.shape[2] == 4:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
        else:
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        mean, stddev = cv2.meanStdDev(gray)
        mean_luma = float(mean[0][0])
        contrast = float(stddev[0][0])
    except (AttributeError, IndexError, TypeError, ValueError):
        return CameraFrameQuality(False, 0.0, 0.0, "摄像头返回了无法解析的帧格式")
    if mean_luma < 3.0:
        hint = "摄像头只返回黑帧"
        usable = False
    elif contrast < 1.0:
        hint = "摄像头画面为近似纯色帧"
        usable = False
    else:
        hint = "摄像头画面有效"
        usable = True
    return CameraFrameQuality(usable, mean_luma, contrast, hint)


def _camera_backend_candidates(cv2: Any, configured: str) -> list[tuple[int, str]]:
    if os.name != "nt":
        return [(cv2.CAP_ANY, "AUTO")]
    choices = {
        "msmf": (cv2.CAP_MSMF, "MSMF"),
        "dshow": (cv2.CAP_DSHOW, "DirectShow"),
        "any": (cv2.CAP_ANY, "AUTO"),
    }
    if configured in choices:
        return [choices[configured]]
    # Media Foundation is the native Windows 11 path. DirectShow remains a
    # compatibility fallback for older/USB webcams.
    return [choices["msmf"], choices["dshow"]]


def _camera_index_candidates(preferred: int, auto_fallback: bool, max_devices: int = 4) -> list[int]:
    indexes = [max(0, int(preferred))]
    if auto_fallback:
        indexes.extend(index for index in range(max(1, max_devices)) if index != preferred)
    return indexes


def _configure_capture(cv2: Any, capture: Any, width: int, height: int) -> None:
    capture.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    capture.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)


def _open_usable_camera(
    cv2: Any,
    preferred_index: int,
    configured_backend: str,
    auto_fallback: bool,
    width: int,
    height: int,
) -> tuple[Any, Any, CameraSelection]:
    """Open a camera only after it has produced a visually usable frame.

    Windows Hello laptops may enumerate an infrared camera before the RGB
    camera, and a backend may report success while returning black frames. We
    therefore validate warm-up frames and try the alternate backend/index.
    """

    attempts: list[str] = []
    for index in _camera_index_candidates(preferred_index, auto_fallback):
        for backend_id, backend_name in _camera_backend_candidates(cv2, configured_backend):
            capture = cv2.VideoCapture(index, backend_id)
            if not capture.isOpened():
                attempts.append(f"{index}/{backend_name}: 无法打开")
                capture.release()
                continue
            _configure_capture(cv2, capture, width, height)
            best_quality = CameraFrameQuality(False, 0.0, 0.0, "未返回帧")
            selected_frame = None
            usable_streak = 0
            # Several Windows drivers initially return black frames while the
            # LED is already on. Give exposure/format negotiation time to settle.
            for _ in range(24):
                ok, frame = capture.read()
                if ok:
                    quality = analyze_camera_frame(cv2, frame)
                    if quality.mean_luma + quality.contrast > best_quality.mean_luma + best_quality.contrast:
                        best_quality = quality
                    if quality.usable:
                        usable_streak += 1
                        selected_frame = frame
                        if usable_streak >= 3:
                            break
                    else:
                        usable_streak = 0
                        selected_frame = None
                time.sleep(0.03)
            if selected_frame is not None:
                actual_width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH) or selected_frame.shape[1])
                actual_height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT) or selected_frame.shape[0])
                return capture, selected_frame, CameraSelection(
                    index, backend_id, backend_name, actual_width, actual_height
                )
            attempts.append(
                f"{index}/{backend_name}: {best_quality.hint} "
                f"(亮度 {best_quality.mean_luma:.1f}, 对比度 {best_quality.contrast:.1f})"
            )
            capture.release()
    detail = "；".join(attempts[-8:]) or "没有可用候选设备"
    raise RuntimeError(
        "摄像头已响应，但没有获得有效彩色画面。程序已尝试 Windows MSMF/DirectShow "
        f"及备用摄像头索引。详情：{detail}。请关闭会议软件并检查 Windows 摄像头隐私权限。"
    )


def discover_cameras(max_devices: int = 6) -> list[int]:
    try:
        import cv2
    except ModuleNotFoundError as exc:
        raise RuntimeError("坐姿依赖尚未安装，请先运行 scripts/install_posture.ps1。") from exc
    found: list[int] = []
    for index in range(max(1, int(max_devices))):
        capture = None
        try:
            capture, _, _ = _open_usable_camera(
                cv2, index, "auto", False, 640, 480
            )
            found.append(index)
        except RuntimeError:
            continue
        finally:
            if capture is not None:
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
        self._camera_description = ""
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

    @property
    def camera_description(self) -> str:
        return self._camera_description

    def _emit(self, kind: str, payload: Any = None) -> None:
        self.event_queue.put((kind, payload))

    @staticmethod
    def _median_calibration(samples: Sequence[PostureAngles]) -> CalibrationData:
        return CalibrationData(
            statistics.median(sample.neck_inclination for sample in samples),
            statistics.median(sample.head_tilt for sample in samples),
            statistics.median(sample.shoulder_tilt for sample in samples),
            time.time(),
            statistics.median(sample.head_scale_ratio for sample in samples),
        )

    @staticmethod
    def _draw_preview(cv2: Any, frame: Any, landmarks: Sequence[Any] | None, snapshot: PostureSnapshot) -> bytes | None:
        preview = frame.copy()
        if landmarks:
            height, width = preview.shape[:2]
            connections = (
                (2, 5),
                (0, 2),
                (0, 5),
                (7, 11),
                (8, 12),
                (11, 12),
                (0, 11),
                (0, 12),
            )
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
            capture, first_frame, camera_selection = _open_usable_camera(
                cv2,
                self.config.camera_index,
                self.config.camera_backend,
                self.config.camera_auto_fallback,
                self.config.frame_width,
                self.config.frame_height,
            )
            self._capture = capture
            active_camera_index = camera_selection.index
            self._camera_description = (
                f"设备 {active_camera_index} · {camera_selection.backend_name} · "
                f"{camera_selection.frame_width}×{camera_selection.frame_height}"
            )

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
                active_camera_index,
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
                (
                    f"摄像头 {active_camera_index} 已启动（{camera_selection.backend_name}，"
                    f"{camera_selection.frame_width}×{camera_selection.frame_height}）。"
                    "请自然正坐完成个人基线校准。"
                )
                if scorer.baseline is None
                else (
                    f"摄像头 {active_camera_index} 已启动（{camera_selection.backend_name}，"
                    f"{camera_selection.frame_width}×{camera_selection.frame_height}），"
                    "已加载个人正坐姿基线。"
                ),
            )

            pending_frame = first_frame
            invalid_frame_count = 0
            while not self._stop_event.is_set():
                loop_started = time.monotonic()
                if pending_frame is not None:
                    ok, frame = True, pending_frame
                    pending_frame = None
                else:
                    ok, frame = capture.read()
                frame_quality = analyze_camera_frame(cv2, frame if ok else None)
                if not ok or not frame_quality.usable:
                    if self._stop_event.is_set():
                        break
                    invalid_frame_count += 1
                    if invalid_frame_count == 1:
                        with self._preview_lock:
                            self._preview_png = None
                        self._emit(
                            "camera_status",
                            f"摄像头画面暂时无效：{frame_quality.hint}，正在自动恢复…",
                        )
                    if invalid_frame_count >= max(5, round(self.config.sample_fps * 2)):
                        capture.release()
                        self._capture = None
                        self._emit(
                            "camera_status",
                            "连续收到空帧/黑帧，正在切换 Windows 摄像头后端或备用摄像头…",
                        )
                        capture, pending_frame, camera_selection = _open_usable_camera(
                            cv2,
                            self.config.camera_index,
                            self.config.camera_backend,
                            self.config.camera_auto_fallback,
                            self.config.frame_width,
                            self.config.frame_height,
                        )
                        self._capture = capture
                        active_camera_index = camera_selection.index
                        self._camera_description = (
                            f"设备 {active_camera_index} · {camera_selection.backend_name} · "
                            f"{camera_selection.frame_width}×{camera_selection.frame_height}"
                        )
                        invalid_frame_count = 0
                        self._emit(
                            "camera_status",
                            f"摄像头画面已恢复：设备 {active_camera_index} · "
                            f"{camera_selection.backend_name} · "
                            f"{camera_selection.frame_width}×{camera_selection.frame_height}",
                        )
                    self._stop_event.wait(0.08)
                    continue
                invalid_frame_count = 0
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
                            active_camera_index,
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
                            active_camera_index,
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
                                baseline.neck_inclination,
                                baseline.head_tilt,
                                baseline.shoulder_tilt,
                                baseline.head_scale_ratio,
                            )
                            latest_snapshot = PostureSnapshot(
                                active_camera_index,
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
                                active_camera_index,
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
