"""Local capture tests using a three-frame, no-hardware camera stream."""
import json
import queue
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from scripts import capture_desk_clip as clip
import posture


class CaptureTests(unittest.TestCase):
    def run_camera(self, events, **kwargs):
        config = posture.PostureMonitorConfig(
            baseline=posture.CalibrationData(0, 0, 0, 0),
            model_path=Path(__file__), face_model_path=Path(__file__),
        )
        worker = posture.CameraPostureWorker(config, events, **kwargs)
        frames = [SimpleNamespace(shape=(480, 640, 3), id=i) for i in range(3)]
        camera = MagicMock()
        camera.read.side_effect = [(True, f) for f in frames[1:]]
        selection = SimpleNamespace(index=0, backend_name="mock", frame_width=640, frame_height=480)
        mp = MagicMock()
        mp.tasks.vision.PoseLandmarker.create_from_options.return_value.detect_for_video.return_value = (
            SimpleNamespace(pose_landmarks=[], pose_world_landmarks=[])
        )
        mp.tasks.vision.FaceLandmarker.create_from_options.return_value.detect_for_video.return_value = (
            SimpleNamespace(face_landmarks=[], facial_transformation_matrixes=[])
        )
        waits = iter((False, False, True))
        def advance(_timeout):
            if next(waits):
                worker._stop_event.set()
        times = [9.9, 10, 10.01, 10.5, 10.51, 11.1, 11.11]
        with (
            patch.dict(sys.modules, {"cv2": MagicMock(), "mediapipe": mp}),
            patch.object(posture, "_open_usable_camera", return_value=(camera, frames[0], selection)),
            patch.object(posture, "analyze_camera_frame", return_value=SimpleNamespace(usable=True)),
            patch.object(posture.time, "monotonic", side_effect=times),
            patch.object(worker._stop_event, "wait", side_effect=advance),
        ):
            worker._run()
        emitted = list(events.queue)
        self.assertFalse([value for kind, value in emitted if kind == "error"])
        return [value for kind, value in emitted if kind == "snapshot"]

    def test_callback_skips_intervening_frame_without_a_fresh_measurement(self):
        pairs = []
        snapshots = self.run_camera(queue.Queue(), on_observation=lambda *args: pairs.append(args))
        self.assertEqual([(f.id, t) for f, _, t in pairs], [(0, 10), (2, 11.1)])
        self.assertEqual([id(s) for _, s, _ in pairs], [id(s) for s in snapshots])

    def test_default_events_have_no_images(self):
        events = queue.Queue()
        snapshots = self.run_camera(events)
        self.assertEqual([kind for kind, _ in events.queue], ["started", "snapshot", "snapshot", "stopped"])
        self.assertTrue(all(not s.to_payload()["frame_retained"] for s in snapshots))

    def test_explicit_recording_and_exclusive_manifest(self):
        with tempfile.TemporaryDirectory() as temp:
            dest = Path(temp) / "clip"
            with patch.object(clip, "capture") as camera, self.assertRaises(SystemExit):
                clip.main(["--output", str(dest), "--reference-cm", "60"])
            camera.assert_not_called()
            self.assertFalse(dest.exists())
            samples = [(12.0, {"score": 80}, b"first"), (15.25, {"score": 66}, b"second")]
            manifest = clip.save_clip(dest, samples, 60)
            frames = json.loads(manifest.read_text(encoding="utf-8"))["frames"]
            self.assertEqual([f["t_s"] for f in frames], [0, 3.25])
            self.assertEqual((dest / frames[1]["image"]).read_bytes(), b"second")
            self.assertEqual(frames[1]["posture"]["score"], 66)
            with self.assertRaises(FileExistsError):
                clip.save_clip(dest, samples, 60)


    def test_calibration_manifest_round_trip_checks_setup(self):
        baseline = posture.CalibrationData(1, 2, 3, 42, 0.5, screen_distance=(
            posture.ScreenDistanceCalibration(60, 11, 800, 600, 42)))
        samples = [(1.0, {"camera_index": 2}, b"jpeg")]
        with tempfile.TemporaryDirectory() as temp:
            path = clip.save_clip(Path(temp) / "first", samples, 60, baseline=baseline, distance_threshold_cm=48)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["distance_threshold_cm"], 48)
            self.assertEqual(clip.load_calibration(path, 2, 60), baseline)
            for index, reference in [(1, 60), (2, 59)]:
                with self.assertRaises(ValueError):
                    clip.load_calibration(path, index, reference)
            for change in ({"calibration": None}, {"frame_height": 720},
                           {"calibration": {**data["calibration"], "head_scale_ratio": 0}}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    path.write_text(json.dumps({**data, **change}), encoding="utf-8")
                    clip.load_calibration(path, 2, 60)

    def test_live_frame_dimensions_are_checked_on_reuse(self):
        iris = posture.ScreenDistanceCalibration(60, 12, 800, 600, 40)
        baseline = posture.CalibrationData(1, 2, 3, 40, 0.5, screen_distance=iris)
        args = SimpleNamespace(camera_index=2, reference_cm=60, distance_threshold_cm=48, frames=1, timeout_s=2)
        frame = SimpleNamespace(shape=(600, 800, 3))
        snap = SimpleNamespace(to_payload=lambda: {"camera_index": 2})
        cv2 = SimpleNamespace(imencode=lambda *a: (True, b"jpeg"), IMWRITE_JPEG_QUALITY=1)
        def worker(config, events, on_observation):
            self.assertIs(config.baseline, baseline)
            self.assertEqual((config.frame_width, config.frame_height), (800, 600))
            self.assertEqual(config.screen_distance_attention_cm, 48)
            return SimpleNamespace(start=lambda: on_observation(frame, snap, 1.0), stop=lambda: None)
        with patch.dict(sys.modules, {"cv2": cv2}), patch.object(clip, "CameraPostureWorker", worker):
            samples, saved = clip.capture(args, baseline)
            self.assertIs(saved, baseline)
            self.assertEqual(len(samples), 1)
            frame.shape = (480, 640, 3)
            with self.assertRaisesRegex(RuntimeError, "dimensions"):
                clip.capture(args, baseline)

    def test_first_capture_retains_calibration_for_the_next_clip(self):
        iris = posture.ScreenDistanceCalibration(60, 12, 640, 480, 40)
        baseline = posture.CalibrationData(1, 2, 3, 40, 0.5, screen_distance=iris)
        args = SimpleNamespace(camera_index=1, reference_cm=60, distance_threshold_cm=50, frames=1, timeout_s=2)
        def worker(config, events, on_observation):
            self.assertIsNone(config.baseline)
            def start():
                events.put(("calibrated", baseline))
                on_observation(SimpleNamespace(shape=(480, 640, 3)),
                               SimpleNamespace(to_payload=lambda: {"camera_index": 1}), 1)
            return SimpleNamespace(start=start, stop=lambda: None)
        cv2 = SimpleNamespace(imencode=lambda *a: (True, b"jpeg"), IMWRITE_JPEG_QUALITY=1)
        with patch.dict(sys.modules, {"cv2": cv2}), patch.object(clip, "CameraPostureWorker", worker):
            samples, saved = clip.capture(args)
            self.assertEqual(len(samples), 1)
            self.assertIs(saved, baseline)
