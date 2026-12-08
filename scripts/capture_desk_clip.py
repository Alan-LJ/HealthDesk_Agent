"""Capture a short, opt-in local webcam clip for review_desk_clip.py."""
from __future__ import annotations

import argparse
import json
import math
import queue
import sys
import time
from pathlib import Path

# This standalone tool only needs the camera worker and optional vision packages.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "healthdesk_agent"))
from posture import CalibrationData, CameraPostureWorker, PostureMonitorConfig


def load_calibration(path: Path, camera_index: int, reference_cm: float) -> CalibrationData:
    manifest = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict):
        raise ValueError("Calibration manifest must be a JSON object")
    if type(manifest.get("camera_index")) is not int or manifest["camera_index"] != camera_index:
        raise ValueError("Calibration must come from the same camera index")
    raw = manifest.get("calibration")
    if not isinstance(raw, dict) or not isinstance(raw.get("screen_distance"), dict):
        raise ValueError("Clip has no reusable personal and iris calibration")
    baseline = CalibrationData.from_mapping(raw)
    if baseline is None or baseline.screen_distance is None:
        raise ValueError("Clip has an invalid posture or iris calibration")
    iris = baseline.screen_distance
    if not all(math.isfinite(v) for v in (
        baseline.neck_inclination, baseline.head_tilt, baseline.shoulder_tilt,
        baseline.head_scale_ratio, baseline.recorded_at, iris.recorded_at, iris.iris_diameter_px,
    )) or baseline.head_scale_ratio <= 0:
        raise ValueError("Invalid calibration values; repeat personal calibration")
    if manifest.get("calibration_reference_cm") != reference_cm or iris.reference_distance_cm != reference_cm:
        raise ValueError("The reference distance must match the original calibration")
    if (manifest.get("frame_width"), manifest.get("frame_height")) != (iris.frame_width, iris.frame_height):
        raise ValueError("Calibration manifest has inconsistent frame dimensions")
    return baseline


def capture(args: argparse.Namespace, baseline: CalibrationData | None = None):
    import cv2

    events = queue.Queue()
    iris = baseline.screen_distance if baseline else None
    config = PostureMonitorConfig(
        camera_index=args.camera_index,
        camera_auto_fallback=False,
        baseline=baseline,
        frame_width=iris.frame_width if iris else 640,
        frame_height=iris.frame_height if iris else 480,
        screen_distance_attention_cm=args.distance_threshold_cm,
        screen_distance_reference_cm=args.reference_cm,
    )

    def collect(frame, snapshot, timestamp):
        # Encode while we own the original window-ending frame, before any preview.
        ok, jpeg = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            raise RuntimeError("Could not encode camera frame")
        if len(jpeg) > 2 * 1024 * 1024:
            raise RuntimeError("Frame exceeds the 2 MiB local-review limit")
        payload = snapshot.to_payload()
        payload["frame_retained"] = True  # Applies only to this opt-in clip.
        events.put(("sample", (timestamp, payload, bytes(jpeg), frame.shape[:2])))

    worker = CameraPostureWorker(config, events, on_observation=collect)
    samples = []
    deadline = time.monotonic() + args.timeout_s
    try:
        worker.start()
        while len(samples) < args.frames:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("Capture timed out before the requested samples arrived")
            try:
                kind, value = events.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue
            if kind == "calibrated":
                if value.screen_distance is None:
                    raise RuntimeError("Iris calibration failed. Repeat with both eyes visible")
                baseline = value
                print("Calibration complete. Perform the activity to capture.", flush=True)
            elif kind == "started" and getattr(args, "progress", False):
                print(value, flush=True)
                print("请保持当前动作，采样结束后摄像头会关闭。", flush=True)
            elif kind == "sample":
                timestamp, payload, jpeg, shape = value
                iris = baseline.screen_distance if baseline else None
                if (not iris or shape != (iris.frame_height, iris.frame_width)
                        or payload.get("camera_index") != args.camera_index):
                    raise RuntimeError("Camera or frame dimensions differ from the personal calibration")
                samples.append((timestamp, payload, jpeg))
                if getattr(args, "progress", False):
                    print(f"已采样 {len(samples)}/{args.frames}", flush=True)
            elif kind in {"error", "stopped"}:
                raise RuntimeError(value or "Camera stopped early")
    finally:
        worker.stop()
    if sum(len(jpeg) for _, _, jpeg in samples) > 8 * 1024 * 1024:
        raise RuntimeError("Clip exceeds the 8 MiB local-review limit")
    return samples, baseline


def save_clip(output: Path, samples: list[tuple[float, dict, bytes]], reference_cm: float, *,
              baseline: CalibrationData | None = None, distance_threshold_cm: float = 50.0) -> Path:
    # Reserve a new folder only when capture is complete. Never reuse a prior clip.
    output.mkdir(parents=True, exist_ok=False)
    frames = []
    created = []
    try:
        for index, (timestamp, payload, jpeg) in enumerate(samples):
            image = output / f"f{index}.jpg"
            with image.open("xb") as stream:
                created.append(image)
                stream.write(jpeg)
            frames.append({"id": image.stem, "t_s": timestamp - samples[0][0],
                           "image": image.name, "posture": payload})
        manifest = output / "manifest.json"
        with manifest.open("x", encoding="utf-8") as stream:
            created.append(manifest)
            metadata = {"frames": frames, "calibration_reference_cm": reference_cm}
            if baseline and baseline.screen_distance:
                metadata.update(
                    calibration=baseline.to_mapping(),
                    camera_index=samples[0][1]["camera_index"],
                    frame_width=baseline.screen_distance.frame_width,
                    frame_height=baseline.screen_distance.frame_height,
                    distance_threshold_cm=distance_threshold_cm,
                )
            json.dump(metadata, stream, ensure_ascii=False, allow_nan=False, indent=2)
    except BaseException:
        for file in created:
            file.unlink(missing_ok=True)
        output.rmdir()
        raise
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New directory, e.g. data/desk_clips/session01")
    parser.add_argument("--save-frames", action="store_true", required=True, help="Allow saving local camera images")
    parser.add_argument("--reference-cm", type=float, required=True, help="Physically measured calibration distance")
    parser.add_argument("--reuse-calibration-from", type=Path, metavar="MANIFEST",
                        help="Reuse a captured baseline for the same person, camera and fixed display")
    parser.add_argument("--distance-threshold-cm", type=float, default=50.0,
                        help="Session reminder threshold, in cm (25-100, to one decimal place)")
    parser.add_argument("--camera-index", type=int, default=0)
    parser.add_argument("--frames", type=int, choices=range(2, 9), default=4)
    parser.add_argument("--timeout-s", type=float, default=60.0)
    parser.add_argument("--progress", action="store_true", help="Print camera startup and sample progress")
    args = parser.parse_args(argv)
    if not 30 <= args.reference_cm <= 120 or not 1 <= args.timeout_s <= 300 or args.camera_index < 0:
        parser.error("Use 30-120 reference cm, 1-300 timeout seconds and a nonnegative camera index")
    if (not 25 <= args.distance_threshold_cm <= 100
            or round(args.distance_threshold_cm, 1) != args.distance_threshold_cm):
        parser.error("Use a distance threshold from 25 to 100 cm, to one decimal place")
    if args.output.exists():
        parser.error("Output directory already exists. Choose a new directory")
    try:
        baseline = None
        if args.reuse_calibration_from:
            baseline = load_calibration(args.reuse_calibration_from, args.camera_index, args.reference_cm)
            prompt = ("Confirm the same person, camera, zoom and unchanged display position/tilt. "
                      "Get into position for the target activity. Press Enter to start capture (Ctrl+C cancels). ")
        else:
            prompt = (f"Fix the screen and camera. Measure {args.reference_cm:g} cm from eye level to the screen "
                      "along its normal and sit naturally facing it, with eyes and shoulders visible. "
                      "Press Enter and hold still until calibration completes (Ctrl+C cancels). ")
        input(prompt)
        samples, baseline = capture(args, baseline)
        print(save_clip(args.output, samples, args.reference_cm, baseline=baseline,
                        distance_threshold_cm=args.distance_threshold_cm))
    except (KeyboardInterrupt, EOFError):
        print("Capture cancelled.", file=sys.stderr)
        return 130
    except (OSError, ImportError, RuntimeError, ValueError) as exc:
        parser.exit(2, f"Capture failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
