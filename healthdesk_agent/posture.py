"""Local posture assessment adapted from Alan-LJ/PositionDetect.

Pose and face/iris landmarks are derived from one in-memory camera frame. Only
compact scores, distance and quality metadata are sent to HealthDesk Agent;
the default worker only uses frames in memory. An opt-in research callback can
consume the original frame when a new post-calibration observation is emitted.
"""

from __future__ import annotations

import math
import os
import queue
import statistics
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

if __package__:
    from .face_range import DistanceEstimate, FaceRangeCalibration, ScreenGeometry, iris_agreement, observe_face_geometry
else:
    from face_range import DistanceEstimate, FaceRangeCalibration, ScreenGeometry, iris_agreement, observe_face_geometry


APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
DEFAULT_POSE_MODEL_PATH = APP_DIR / "models" / "pose_landmarker_lite.task"
DEFAULT_FACE_MODEL_PATH = APP_DIR / "models" / "face_landmarker.task"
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

# MediaPipe Face Landmarker returns 478 landmarks.  The first point of each
# five-point iris group is the centre; the remaining four points outline the
# iris.  Measuring both outlines makes the monocular estimate less sensitive
# to eyelid occlusion and lets us reject a strongly turned head.
RIGHT_IRIS_BOUNDARY_INDEXES = (469, 470, 471, 472)
LEFT_IRIS_BOUNDARY_INDEXES = (474, 475, 476, 477)
FACE_DISTANCE_LANDMARK_COUNT = 478


@dataclass(frozen=True, slots=True)
class ScreenDistanceCalibration:
    """One-point personal calibration for an unchanged laptop camera setup."""

    reference_distance_cm: float
    iris_diameter_px: float
    frame_width: int
    frame_height: int
    recorded_at: float

    @classmethod
    def from_mapping(
        cls, value: Mapping[str, Any] | None
    ) -> "ScreenDistanceCalibration | None":
        if not value:
            return None
        try:
            calibration = cls(
                reference_distance_cm=float(value["reference_distance_cm"]),
                iris_diameter_px=float(value["iris_diameter_px"]),
                frame_width=int(value["frame_width"]),
                frame_height=int(value["frame_height"]),
                recorded_at=float(value.get("recorded_at", time.time())),
            )
        except (KeyError, TypeError, ValueError):
            return None
        if (
            not 20.0 <= calibration.reference_distance_cm <= 200.0
            or calibration.iris_diameter_px <= 1.0
            or calibration.frame_width < 1
            or calibration.frame_height < 1
        ):
            return None
        return calibration


@dataclass(frozen=True, slots=True)
class HeadPoseAngles:
    yaw_deg: float
    pitch_deg: float
    roll_deg: float


@dataclass(frozen=True, slots=True)
class FaceDistanceObservation:
    """Frame-local iris geometry after pose and binocular quality gates."""

    usable: bool
    iris_diameter_px: float | None
    left_iris_diameter_px: float | None
    right_iris_diameter_px: float | None
    binocular_difference_ratio: float | None
    head_pose: HeadPoseAngles | None
    confidence: float
    hint: str


@dataclass(frozen=True, slots=True)
class ScreenDistanceReading:
    distance_cm: float
    raw_distance_cm: float
    confidence: float
    sample_count: int
    too_close: bool
    method: str = "iris"
    iris_agrees: bool | None = None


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
    screen_distance: ScreenDistanceCalibration | None = None
    face_range: FaceRangeCalibration | None = None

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
            distance_calibration = ScreenDistanceCalibration.from_mapping(
                value.get("screen_distance")
            )
            return cls(
                neck_inclination=float(value["neck_inclination"]),
                head_tilt=float(value["head_tilt"]),
                shoulder_tilt=float(value["shoulder_tilt"]),
                recorded_at=float(value.get("recorded_at", time.time())),
                head_scale_ratio=float(value["head_scale_ratio"]),
                mode=SCORING_MODE,
                screen_distance=distance_calibration,
                face_range=FaceRangeCalibration.from_mapping(value.get("face_range")),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def to_mapping(self) -> dict[str, Any]:
        value = asdict(self)
        if self.face_range is None:
            value.pop("face_range")
        elif self.face_range.screen is None:
            value["face_range"].pop("screen")
        return value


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


def head_pose_from_matrix(matrix: Any) -> HeadPoseAngles | None:
    """Extract Euler angles from MediaPipe's canonical-face transform."""

    if matrix is None:
        return None
    try:
        values = matrix.tolist() if hasattr(matrix, "tolist") else matrix
        if len(values) == 16 and not isinstance(values[0], (list, tuple)):
            values = [values[index : index + 4] for index in range(0, 16, 4)]
        if len(values) < 3 or any(len(row) < 3 for row in values[:3]):
            return None
        r00, r01, r02 = (float(values[0][index]) for index in range(3))
        r10, r11, r12 = (float(values[1][index]) for index in range(3))
        r20, r21, r22 = (float(values[2][index]) for index in range(3))
    except (TypeError, ValueError, IndexError):
        return None
    if not all(
        math.isfinite(value)
        for value in (r00, r01, r02, r10, r11, r12, r20, r21, r22)
    ):
        return None
    # XYZ/Tait-Bryan decomposition.  Absolute limits are used by the quality
    # gate, so the MediaPipe camera-axis sign convention is not user-visible.
    pitch = math.degrees(math.atan2(r21, r22))
    yaw = math.degrees(math.atan2(-r20, math.hypot(r21, r22)))
    roll = math.degrees(math.atan2(r10, r00))
    return HeadPoseAngles(yaw, pitch, roll)


def _iris_diameter_px(
    landmarks: Sequence[Any], indexes: tuple[int, ...], width: int, height: int
) -> float:
    points = [
        (float(landmarks[index].x) * width, float(landmarks[index].y) * height)
        for index in indexes
    ]
    pair_distances = [
        math.hypot(left[0] - right[0], left[1] - right[1])
        for point_index, left in enumerate(points)
        for right in points[point_index + 1 :]
    ]
    # The four iris-boundary points form two diameters.  The largest two pair
    # distances are the horizontal/vertical axes; their mean is more stable
    # than relying on one index ordering or one partially occluded axis.
    return statistics.mean(sorted(pair_distances, reverse=True)[:2])


def evaluate_face_distance_observation(
    face_landmarks: Sequence[Any] | None,
    transformation_matrix: Any,
    frame_width: int,
    frame_height: int,
    *,
    max_yaw_deg: float = 20.0,
    max_pitch_deg: float = 18.0,
    max_roll_deg: float = 20.0,
    max_binocular_difference_ratio: float = 0.20,
) -> FaceDistanceObservation:
    """Measure iris geometry and reject frames unsuitable for distance use."""

    if (
        face_landmarks is None
        or len(face_landmarks) < FACE_DISTANCE_LANDMARK_COUNT
        or frame_width < 1
        or frame_height < 1
    ):
        return FaceDistanceObservation(
            False, None, None, None, None, None, 0.0, "未检测到双眼虹膜关键点。"
        )
    pose = head_pose_from_matrix(transformation_matrix)
    if pose is None:
        return FaceDistanceObservation(
            False, None, None, None, None, None, 0.0, "头部姿态暂不可用。"
        )
    try:
        right = _iris_diameter_px(
            face_landmarks, RIGHT_IRIS_BOUNDARY_INDEXES, frame_width, frame_height
        )
        left = _iris_diameter_px(
            face_landmarks, LEFT_IRIS_BOUNDARY_INDEXES, frame_width, frame_height
        )
    except (TypeError, ValueError, IndexError, AttributeError):
        return FaceDistanceObservation(
            False, None, None, None, None, pose, 0.0, "虹膜关键点几何无效。"
        )
    if not all(math.isfinite(value) and value >= 2.0 for value in (left, right)):
        return FaceDistanceObservation(
            False, None, left, right, None, pose, 0.0, "虹膜尺寸过小或不稳定。"
        )
    diameter = statistics.mean((left, right))
    difference = abs(left - right) / max(1e-6, diameter)
    pose_ratios = (
        abs(pose.yaw_deg) / max_yaw_deg,
        abs(pose.pitch_deg) / max_pitch_deg,
        abs(pose.roll_deg) / max_roll_deg,
    )
    pose_score = max(0.0, 1.0 - max(pose_ratios))
    binocular_score = max(
        0.0, 1.0 - difference / max_binocular_difference_ratio
    )
    confidence = max(0.0, min(1.0, binocular_score * 0.6 + pose_score * 0.4))
    if difference > max_binocular_difference_ratio:
        hint = "双眼虹膜测量差异较大，请正对屏幕。"
        usable = False
    elif max(pose_ratios) > 1.0:
        hint = "头部转动或俯仰过大，当前距离样本已忽略。"
        usable = False
    else:
        hint = "双眼虹膜和头部姿态稳定。"
        usable = confidence >= 0.40
    return FaceDistanceObservation(
        usable,
        diameter,
        left,
        right,
        difference,
        pose,
        confidence,
        hint,
    )


def iris_frame_estimate(calibration, observation, frame_width, frame_height):
    if calibration is None or not observation.usable or observation.iris_diameter_px is None:
        return None
    reference_aspect = calibration.frame_width / calibration.frame_height
    current_aspect = frame_width / max(1, frame_height)
    if abs(current_aspect - reference_aspect) / reference_aspect > 0.03:
        return None
    diameter = calibration.iris_diameter_px * frame_width / calibration.frame_width
    raw_distance = calibration.reference_distance_cm * diameter / observation.iris_diameter_px
    if not 15.0 <= raw_distance <= 200.0:
        return None
    return DistanceEstimate(raw_distance, observation.confidence, "iris")


class ScreenDistanceEstimator:
    """One-point iris ranging with quality gates and a short median window."""

    def __init__(
        self,
        calibration: ScreenDistanceCalibration | None,
        *,
        too_close_threshold_cm: float = 50.0,
        window_seconds: float = 1.6,
        minimum_samples: int = 3,
    ) -> None:
        self.calibration = calibration
        self.too_close_threshold_cm = too_close_threshold_cm
        self.window_seconds = window_seconds
        self.minimum_samples = minimum_samples
        self.samples: deque[tuple[float, float, float]] = deque()

    def set_calibration(self, calibration: ScreenDistanceCalibration | None) -> None:
        self.calibration = calibration
        self.samples.clear()

    def add(
        self,
        observation: FaceDistanceObservation,
        timestamp: float,
        frame_width: int,
        frame_height: int,
    ) -> ScreenDistanceReading | None:
        calibration = self.calibration
        if calibration is not None and observation.usable:
            reference_aspect = calibration.frame_width / calibration.frame_height
            current_aspect = frame_width / max(1, frame_height)
            if abs(current_aspect - reference_aspect) / reference_aspect > .03:
                self.samples.clear()
        estimate = iris_frame_estimate(calibration, observation, frame_width, frame_height)
        return self.add_estimate(estimate, timestamp) if estimate is not None else None

    def add_estimate(self, estimate: DistanceEstimate | None, timestamp: float, *, iris_agrees=None):
        if not math.isfinite(timestamp):
            return None
        while self.samples and timestamp - self.samples[0][0] > self.window_seconds:
            self.samples.popleft()
        if estimate is None:
            self.samples.clear()
            return None
        raw_distance = estimate.cm
        if self.samples:
            recent_median = statistics.median(sample[1] for sample in self.samples)
            jump_limit = max(15.0, recent_median * 0.35)
            if abs(raw_distance - recent_median) > jump_limit:
                return None
        self.samples.append((timestamp, raw_distance, estimate.quality))
        if len(self.samples) < self.minimum_samples:
            return None

        distances = [sample[1] for sample in self.samples]
        distance = statistics.median(distances)
        relative_mad = statistics.median(
            abs(value - distance) for value in distances
        ) / max(1.0, distance)
        temporal_score = max(0.0, 1.0 - relative_mad / 0.12)
        confidence = statistics.median(sample[2] for sample in self.samples)
        confidence = max(0.0, min(1.0, confidence * temporal_score))
        return ScreenDistanceReading(
            distance_cm=distance,
            raw_distance_cm=raw_distance,
            confidence=confidence,
            sample_count=len(self.samples),
            too_close=distance < self.too_close_threshold_cm,
            method=estimate.method,
            iris_agrees=iris_agrees,
        )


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
    face_model_path: Path = DEFAULT_FACE_MODEL_PATH
    screen_distance_reference_cm: float = 60.0
    screen_distance_attention_cm: float = 50.0
    face_geometry_ranging: bool = False
    screen_geometry: ScreenGeometry | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "PostureMonitorConfig":
        configured_model = str(value.get("posture_model_path", "")).strip()
        model_path = Path(configured_model).expanduser() if configured_model else DEFAULT_POSE_MODEL_PATH
        configured_face_model = str(value.get("face_landmarker_model_path", "")).strip()
        face_model_path = (
            Path(configured_face_model).expanduser()
            if configured_face_model
            else DEFAULT_FACE_MODEL_PATH
        )
        camera_backend = str(value.get("posture_camera_backend", "auto")).strip().lower()
        if camera_backend not in {"auto", "msmf", "dshow", "any"}:
            camera_backend = "auto"
        reference_distance = max(
            30.0,
            min(120.0, float(value.get("screen_distance_reference_cm", 60.0))),
        )
        baseline = CalibrationData.from_mapping(value.get("posture_baseline"))
        if (
            baseline is not None
            and baseline.screen_distance is not None
            and abs(
                baseline.screen_distance.reference_distance_cm - reference_distance
            )
            > 0.1
        ):
            baseline = CalibrationData(
                baseline.neck_inclination,
                baseline.head_tilt,
                baseline.shoulder_tilt,
                baseline.recorded_at,
                baseline.head_scale_ratio,
                baseline.mode,
                None,
            )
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
            baseline=baseline,
            model_path=model_path,
            face_model_path=face_model_path,
            screen_distance_reference_cm=reference_distance,
            screen_distance_attention_cm=max(
                25.0,
                min(100.0, float(value.get("screen_distance_attention_cm", 50.0))),
            ),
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
    face_observation: FaceDistanceObservation | None = None
    screen_distance: ScreenDistanceReading | None = None
    screen_distance_calibrated: bool = False
    screen_distance_attention_cm: float = 50.0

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
        observation = self.face_observation
        reading = self.screen_distance
        distance_confidence = reading.confidence if reading is not None else 0.0
        payload.update(
            {
                "screen_distance_cm": (
                    round(reading.distance_cm, 1) if reading is not None else None
                ),
                "screen_distance_raw_cm": (
                    round(reading.raw_distance_cm, 1) if reading is not None else None
                ),
                "screen_distance_calibrated": self.screen_distance_calibrated,
                "screen_distance_quality": (
                    "high"
                    if distance_confidence >= 0.75
                    else "medium"
                    if distance_confidence >= 0.45
                    else "low"
                    if observation is not None
                    else "unknown"
                ),
                "screen_distance_confidence": round(distance_confidence, 3),
                "screen_distance_sample_count": (
                    reading.sample_count if reading is not None else 0
                ),
                "screen_distance_attention_cm": round(
                    self.screen_distance_attention_cm, 1
                ),
                "screen_distance_too_close": (
                    reading.too_close if reading is not None else None
                ),
                "iris_diameter_px": (
                    round(observation.iris_diameter_px, 3)
                    if observation is not None
                    and observation.iris_diameter_px is not None
                    else None
                ),
                "binocular_difference_ratio": (
                    round(observation.binocular_difference_ratio, 4)
                    if observation is not None
                    and observation.binocular_difference_ratio is not None
                    else None
                ),
                "head_yaw_deg": (
                    round(observation.head_pose.yaw_deg, 2)
                    if observation is not None and observation.head_pose is not None
                    else None
                ),
                "head_pitch_deg": (
                    round(observation.head_pose.pitch_deg, 2)
                    if observation is not None and observation.head_pose is not None
                    else None
                ),
                "head_roll_deg": (
                    round(observation.head_pose.roll_deg, 2)
                    if observation is not None and observation.head_pose is not None
                    else None
                ),
                "screen_distance_hint": (
                    observation.hint if observation is not None else "等待有效的人脸测距观测。"
                ),
            }
        )
        if reading is not None and reading.method in ("face_geometry", "face_geometry_d3"):
            payload["screen_distance_method"] = reading.method
            if reading.method == "face_geometry":
                payload["screen_distance_iris_agrees"] = reading.iris_agrees
            else:
                payload["screen_distance_hint"] = "D3 · 四眼角中心到屏幕平面的垂距估计"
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
    """Run Pose and Face Landmarker on one camera stream off the Tk thread."""

    def __init__(
        self,
        config: PostureMonitorConfig,
        event_queue: queue.Queue[tuple[str, Any]],
        *,
        on_observation: Callable[[Any, PostureSnapshot, float], None] | None = None,
    ) -> None:
        self.config = config
        self.event_queue = event_queue
        self._on_observation = on_observation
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

    def _emit_observation(self, frame: Any, snapshot: PostureSnapshot, timestamp: float) -> None:
        """Publish a fresh result with its window-ending BGR frame and monotonic time."""
        self._emit("snapshot", snapshot)
        if self._on_observation is not None and snapshot.calibrated:
            self._on_observation(frame, snapshot, timestamp)

    @staticmethod
    def _median_calibration(
        samples: Sequence[PostureAngles],
        face_samples: Sequence[FaceDistanceObservation] = (),
        reference_distance_cm: float = 60.0,
        frame_width: int = 640,
        frame_height: int = 480,
        geometry_samples=(),
        screen_geometry: ScreenGeometry | None = None,
    ) -> CalibrationData:
        usable_diameters = [
            sample.iris_diameter_px
            for sample in face_samples
            if sample.usable and sample.iris_diameter_px is not None
        ]
        required_face_samples = max(5, math.ceil(len(samples) * 0.6))
        distance_calibration = None
        if screen_geometry is None and len(usable_diameters) >= required_face_samples:
            distance_calibration = ScreenDistanceCalibration(
                reference_distance_cm=reference_distance_cm,
                iris_diameter_px=statistics.median(usable_diameters),
                frame_width=frame_width,
                frame_height=frame_height,
                recorded_at=time.time(),
            )
        return CalibrationData(
            statistics.median(sample.neck_inclination for sample in samples),
            statistics.median(sample.head_tilt for sample in samples),
            statistics.median(sample.shoulder_tilt for sample in samples),
            time.time(),
            statistics.median(sample.head_scale_ratio for sample in samples),
            SCORING_MODE,
            distance_calibration,
            FaceRangeCalibration.fit(
                geometry_samples, reference_distance_cm, frame_width, frame_height,
                minimum_samples=required_face_samples, screen=screen_geometry,
            ),
        )

    @staticmethod
    def _draw_preview(
        cv2: Any,
        frame: Any,
        landmarks: Sequence[Any] | None,
        face_landmarks: Sequence[Any] | None,
        snapshot: PostureSnapshot,
    ) -> bytes | None:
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
        if face_landmarks and len(face_landmarks) >= FACE_DISTANCE_LANDMARK_COUNT:
            height, width = preview.shape[:2]
            for index in (*RIGHT_IRIS_BOUNDARY_INDEXES, *LEFT_IRIS_BOUNDARY_INDEXES):
                point = face_landmarks[index]
                cv2.circle(
                    preview,
                    (int(point.x * width), int(point.y * height)),
                    2,
                    (236, 72, 153),
                    -1,
                )
        label = (
            f"CALIBRATING {snapshot.calibration_sample_count}/{snapshot.calibration_sample_target}"
            if not snapshot.calibrated
            else f"POSTURE {snapshot.score if snapshot.score is not None else '--'}"
        )
        cv2.putText(preview, label, (18, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.75, (255, 255, 255), 2)
        if snapshot.screen_distance is not None:
            cv2.putText(
                preview,
                f"SCREEN {snapshot.screen_distance.distance_cm:.1f} cm",
                (18, 62),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.62,
                (255, 255, 255),
                2,
            )
        ok, encoded = cv2.imencode(".png", preview)
        return bytes(encoded) if ok else None

    def _run(self) -> None:
        capture = None
        landmarker = None
        face_landmarker = None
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
            if not self.config.face_model_path.exists():
                raise RuntimeError(
                    "缺少 face_landmarker.task，无法提取面部测距关键点。"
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
            face_options = mp.tasks.vision.FaceLandmarkerOptions(
                base_options=mp.tasks.BaseOptions(
                    model_asset_path=str(self.config.face_model_path)
                ),
                running_mode=mp.tasks.vision.RunningMode.VIDEO,
                num_faces=1,
                min_face_detection_confidence=0.5,
                min_face_presence_confidence=0.5,
                min_tracking_confidence=0.5,
                output_facial_transformation_matrixes=self.config.screen_geometry is None,
            )
            face_landmarker = mp.tasks.vision.FaceLandmarker.create_from_options(
                face_options
            )
            scorer = PostureScorer(self.config.baseline)
            distance_estimator = ScreenDistanceEstimator(
                scorer.baseline.screen_distance if scorer.baseline is not None else None,
                too_close_threshold_cm=self.config.screen_distance_attention_cm,
            )
            evaluation = PostureEvaluationWindow()
            alert_gate = PostureAlertGate(
                duration_seconds=self.config.slouch_duration_seconds,
                cooldown_seconds=self.config.cooldown_seconds,
            )
            calibration_samples: list[PostureAngles] = []
            face_calibration_samples: list[FaceDistanceObservation] = []
            geometry_samples = []
            use_geometry = self.config.face_geometry_ranging or self.config.screen_geometry is not None
            geometry_calibration = scorer.baseline.face_range if use_geometry and scorer.baseline else None
            screen = self.config.screen_geometry
            if geometry_calibration is not None and geometry_calibration.screen != screen:
                raise ValueError("屏幕几何参数与个人基线不一致，请重新校准。")
            if screen is not None and (not use_geometry or screen.camera_index != active_camera_index):
                raise ValueError("D3 需要使用标定时的摄像头和人脸几何测距。")
            distance_calibrated = bool(geometry_calibration if use_geometry else distance_estimator.calibration)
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
                screen_distance_calibrated=distance_calibrated,
                screen_distance_attention_cm=self.config.screen_distance_attention_cm,
            )
            self._emit(
                "started",
                (
                    f"摄像头 {active_camera_index} 已启动（{camera_selection.backend_name}，"
                    f"{camera_selection.frame_width}×{camera_selection.frame_height}）。"
                    "请正对屏幕自然正坐，并保持"
                    f" {self.config.screen_distance_reference_cm:g} cm 完成一次个人校准。"
                )
                if scorer.baseline is None
                else (
                    f"摄像头 {active_camera_index} 已启动（{camera_selection.backend_name}，"
                    f"{camera_selection.frame_width}×{camera_selection.frame_height}），"
                    "已加载个人正坐姿基线"
                    + (
                        ("和人脸几何距离基线。" if use_geometry else "和虹膜距离基线。")
                        if distance_calibrated
                        else "；离屏距离尚未校准，请点击重新校准。"
                    )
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
                        distance_estimator.samples.clear()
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
                    face_calibration_samples.clear()
                    geometry_samples.clear()
                    geometry_calibration = None
                    distance_calibrated = False
                    distance_estimator.set_calibration(None)
                    evaluation.reset()
                    alert_gate.reset()
                    self._emit(
                        "calibrating",
                        "请正对屏幕、自然正坐约 3 秒，并保持设置中的校准距离。",
                    )

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                timestamp_ms = max(last_timestamp_ms + 1, int((loop_started - started_at) * 1000))
                last_timestamp_ms = timestamp_ms
                result = landmarker.detect_for_video(mp_image, timestamp_ms)
                landmarks = result.pose_landmarks[0] if result.pose_landmarks else None
                world = result.pose_world_landmarks[0] if result.pose_world_landmarks else None
                landmark_quality = evaluate_landmark_quality(landmarks)
                face_result = face_landmarker.detect_for_video(mp_image, timestamp_ms)
                face_landmarks = (
                    face_result.face_landmarks[0]
                    if face_result.face_landmarks
                    else None
                )
                height, width = frame.shape[:2]
                face_observation = None
                if screen is None:
                    matrices = face_result.facial_transformation_matrixes
                    face_observation = evaluate_face_distance_observation(
                        face_landmarks, matrices[0] if matrices else None, width, height
                    )
                if screen is not None and active_camera_index != screen.camera_index:
                    raise ValueError("D3 采集设备已改变，请重新标定。")
                geometry = (observe_face_geometry(cv2, face_landmarks, width, height, screen=screen)
                            if use_geometry else None)
                if use_geometry:
                    primary = geometry_calibration.estimate(geometry) if geometry_calibration else None
                    # Never use or cross-check a camera-range estimate as screen-normal distance.
                    agreement = None
                    if screen is None:
                        iris = iris_frame_estimate(distance_estimator.calibration, face_observation, width, height)
                        agreement = iris_agreement(primary, iris)
                    screen_distance = distance_estimator.add_estimate(primary, loop_started, iris_agrees=agreement)
                else:
                    screen_distance = distance_estimator.add(face_observation, loop_started, width, height)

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
                            face_observation=face_observation,
                            screen_distance=screen_distance,
                            screen_distance_calibrated=distance_calibrated,
                            screen_distance_attention_cm=self.config.screen_distance_attention_cm,
                        )
                        self._emit_observation(frame, latest_snapshot, loop_started)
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
                        if face_observation is not None and face_observation.usable:
                            face_calibration_samples.append(face_observation)
                        if geometry is not None:
                            geometry_samples.append(geometry)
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
                            quality_hint=(
                                f"{landmark_quality.hint} "
                                + (face_observation.hint if face_observation else "保持参考垂距，正在采集 D3 基线。")
                            ),
                            face_observation=face_observation,
                            screen_distance=screen_distance,
                            screen_distance_calibrated=False,
                            screen_distance_attention_cm=self.config.screen_distance_attention_cm,
                        )
                        self._emit("snapshot", latest_snapshot)
                        if len(calibration_samples) >= self.config.calibration_samples:
                            baseline = self._median_calibration(
                                calibration_samples,
                                face_calibration_samples,
                                self.config.screen_distance_reference_cm,
                                frame.shape[1],
                                frame.shape[0],
                                geometry_samples,
                                screen_geometry=screen,
                            )
                            scorer.set_baseline(baseline)
                            distance_estimator.set_calibration(
                                baseline.screen_distance
                            )
                            geometry_calibration = baseline.face_range
                            distance_calibrated = bool(geometry_calibration if use_geometry else baseline.screen_distance)
                            calibration_samples.clear()
                            face_calibration_samples.clear()
                            geometry_samples.clear()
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
                                face_observation=face_observation,
                                screen_distance=None,
                                screen_distance_calibrated=distance_calibrated,
                                screen_distance_attention_cm=self.config.screen_distance_attention_cm,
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
                                face_observation,
                                screen_distance,
                                distance_calibrated,
                                self.config.screen_distance_attention_cm,
                            )
                            self._emit_observation(frame, latest_snapshot, loop_started)
                            if alert:
                                self._emit("alert", latest_snapshot)

                if self._preview_enabled.is_set():
                    png = self._draw_preview(
                        cv2, frame, landmarks, face_landmarks, latest_snapshot
                    )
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
            if face_landmarker is not None:
                try:
                    face_landmarker.close()
                except Exception:
                    pass
            self._emit("stopped")
