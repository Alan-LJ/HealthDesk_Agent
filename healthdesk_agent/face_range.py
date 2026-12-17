"""Monocular eye-corner midpoint ranging, in camera or screen coordinates."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import statistics


# Selected vertices from MediaPipe's canonical_face_model.obj (Apache-2.0).
# Source and license are recorded in docs/distance-evaluation.md.
# Indices refer to the eye corners, nose and forehead, excluding iris landmarks.
FACE_POINTS = {
    33: (-4.445859, 2.663991, 3.173422),
    133: (-1.856432, 2.585245, 3.757904),
    362: (1.856432, 2.585245, 3.757904),
    263: (4.445859, 2.663991, 3.173422),
    168: (0.0, 3.271027, 5.236015),
    197: (0.0, 1.728369, 6.316750),
    1: (0.0, -1.126865, 7.475604),
    151: (0.0, 6.545390, 5.027311),
}
METHOD = "face_pnp_v1"
D3_METHOD = "face_pnp_d3_v2"


@dataclass(frozen=True, slots=True)
class ScreenGeometry:
    """One fixed camera/display arrangement. Camera axes are right, down, forward.

    The display normal points towards the user. Its plane is n·X = -lens_offset_cm.
    Positive offset means the optical centre protrudes in front of the display.
    """

    camera_index: int
    frame_width: int
    frame_height: int
    fx: float
    fy: float
    cx: float
    cy: float
    distortion: tuple[float, ...]  # k1, k2, p1, p2, k3
    normal: tuple[float, float, float]
    lens_offset_cm: float

    def __post_init__(self):
        if (type(self.camera_index) is not int or self.camera_index < 0
                or type(self.frame_width) is not int or type(self.frame_height) is not int
                or min(self.frame_width, self.frame_height) < 1):
            raise ValueError("相机编号或标定分辨率无效。")
        for key, length in (("normal", 3), ("distortion", 5)):
            values = getattr(self, key)
            if not isinstance(values, (list, tuple)) or len(values) != length:
                raise ValueError(f"{key} 应包含 {length} 个数值。")
            object.__setattr__(self, key, tuple(values))
        values = (self.fx, self.fy, self.cx, self.cy, self.lens_offset_cm,
                  *self.normal, *self.distortion)
        if not all(type(v) in (float, int) and math.isfinite(v) for v in values):
            raise ValueError("光学参数必须是有限数值。")
        if (min(self.fx, self.fy) <= 0 or not 0 <= self.cx < self.frame_width
                or not 0 <= self.cy < self.frame_height):
            raise ValueError("焦距须为正，主点须在标定画幅内。")
        if self.normal[2] <= 0 or not math.isclose(math.hypot(*self.normal), 1., abs_tol=1e-6):
            raise ValueError("屏幕法向须为指向用户的单位向量，正面机位要求 Z 分量为正。")

    def projection(self, translation):
        return sum(a * b for a, b in zip(self.normal, translation, strict=True))


def load_screen_geometry(path, camera_index):
    """An explicitly supplied profile must never silently fall back to axial depth."""
    source = Path(path)
    if source.stat().st_size > 65536:
        raise ValueError("屏幕几何配置文件过大。")
    try:
        screen = ScreenGeometry(**json.loads(source.read_text(encoding="utf-8-sig")))
    except (TypeError, OverflowError, ValueError) as exc:
        raise ValueError(f"无法读取屏幕几何配置 {source.name}，请核对参数。{exc}") from exc
    if screen.camera_index != camera_index:
        raise ValueError("屏幕几何配置与所选摄像头编号不匹配。")
    return screen


@dataclass(frozen=True, slots=True)
class GeometryObservation:
    depth: float
    quality: float
    facing_cosine: float
    frame_width: int
    frame_height: int
    translation: tuple[float, float, float] | None = None
    screen: ScreenGeometry | None = None

    @property
    def projection(self):
        if self.screen is None:
            return self.depth
        if self.translation is None:
            return None
        return self.screen.projection(self.translation)


@dataclass(frozen=True, slots=True)
class DistanceEstimate:
    cm: float
    quality: float
    method: str


@dataclass(frozen=True, slots=True)
class FaceRangeCalibration:
    reference_distance_cm: float
    reference_depth: float  # median Z for v1, median n·T for D3, in template units
    frame_width: int
    frame_height: int
    method: str = METHOD
    screen: ScreenGeometry | None = None

    @property
    def offset_cm(self):
        return self.screen.lens_offset_cm if self.screen else 0.

    @classmethod
    def from_mapping(cls, value):
        if not isinstance(value, dict) or value.get("method") not in (METHOD, D3_METHOD):
            return None
        try:
            screen = ScreenGeometry(**value["screen"]) if value["method"] == D3_METHOD else None
            if screen is None and value.get("screen") is not None:
                return None
            calibration = cls(float(value["reference_distance_cm"]), float(value["reference_depth"]),
                              int(value["frame_width"]), int(value["frame_height"]), value["method"], screen)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        if (not 20 <= calibration.reference_distance_cm <= 200
                or not math.isfinite(calibration.reference_depth) or calibration.reference_depth <= 1e-9
                or calibration.reference_distance_cm <= calibration.offset_cm
                or (screen and (screen.frame_width, screen.frame_height) !=
                    (calibration.frame_width, calibration.frame_height))
                or min(calibration.frame_width, calibration.frame_height) < 1):
            return None
        return calibration

    @classmethod
    def fit(cls, observations, reference_cm, width, height, *, minimum_samples, screen=None):
        if not 20 <= reference_cm <= 200 or minimum_samples < 1:
            return None
        if screen and ((width, height) != (screen.frame_width, screen.frame_height)
                       or reference_cm <= screen.lens_offset_cm):
            return None
        depths = []
        for sample in observations:
            if (sample is None or sample.screen != screen
                    or not sample.facing_cosine >= math.cos(math.radians(25))
                    or (sample.frame_width, sample.frame_height) != (width, height)):
                continue
            q = sample.projection
            if q is not None and math.isfinite(q) and q > 1e-9:
                depths.append(q)
        if len(depths) < minimum_samples:
            return None
        median = statistics.median(depths)
        if statistics.median(abs(depth - median) for depth in depths) > median * .05:
            return None
        return cls(reference_cm, median, width, height, D3_METHOD if screen else METHOD, screen)

    def estimate(self, observation):
        if observation is None or observation.screen != self.screen or (
            observation.frame_width, observation.frame_height
        ) != (self.frame_width, self.frame_height):
            return None
        q = observation.projection
        if q is None or not math.isfinite(q) or q <= 0:
            return None
        # D0 = s*q0 + h. Only the template translation is scaled, never the
        # physical lens offset. When no profile exists this reduces to D0*Z/Z0.
        cm = (self.reference_distance_cm - self.offset_cm) * q / self.reference_depth + self.offset_cm
        method = "face_geometry_d3" if self.screen else "face_geometry"
        return DistanceEstimate(cm, observation.quality, method) if 15 <= cm <= 200 else None


def observe_face_geometry(cv2, landmarks, width, height, *, screen=None):
    """Estimate the eye-corner centroid in camera coordinates, in template units."""
    if screen and (width, height) != (screen.frame_width, screen.frame_height):
        raise ValueError("画幅与相机内参不匹配，请恢复标定分辨率或重新标定。")
    if landmarks is None or len(landmarks) <= max(FACE_POINTS) or min(width, height) < 1:
        return None
    import numpy as np

    image_points = np.array([(landmarks[i].x * width, landmarks[i].y * height)
                             for i in FACE_POINTS], dtype=np.float64)
    if not np.all(np.isfinite(image_points)):
        return None
    if np.any(image_points < 0) or np.any(image_points >= (width, height)):
        return None
    outer_eye_span = float(np.linalg.norm(image_points[0] - image_points[3]))
    if outer_eye_span < 24:
        return None

    # Use the eye-corner midpoint as the template origin. Convert the OBJ's
    # facing-camera coordinates to x-right, y-down and z-away.
    object_points = np.array(list(FACE_POINTS.values()), dtype=np.float64)
    object_points -= np.mean(object_points[:4], axis=0)
    object_points *= (1, -1, -1)
    if screen is None:
        fx = fy = width
        cx, cy = (width-1)/2, (height-1)/2
        distortion = None
    else:
        fx, fy, cx, cy = screen.fx, screen.fy, screen.cx, screen.cy
        distortion = np.asarray(screen.distortion, dtype=np.float64)
    camera_matrix = np.array(((fx, 0, cx), (0, fy, cy), (0, 0, 1)), dtype=np.float64)
    try:
        ok, rvec, tvec = cv2.solvePnP(object_points, image_points, camera_matrix, distortion,
                                     flags=cv2.SOLVEPNP_SQPNP)
        if not ok or not np.all(np.isfinite(tvec)) or not np.all(np.isfinite(rvec)):
            return None
        rotation, _ = cv2.Rodrigues(rvec)
        facing = float(rotation[2, 2])
        depth = float(tvec[2, 0])
        if depth <= 0 or facing < math.cos(math.radians(50)):
            return None
        projected, _ = cv2.projectPoints(object_points, rvec, tvec, camera_matrix, distortion)
    except cv2.error:
        return None
    residuals = np.linalg.norm(projected.reshape(-1, 2) - image_points, axis=1) / outer_eye_span
    rms = float(np.sqrt(np.mean(residuals**2)))
    if not math.isfinite(rms) or rms > .05 or float(np.max(residuals)) > .10:
        return None
    return GeometryObservation(depth, .95 - 6 * rms, facing, width, height,
                               tuple(float(v) for v in tvec[:, 0]), screen)


def iris_agreement(geometry, iris) -> bool | None:
    if geometry is None or iris is None or iris.quality < .65:
        return None
    return abs(geometry.cm - iris.cm) <= max(8., geometry.cm * .15)


def fuse_distance(geometry, iris):
    """Experimental fusion used by the offline comparison."""
    agrees = iris_agreement(geometry, iris)
    if agrees is None:
        return geometry
    if not agrees:
        return None
    return DistanceEstimate(.85 * geometry.cm + .15 * iris.cm, geometry.quality,
                            "face_geometry_with_iris")
