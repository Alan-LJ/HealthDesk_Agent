"""Exercise the interactive camera lifecycle without opening any hardware."""
import argparse
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import capture_desk_clip as clip
from scripts import capture_desk_session as session


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        from posture import ScreenDistanceCalibration
        self.baseline = clip.CalibrationData(1, 2, 3, 42, 0.3,
            screen_distance=ScreenDistanceCalibration(60, 11, 640, 480, 42))
        self.saved_baseline = self.save_clip(self.root / "baseline")
        self.args = argparse.Namespace(
            output=self.root / "session", participant_id="p01", reference_cm=60.0,
            reuse_calibration_from=self.saved_baseline, distances_cm=[60.0], repetitions=1,
            frames=4, camera_index=0, distance_threshold_cm=50.0, timeout_s=60.0,
        )
        self.events = []
        self.camera_open = False
        self.output = StringIO()

    def save_clip(self, dest):
        samples = [(i * 3.2, {"camera_index": 0}, b"synthetic") for i in range(4)]
        return clip.save_clip(dest, samples, 60, baseline=self.baseline)

    def fake_camera_process(self, command, **kwargs):
        self.assertFalse(self.camera_open)
        self.assertEqual(command[0], sys.executable)
        self.assertEqual(kwargs["input"], "\n")
        self.assertEqual(kwargs["timeout"], 90)
        self.camera_open = True
        self.events.append("camera_start")
        try:
            self.save_clip(Path(command[command.index("--output") + 1]))
        finally:
            self.camera_open = False
            self.events.append("camera_exit")
        return SimpleNamespace(returncode=0)

    def prompt(self, text):
        self.assertFalse(self.camera_open, "Camera must already be closed at every Enter prompt")
        self.events.append("prompt")
        return ""

    def status(self):
        return json.loads((self.args.output / "session.json").read_text(encoding="utf-8"))

    def test_enter_opens_one_process_and_waits_for_exit_before_next_action(self):
        with (redirect_stdout(self.output), patch.object(session, "ACTIONS", session.ACTIONS[:2]),
              patch("builtins.input", side_effect=self.prompt),
              patch.object(session.subprocess, "run", side_effect=self.fake_camera_process) as run):
            self.assertEqual(session.run_session(self.args), 0)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(self.events, ["prompt", "camera_start", "camera_exit"] * 2)
        self.assertEqual(self.status()["status"], "complete")
        self.assertTrue(all(j["status"] == "complete" for j in self.status()["jobs"]))
        self.assertIn("不是经核验", self.status()["label_note"])

    def test_no_reuse_records_calibration_first_and_reuses_it_only_after_success(self):
        self.args.reuse_calibration_from = None
        with (redirect_stdout(self.output), patch.object(session, "ACTIONS", session.ACTIONS[:1]),
              patch("builtins.input", side_effect=self.prompt),
              patch.object(session.subprocess, "run", side_effect=self.fake_camera_process) as run):
            session.run_session(self.args)
        commands = [c.args[0] for c in run.call_args_list]
        self.assertNotIn("--reuse-calibration-from", commands[0])
        original = self.args.output / "01_calibration_60cm_take01" / "manifest.json"
        self.assertEqual(commands[1][commands[1].index("--reuse-calibration-from") + 1], str(original))

    def test_retry_uses_fresh_take_and_quit_keeps_completed_data(self):
        def fail_then_capture(command, **kwargs):
            if not self.events:
                self.events.append("failed")
                return SimpleNamespace(returncode=2)
            return self.fake_camera_process(command, **kwargs)
        with (redirect_stdout(self.output), patch.object(session, "ACTIONS", session.ACTIONS[:2]),
              patch("builtins.input", side_effect=["", "", "q"]),
              patch.object(session.subprocess, "run", side_effect=fail_then_capture)):
            self.assertEqual(session.run_session(self.args), 0)
        state = self.status()
        self.assertEqual(state["status"], "stopped")
        self.assertEqual([a["status"] for a in state["jobs"][0]["attempts"]], ["failed", "complete"])
        self.assertTrue((self.args.output / "01_screen_center_60cm_take02" / "manifest.json").exists())
        self.assertEqual(state["jobs"][1]["status"], "pending")

    def test_interrupt_and_timeout_leave_a_reviewable_session(self):
        for error, expected_code, status in [(KeyboardInterrupt(), 130, "interrupted"),
                                            (subprocess.TimeoutExpired("camera", 90), 0, "stopped")]:
            self.args.output = self.root / status
            with (redirect_stdout(self.output), patch.object(session, "ACTIONS", session.ACTIONS[:1]),
                  patch("builtins.input", side_effect=["", "q"]),
                  patch.object(session.subprocess, "run", side_effect=error)):
                self.assertEqual(session.run_session(self.args), expected_code)
            state = self.status()
            self.assertEqual(state["status"], status)
            self.assertNotEqual(state["jobs"][0]["attempts"][0]["status"], "running")

    def test_skip_and_quit_never_start_camera(self):
        with (redirect_stdout(self.output), patch.object(session, "ACTIONS", session.ACTIONS[:2]),
              patch("builtins.input", side_effect=["s", "q"]), patch.object(session.subprocess, "run") as run):
            session.run_session(self.args)
        run.assert_not_called()
        self.assertEqual(self.status()["jobs"][0]["status"], "skipped")

    def test_calibration_cannot_be_skipped_before_action_capture(self):
        self.args.reuse_calibration_from = None
        with (redirect_stdout(self.output), patch("builtins.input", side_effect=["s", "q"]),
              patch.object(session.subprocess, "run") as run):
            session.run_session(self.args)
        run.assert_not_called()
        self.assertEqual(self.status()["jobs"][0]["status"], "pending")
        self.assertIn("先完成校准", self.output.getvalue())

    def test_cli_rejects_bad_setup_before_creating_output(self):
        for values in (["--participant-id", "../private"], ["--distances-cm", "nan"],
                       ["--distances-cm", "60", "60"], ["--reference-cm", "inf"]):
            with self.subTest(values=values), patch.object(session, "run_session") as run:
                with redirect_stdout(self.output), self.assertRaises(SystemExit):
                    session.main(["--save-frames", *values])
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
