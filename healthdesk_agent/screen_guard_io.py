"""Project-local settings and personal calibration for screen guard."""
from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import json
import math
from pathlib import Path

if __package__:
    from .face_range import load_screen_geometry
    from .posture import CalibrationData
    from .screen_guard import GuardConfig
else:
    from face_range import load_screen_geometry
    from posture import CalibrationData
    from screen_guard import GuardConfig

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "screen_guard"
SETTINGS = DATA / "settings.json"
CALIBRATION = DATA / "calibration.json"


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)+"\n", encoding="utf-8", newline="\n")
    temporary.replace(path)


def read_json(path):
    path = Path(path)
    if path.stat().st_size > 65536:
        raise ValueError("configuration file is too large")
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("configuration must be an object")
    return value


def load_settings(path=SETTINGS):
    defaults = {"camera_index": 0, "reference_cm": 60., "start_with_agent": False, "policy": asdict(GuardConfig())}
    if Path(path).is_file():
        raw = read_json(path)
        if set(raw)-set(defaults):
            raise ValueError("unknown screen-guard setting")
        defaults.update(raw)
    if type(defaults["camera_index"]) is not int or not 0 <= defaults["camera_index"] <= 12:
        raise ValueError("invalid camera index")
    if type(defaults["reference_cm"]) not in (int, float) or not math.isfinite(defaults["reference_cm"]) or not 30 <= defaults["reference_cm"] <= 120:
        raise ValueError("invalid calibration reference")
    if type(defaults["start_with_agent"]) is not bool or not isinstance(defaults["policy"], dict):
        raise ValueError("invalid screen-guard setting types")
    defaults["policy"] = asdict(GuardConfig(**defaults["policy"]))
    return defaults


def decode_calibration(value, camera_index, reference_cm, display=None):
    if value.get("camera_index") != camera_index or value.get("reference_cm") != reference_cm:
        raise ValueError("摄像头或参考距离已改变，请重新校准。")
    if display is not None and value.get("display") != display:
        raise ValueError("主屏或分辨率已改变，请重新校准。")
    baseline = CalibrationData.from_mapping(value.get("calibration"))
    if baseline is None or baseline.face_range is None:
        raise ValueError("缺少人脸几何基线，请重新校准坐姿与距离。")
    geometry = baseline.face_range
    iris = baseline.screen_distance
    numbers = (baseline.neck_inclination, baseline.head_tilt, baseline.shoulder_tilt,
               baseline.head_scale_ratio, baseline.recorded_at)
    if (not all(math.isfinite(v) for v in numbers) or baseline.head_scale_ratio <= 0
            or geometry.reference_distance_cm != reference_cm
            or not 320 <= geometry.frame_width <= 1920 or not 240 <= geometry.frame_height <= 1080):
        raise ValueError("校准数值无效，请重新校准。")
    if iris is not None and (iris.reference_distance_cm != reference_cm
            or (iris.frame_width, iris.frame_height) != (geometry.frame_width, geometry.frame_height)
            or not all(math.isfinite(v) for v in (iris.iris_diameter_px, iris.recorded_at))):
        raise ValueError("虹膜辅助基线与人脸几何基线不一致，请重新校准。")
    return baseline


def guard_geometry(calibration_path, camera_index):
    path = Path(calibration_path).with_name("screen_geometry.json")
    if not path.exists():
        return None
    screen = load_screen_geometry(path, camera_index)
    if not (320 <= screen.frame_width <= 1920 and 240 <= screen.frame_height <= 1080):
        raise ValueError("屏幕守护标定画幅需在 320×240 至 1920×1080 之间。")
    return screen


def _check_profile(path, baseline, camera_index):
    if baseline.face_range.screen != guard_geometry(path, camera_index):
        raise ValueError("屏幕几何配置已添加、移除或变更，请重新校准坐姿与距离。")


def load_calibration(path, camera_index, reference_cm, display=None):
    baseline = decode_calibration(read_json(path), camera_index, reference_cm, display)
    _check_profile(path, baseline, camera_index)
    return baseline


def save_calibration(path, raw, camera_index, reference_cm, display):
    value = {"camera_index": camera_index, "reference_cm": reference_cm, "display": display,
             "created_at": datetime.now(timezone.utc).isoformat(), "calibration": raw}
    baseline = decode_calibration(value, camera_index, reference_cm, display)
    _check_profile(path, baseline, camera_index)
    write_json(path, value)


def autostart_enabled():
    try:
        return load_settings()["start_with_agent"]
    except (OSError, ValueError, TypeError):
        return False
