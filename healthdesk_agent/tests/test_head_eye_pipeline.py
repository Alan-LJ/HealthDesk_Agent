"""Offline contract, fusion, transport and real-file pipeline checks."""
import argparse
import base64
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import run_head_eye_pipeline as pipe
from scripts import ark_head_eye_vision as visual
from scripts import ark_desk_vision as transport
from head_eye_review import review_head_eye_clip, validate_head_eye_observation


def frames(**changes):
    payload = {"source": "positiondetect_local", "camera_index": 0, "person_detected": True,
               "calibrated": True, "score": 95, "posture_state": "good", "signal_quality": "high",
               "confidence": .9, "screen_distance_cm": 40., "screen_distance_attention_cm": 50.,
               "screen_distance_too_close": True, "screen_distance_calibrated": True,
               "screen_distance_quality": "high", "screen_distance_confidence": .9,
               "screen_distance_sample_count": 5}
    payload.update(changes)
    return [{"id": f"f{i}", "t_s": i * 3., "image": "task_secret.png", "posture": {
        **payload, "last_update_time": (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=i*3)).isoformat()
    }} for i in range(4)]


def observation(attention="screen_likely", posture="upright"):
    return {"frames": [{"frame_id": f"f{i}", "attention": attention, "head": "frontal",
                        "posture": posture, "visibility": "clear", "evidence": "可见眼部与头部线索。"}
                       for i in range(4)]}


class FusionTests(unittest.TestCase):
    def test_vlm_is_required_for_fusion_but_not_for_geometry(self):
        r = review_head_eye_clip(frames())
        self.assertEqual(r["geometry"]["screen_distance"], "remind")
        self.assertEqual(r["screen_distance"]["decision"], "abstain")
        self.assertEqual(r["screen_distance"]["reason"], "vlm_pending")

    def test_near_screen_evidence_and_offscreen_suppression_are_distinct(self):
        r = review_head_eye_clip(frames(), observation())
        self.assertEqual(r["screen_distance"]["decision"], "remind")
        r = review_head_eye_clip(frames(screen_distance_cm=None), observation("offscreen_likely"))
        self.assertEqual(r["screen_distance"]["decision"], "no_reminder")
        self.assertIsNone(r["screen_distance"]["distance_cm"])
        r = review_head_eye_clip(frames(screen_distance_cm=None), observation())
        self.assertEqual(r["screen_distance"]["decision"], "abstain")
        self.assertEqual(r["screen_distance"]["reason"], "distance_unavailable")

    def test_short_unknown_or_occluded_evidence_cannot_authorize_reminder(self):
        for change in ("last_only", "unknown", "limited", "gap"):
            fs, obs = frames(), observation()
            if change == "last_only":
                for row in obs["frames"][:-1]:row["attention"] = "unknown"
            elif change == "unknown":obs = observation("unknown")
            elif change == "limited":
                for row in obs["frames"]:row["visibility"] = "limited"
            else:fs[-1]["t_s"] = 20
            with self.subTest(change=change):
                self.assertEqual(review_head_eye_clip(fs, obs)["screen_distance"]["decision"], "abstain")

    def test_posture_conflict_does_not_change_distance(self):
        r = review_head_eye_clip(frames(), observation(posture="leaning"))
        self.assertEqual(r["posture"]["reason"], "posture_evidence_disagreement")
        self.assertEqual(r["screen_distance"]["decision"], "remind")

    def test_measurements_extra_fields_and_wrong_citations_are_rejected(self):
        for change in ("distance", "missing", "duplicate", "unusable"):
            obs = observation()
            if change == "distance":obs["frames"][0]["distance_cm"] = 40
            elif change == "missing":obs["frames"].pop()
            elif change == "duplicate":obs["frames"][-1]["frame_id"] = "f0"
            else:obs["frames"][0]["visibility"] = "unusable"
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_head_eye_observation(obs, ["f0", "f1", "f2", "f3"])


class PipelineTests(unittest.TestCase):
    def setUp(self):
        config = patch("scripts.ark_config.read_local_config", return_value={})
        config.start()
        self.addCleanup(config.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.clip = self.root / "session" / "01_Alice_offscreen_truth_secret"
        self.clip.mkdir(parents=True)
        self.png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
                                    "/x8AAwMCAO+aUBsAAAAASUVORK5CYII=")
        (self.clip / "task_secret.png").write_bytes(self.png)
        self.fs = frames()
        (self.clip / "manifest.json").write_text(json.dumps({"frames": self.fs}), encoding="utf-8")
        self.session = self.clip.parent / "session.json"
        self.session.write_text(json.dumps({"status": "complete", "participant_id": "Alice",
            "jobs": [{"action": "offscreen_truth_secret", "instruction": "private instruction", "status": "complete",
                      "attempts": [{"status": "complete", "manifest": f"{self.clip.name}/manifest.json"}]}]}), encoding="utf-8")
        self.args = argparse.Namespace(session=self.session, mode="geometry", allow_cloud_images=False,
            model=None, observations=None, output=self.root / "run", min_duration_s=5., max_gap_s=4.)

    def run_pipeline(self):
        with redirect_stdout(io.StringIO()):return pipe.run(self.args)

    def events(self):
        return [json.loads(s) for s in (self.args.output / "events.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_geometry_mode_runs_real_files_without_labels_or_model(self):
        with patch.object(pipe, "request_head_eye_review") as api:
            summary = self.run_pipeline()
        api.assert_not_called()
        self.assertEqual(summary["status"], "complete_geometry_only")
        self.assertFalse(summary["accuracy_metrics_available"])
        event = self.events()[0]
        self.assertEqual(event["vlm_status"], "not_requested")
        self.assertEqual(event["review"]["geometry"]["screen_distance"], "remind")
        self.assertEqual(event["review"]["screen_distance"]["decision"], "abstain")
        self.assertFalse(event["notification_sent"])

    def test_single_clip_limit_and_invalid_limit(self):
        second = self.clip.parent / "02_second_clip"
        second.mkdir()
        (second / "task_secret.png").write_bytes(self.png)
        (second / "manifest.json").write_text(json.dumps({"frames": self.fs}), encoding="utf-8")
        source = json.loads(self.session.read_text(encoding="utf-8"))
        source["jobs"].append({"action": "second", "status": "complete", "attempts": [
            {"status": "complete", "manifest": "02_second_clip/manifest.json"}]})
        self.session.write_text(json.dumps(source), encoding="utf-8")
        self.args.limit_clips = 1
        self.assertEqual(self.run_pipeline()["clips"], 1)
        self.assertEqual(len(self.events()), 1)
        self.args.output = self.root / "invalid_limit"
        self.args.limit_clips = 0
        with self.assertRaisesRegex(ValueError, "limit-clips"):
            self.run_pipeline()
        self.assertFalse(self.args.output.exists())

    def test_recorded_vlm_fuses_and_produces_reusable_events(self):
        replay = self.root / "observations.jsonl"
        replay.write_text(json.dumps({"clip_id": self.clip.name, "observation": observation()})+"\n", encoding="utf-8")
        self.args.mode, self.args.observations = "replay", replay
        self.run_pipeline()
        self.assertEqual(self.events()[0]["review"]["screen_distance"]["decision"], "remind")
        self.assertEqual(self.events()[0]["vlm_source"], "replay")

    def test_cloud_input_contains_only_image_references_and_relative_time(self):
        self.args.mode, self.args.allow_cloud_images = "ark", True
        def api(images, root, **kwargs):
            self.assertEqual(root, self.clip)
            self.assertTrue(all(set(frame)=={"id", "t_s", "image"} for frame in images))
            self.assertTrue(kwargs["allow_upload"])
            return observation(), {"usage": {"total_tokens": 123}}
        with patch.object(pipe, "request_head_eye_review", side_effect=api):
            self.run_pipeline()
        self.assertEqual(self.events()[0]["vlm_status"], "ok")

    def test_ark_transport_blinds_filenames_labels_and_geometry(self):
        response_value = observation()
        with (patch.dict("os.environ", {"ARK_API_KEY": "test-key"}),
              patch.object(transport.http.client, "HTTPSConnection") as tls):
            reply = tls.return_value.getresponse.return_value
            reply.status = 200
            reply.read.return_value = json.dumps({"choices": [{"finish_reason": "stop", "message": {
                "content": json.dumps(response_value)}}], "usage": {"total_tokens": 77}}).encode()
            value, metadata = visual.request_head_eye_review(self.fs, self.clip, model="test-model", allow_upload=True)
            body = tls.return_value.request.call_args.args[2]
            for forbidden in (b"Alice", b"task_secret", b"private instruction", b"screen_distance_cm", b"posture_state"):
                self.assertNotIn(forbidden, body)
            self.assertEqual(value, response_value)
            self.assertEqual(metadata["usage"]["total_tokens"], 77)
            tls.return_value.close.assert_called_once()

    def test_cloud_consent_and_image_preflight_precede_network(self):
        self.args.mode = "ark"
        with patch.object(pipe, "request_head_eye_review") as api:
            with self.assertRaisesRegex(ValueError, "allow-cloud-images"):self.run_pipeline()
            self.args.allow_cloud_images = True
            (self.clip / "task_secret.png").unlink()
            with self.assertRaises(ValueError):self.run_pipeline()
        api.assert_not_called()
        self.assertFalse(self.args.output.exists())

    def test_vlm_failure_is_recorded_and_does_not_become_a_prediction(self):
        self.args.mode, self.args.allow_cloud_images = "ark", True
        with patch.object(pipe, "request_head_eye_review", side_effect=ValueError("private provider details")):
            summary = self.run_pipeline()
        self.assertEqual(summary["status"], "complete_with_vlm_errors")
        self.assertEqual(self.events()[0]["vlm_status"], "error")
        self.assertEqual(self.events()[0]["review"]["screen_distance"]["decision"], "abstain")
        self.assertNotIn("private provider details", (self.args.output / "trace.jsonl").read_text())

    def test_prompt_key_checks_and_runs_pipeline_in_the_same_process(self):
        with (redirect_stdout(io.StringIO()), patch("check_ark_connection.getpass.getpass", return_value="fresh-test-key"),
              patch.dict("os.environ", {"ARK_API_KEY": "old\x01key"}),
              patch.object(pipe, "check_connection", return_value={"ok": True}) as check,
              patch.object(pipe, "run", return_value={"status": "complete"}) as run):
            def same_key(args):
                import os
                self.assertEqual(os.environ["ARK_API_KEY"], "fresh-test-key")
                return {"status": "complete"}
            run.side_effect = same_key
            self.assertEqual(pipe.main(["--mode", "ark", "--allow-cloud-images", "--prompt-key", "--limit-clips", "1"]), 0)
            check.assert_called_once()
            run.assert_called_once()

    def test_bad_prompted_credentials_do_not_start_image_pipeline(self):
        with (redirect_stdout(io.StringIO()), patch("check_ark_connection.getpass.getpass", return_value="fresh-test-key"),
              patch.object(pipe, "check_connection", return_value={"ok": False, "http_status": 401}),
              patch.object(pipe, "run") as run):
            self.assertEqual(pipe.main(["--mode", "ark", "--allow-cloud-images", "--prompt-key"]), 1)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
