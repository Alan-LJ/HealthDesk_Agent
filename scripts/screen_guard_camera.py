"""Disposable local camera worker: one burst or a temporary adaptive watch.

No original frames are encoded or retained. Closing the parent's stdin stops
this process, including after a parent crash.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import queue
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "healthdesk_agent"))
from posture import CameraPostureWorker, PostureMonitorConfig
from screen_guard import summarize_window
from screen_guard_io import guard_geometry, load_calibration


def emit(phase, **fields):
    print(json.dumps({"phase": phase, **fields}, ensure_ascii=True, allow_nan=False), flush=True)


def load_vision_dependencies():
    """Load native dependencies before the blocking stdin-control thread exists.

    On Windows, a cold NumPy/OpenCV import from the camera thread can stall
    while another Python thread is blocked reading the controller pipe.
    Keeping this initialization on the main thread also makes it observable.
    """
    emit("loading_dependencies")
    import cv2
    import mediapipe
    emit("dependencies_ready")


def run_camera(args, stop=None, *, worker_type=CameraPostureWorker, clock=time.monotonic):
    stop = stop or threading.Event()
    baseline = (None if args.mode == "calibrate" else
                load_calibration(args.calibration, args.camera_index, args.reference_cm))
    geometry = baseline.face_range if baseline else None
    screen = geometry.screen if geometry else (
        guard_geometry(args.calibration, args.camera_index) if args.calibration else None)
    size = screen or geometry
    config = PostureMonitorConfig(camera_index=args.camera_index, camera_auto_fallback=False,
        baseline=baseline, frame_width=size.frame_width if size else 640,
        frame_height=size.frame_height if size else 480, sample_fps=5., face_geometry_ranging=True,
        screen_geometry=screen,
        screen_distance_reference_cm=args.reference_cm, screen_distance_attention_cm=55.)
    events = queue.Queue()
    rows = []
    calibrated = None
    started = None
    timeout = clock()+35

    def observe(frame, snapshot, timestamp):
        if baseline is None:
            return  # Calibration negotiates its actual size; no measurement is emitted.
        if tuple(frame.shape[:2]) != (config.frame_height, config.frame_width):
            raise RuntimeError("camera_resolution_changed")
        payload = snapshot.to_payload()
        if payload.get("camera_index") != args.camera_index:
            raise RuntimeError("camera_index_changed")
        events.put(("guard_sample", {"t": timestamp, "payload": payload}))

    worker = worker_type(config, events, on_observation=observe)
    if stop.is_set():
        emit("released")
        return
    try:
        emit("opening_camera", camera_index=args.camera_index)
        worker.start()
        while not stop.is_set():
            now = clock()
            if started is not None and args.mode == "burst" and now-started >= 5.0:
                break
            if started is None and now > timeout:
                raise RuntimeError("camera_start_timeout")
            if args.mode == "calibrate" and now > timeout:
                raise RuntimeError("calibration_timeout")
            try:
                kind, value = events.get(timeout=.15)
            except queue.Empty:
                continue
            if kind == "started":
                started = clock()
                emit("started", mode=args.mode)
            elif kind == "snapshot" and args.mode == "calibrate":
                emit("calibration_progress", samples=value.calibration_sample_count,
                     target=value.calibration_sample_target)
            elif kind == "calibrated" and args.mode == "calibrate":
                if value.face_range is None:
                    raise RuntimeError("人脸几何校准样本不足。请在尺量位置正对摄像头，保持眼角、鼻梁和额头清晰。")
                calibrated = value.to_mapping()
                break
            elif kind == "guard_sample":
                rows.append(value)
                if args.mode == "watch":
                    emit("measurement", source="camera", **summarize_window(rows))
                    rows.clear()
            elif kind == "error":
                raise RuntimeError(str(value)[:240])
            elif kind == "stopped":
                raise RuntimeError("camera_stopped_early")
    finally:
        worker.stop(timeout=3.)
        if worker.running:
            raise RuntimeError("camera_stop_timeout")
        emit("released")
    if stop.is_set():
        return
    if args.mode == "calibrate":
        if calibrated is None:
            raise RuntimeError("calibration_missing")
        emit("calibrated", calibration=calibrated)
    elif args.mode == "burst":
        summary = summarize_window(rows)
        if summary is None:
            emit("measurement", source="camera", t=clock(), distance_cm=None, score=None, observations=0)
        else:
            emit("measurement", source="camera", **summary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("calibrate", "burst", "watch"))
    parser.add_argument("--calibration", type=Path)
    parser.add_argument("--camera-index", type=int, default=0)
    parser.add_argument("--reference-cm", type=float, default=60)
    args = parser.parse_args(argv)
    if args.camera_index < 0 or not 30 <= args.reference_cm <= 120 or (args.mode != "calibrate" and not args.calibration):
        parser.error("invalid camera or calibration parameters")
    stop = threading.Event()

    def commands():
        for line in sys.stdin:
            try:
                if json.loads(line).get("command") == "stop":
                    break
            except (ValueError, AttributeError):
                continue
        stop.set()  # EOF also means that the controller no longer exists.

    try:
        # Do not start either background thread before cold native imports finish.
        load_vision_dependencies()
        threading.Thread(target=commands, daemon=True, name="guard-parent-input").start()
        run_camera(args, stop)
    except Exception as exc:
        emit("error", error_type=type(exc).__name__, hint=str(exc)[:240])
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
