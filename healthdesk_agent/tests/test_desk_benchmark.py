"""Paired clip benchmark tests. Model calls are mocked; no images leave the device."""
import argparse
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import benchmark_desk_clips as bench


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        config = patch("scripts.ark_config.read_local_config", return_value={})
        config.start()
        self.addCleanup(config.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        examples = ROOT / "examples" / "vision_review"
        for name in ("screen_work", "desk_work"):
            shutil.copyfile(examples / (name + ".json"), self.root / (name + ".json"))
        self.labels = [
            {"clip_id": "01", "participant_id": "p1", "session_id": "s1", "split": "test",
             "manifest": "screen_work.json", "truth": {"posture": False, "screen_distance": True, "distance_cm": 40}},
            {"clip_id": "02", "participant_id": "p1", "session_id": "s1", "split": "test",
             "manifest": "desk_work.json", "truth": {"posture": False, "screen_distance": False, "distance_cm": 40}},
        ]
        self.records = []
        for row in self.labels:
            f = self.root / row["manifest"]
            recorded = json.loads(f.read_text(encoding="utf-8-sig"))["observation"]
            # Deliberately differs from both the manifest observation and the gold label.
            self.records.append({"clip_id": row["clip_id"], "observation": recorded,
                                 "vlm": {"posture": "abstain", "screen_distance": "abstain"}})
        self.args = argparse.Namespace(labels=self.root / "labels.jsonl", observations=self.root / "replay.jsonl",
                                       output=self.root / "run", allow_cloud_images=False, model=None, split=None,
                                       min_duration_s=5.0, max_gap_s=4.0, distance_threshold_cm=50.0)
        self.flush()

    def flush(self):
        for file, rows in [(self.root / "labels.jsonl", self.labels), (self.root / "replay.jsonl", self.records)]:
            file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def status(self):
        return json.loads((self.args.output / "run.json").read_text(encoding="utf-8"))

    def test_replay_scores_all_three_and_keeps_proxy_and_rgb_predictions_separate(self):
        with patch.object(bench, "request_ark_review") as cloud:
            result = bench.run(self.args)
        cloud.assert_not_called()
        rows = list(bench.json_rows(self.args.output / "predictions.jsonl"))
        self.assertEqual([r["geometry"]["screen_distance"] for r in rows], ["remind", "remind"])
        self.assertEqual([r["fusion"]["screen_distance"] for r in rows], ["remind", "no_reminder"])
        self.assertEqual([r["vlm"]["screen_distance"] for r in rows], ["abstain", "abstain"])
        self.assertEqual(self.status()["cloud_calls_completed"], 0)
        self.assertEqual(self.status()["split"], "test")
        self.assertEqual(result["by_participant"]["p1"]["clips"], 2)
        self.assertIsNone(result["latency_ms"]["fusion"]["mean_ms"])
        self.assertTrue((self.args.output / "report.md").is_file())
        with self.assertRaisesRegex(ValueError, "already exists"):
            bench.run(self.args)

    def test_default_holdout_and_detection_of_participant_leakage(self):
        self.labels[1].update(participant_id="other", split="train")
        self.flush()
        m = bench.run(self.args)
        self.assertEqual(m["clips"], 1)
        self.assertEqual(m["by_participant"].keys(), {"p1"})
        self.labels[1]["participant_id"] = "p1"
        self.flush()
        with self.assertRaisesRegex(ValueError, "multiple splits"):
            bench.labels_for_run(self.args.labels, None)

    def test_ignores_manifest_annotation_and_blinds_cloud_of_accidental_metadata(self):
        self.args.observations = None
        self.args.allow_cloud_images = True
        responses = iter(reversed(self.records))
        def response(frames, root, **opts):
            self.assertTrue(opts["allow_upload"])
            self.assertTrue(all(set(f) == {"id", "t_s", "image"} for f in frames))
            data = next(responses)
            return {k: data[k] for k in ("observation", "vlm")}
        with patch.object(bench, "request_ark_review", side_effect=response) as cloud:
            metrics = bench.run(self.args)
        self.assertEqual(cloud.call_count, 2)
        self.assertGreaterEqual(metrics["latency_ms"]["fusion"]["mean_ms"], metrics["latency_ms"]["vlm"]["mean_ms"])
        rows = list(bench.json_rows(self.args.output / "predictions.jsonl"))
        self.assertEqual([r["fusion"]["screen_distance"] for r in rows], ["no_reminder", "remind"])
        self.assertEqual(self.status()["source"], "doubao_ark")

    def test_missing_record_or_threshold_mismatch_fails_before_calls(self):
        self.records.pop()
        self.flush()
        with self.assertRaisesRegex(ValueError, "replay IDs"):
            bench.run(self.args)
        self.args.observations, self.args.allow_cloud_images = None, True
        self.args.distance_threshold_cm = 49
        with patch.object(bench, "request_ark_review") as cloud, self.assertRaisesRegex(ValueError, "threshold"):
            bench.run(self.args)
        cloud.assert_not_called()
        self.assertFalse(self.args.output.exists())

    def test_provider_error_retains_completed_response_and_marks_run_incomplete(self):
        self.args.observations, self.args.allow_cloud_images = None, True
        observation = {k: self.records[0][k] for k in ("vlm", "observation")}
        with patch.object(bench, "request_ark_review", side_effect=[observation, ValueError("Ark HTTP 429")]):
            with self.assertRaisesRegex(ValueError, "02"):
                bench.run(self.args)
        status = self.status()
        self.assertEqual((status["status"], status["completed_clips"], status["failed_clip"]), ("incomplete", 1, "02"))
        self.assertFalse((self.args.output / "metrics.json").exists())
        self.assertEqual(len(list(bench.json_rows(self.args.output / "observations.jsonl"))), 1)

    def test_replay_of_benchmark_recording_cannot_change_visual_task_policy(self):
        bench.run(self.args)
        self.args.observations = self.args.output / "observations.jsonl"
        self.args.output = self.root / "changed-threshold"
        self.args.min_duration_s = 7.0
        with self.assertRaisesRegex(ValueError, "replay protocol differs"):
            bench.run(self.args)
        self.assertFalse(self.args.output.exists())

    def test_unsplit_pilot_and_malformed_inputs(self):
        for row in self.labels:
            row.pop("split")
        self.flush()
        self.assertEqual(bench.labels_for_run(self.args.labels, None)[-1], "unsplit")
        with self.assertRaisesRegex(ValueError, "split column"):
            bench.labels_for_run(self.args.labels, "test")
        self.labels[1]["manifest"] = self.labels[0]["manifest"]
        self.flush()
        with self.assertRaisesRegex(ValueError, "manifest already used"):
            bench.labels_for_run(self.args.labels, None)


if __name__ == "__main__":
    unittest.main()
