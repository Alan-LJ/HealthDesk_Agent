"""Verify public replay provenance, privacy boundary and private preview confinement."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from head_eye_demo_data import DEFAULT_DEMO, export_run, load_demo, local_images, summary


class DemoDataTests(unittest.TestCase):
    def test_bundled_real_replay_preserves_unknown_and_conflicts(self):
        data = load_demo()
        self.assertEqual(data["provenance"], "recorded_pipeline_outputs")
        self.assertFalse(data["accuracy_metrics_available"])
        self.assertFalse(data["contains_original_images"])
        self.assertEqual(summary(data), {"clips": 12, "frames": 48, "vlm_ok": 12,
                                        "distance": {"abstain": 12}, "posture_conflicts": 2})
        for clip in data["clips"]:
            for frame in clip["frames"]:
                self.assertEqual(frame["observation"]["attention"], "unknown")
        text = DEFAULT_DEMO.read_text(encoding="utf-8")
        for forbidden in ("ARK_API_KEY", "manifest", "session_", "participant", "image_path", "P:\\", "request_id"):
            self.assertNotIn(forbidden, text)

    def make_run(self, root):
        data = load_demo()
        clip = data["clips"][0]
        secret = "PRIVATE_SENTINEL_DO_NOT_EXPORT"
        event = {"clip_id": secret, "manifest": str(root / "outside" / "manifest.json"),
                 "session_id": secret, "vlm_status": "ok", "review": clip["review"], "api_key": secret}
        obs = {"clip_id": secret, "observation": {"frames": [
            {"frame_id": f["id"], **f["observation"]} for f in clip["frames"]]}}
        feature = [{"clip_id": secret, "frame_id": f["id"], "t_s": f["t_s"],
                    "features": {**f["features"], "last_update_time": secret, "secret": secret}}
                   for f in clip["frames"]]
        run = {"session": str(root / "session" / "session.json"), "model_requested": data["model"],
               "prompt_version": data["prompt_version"], "api_key": secret}
        (root / "run.json").write_text(json.dumps(run), encoding="utf-8")
        for name, rows in (("events", [event]), ("observations", [obs]), ("features", feature),
                           ("trace", [{"clip_id": secret, "provider": {"id": secret}, "latency_ms": 123}])):
            (root / f"{name}.jsonl").write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        return secret, clip

    def test_export_whitelists_fields_without_altering_observations(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret, original = self.make_run(Path(tmp))
            result = export_run(tmp)
            self.assertNotIn(secret, json.dumps(result))
            self.assertEqual(result["clips"][0]["frames"], original["frames"])
            self.assertEqual(result["clips"][0]["review"], original["review"])

    def test_private_preview_rejects_manifest_outside_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.make_run(Path(tmp))
            with self.assertRaisesRegex(ValueError, "outside"):
                local_images(tmp)


if __name__ == "__main__":
    unittest.main()
