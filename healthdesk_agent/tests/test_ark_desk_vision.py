"""Ark contract tests use synthetic PNG bytes and a mocked HTTPS connection."""
import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import ark_desk_vision as ark


class ArkDeskVisionTests(unittest.TestCase):
    def setUp(self):
        config = patch("scripts.ark_config.read_local_config", return_value={})
        config.start()
        self.addCleanup(config.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
                                    "/x8AAwMCAO+aUBsAAAAASUVORK5CYII=")
        (self.root / "ground_truth.png").write_bytes(self.png)
        self.frames = [
            {"id": "Alice-reading-paper", "t_s": 1001, "image": "ground_truth.png",
             "posture": {"debug_secret": "geometry-zero", "score": 26}},
            {"id": "Alice-test-label", "t_s": 1004, "image": "ground_truth.png"},
        ]
        self.args = dict(model=ark.DEFAULT_MODEL, allow_upload=True, min_duration_s=3,
                         max_gap_s=4, distance_threshold_cm=50)
        self.valid = {
            "observation": {"activity": "desk_work", "posture": "leaning", "evidence_frame_ids": ["f0", "f1"]},
            "vlm": {"posture": "remind", "screen_distance": "no_reminder"},
        }

    def test_official_tls_request_is_blind_and_predictions_share_one_call(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "testing"}), patch.object(ark.http.client, "HTTPSConnection") as tls:
            client = tls.return_value
            reply = client.getresponse.return_value
            reply.status = 200
            reply.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps(self.valid)},
                                                               "finish_reason": "stop"}]}).encode()
            result = ark.request_ark_review(self.frames, self.root, **self.args)
            tls.assert_called_once_with("ark.cn-beijing.volces.com", timeout=90)
            self.assertEqual(client.request.call_count, 1)
            method, path, body, headers = client.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/v3/chat/completions"))
            self.assertEqual(headers["Authorization"], "Bearer testing")
            payload = json.loads(body)
            self.assertEqual(payload["model"], ark.DEFAULT_MODEL)
            self.assertEqual(payload["response_format"]["type"], "json_object")
            self.assertEqual(payload["thinking"]["type"], "disabled")
            content = payload["messages"][0]["content"]
            self.assertEqual(json.loads(content[1]["text"]), {"id": "f0", "t_s": 0})
            self.assertEqual(json.loads(content[3]["text"]), {"id": "f1", "t_s": 3})
            self.assertEqual(content[2]["image_url"]["url"].split(",", 1)[1], base64.b64encode(self.png).decode())
            for private in (b"Alice", b"geometry-zero", b"ground_truth.png", b"1001", b"debug_secret"):
                self.assertNotIn(private, body)
            self.assertEqual(result["vlm"], self.valid["vlm"])
            self.assertEqual(result["observation"]["evidence_frame_ids"], [f["id"] for f in self.frames])
            client.close.assert_called_once()

    def test_consent_key_policy_and_paths_checked_before_request(self):
        with patch.object(ark.http.client, "HTTPSConnection") as tls:
            for overrides, key in (({"allow_upload": False}, "testing"), ({}, ""),
                                   ({}, "sensitive\nkey"), ({"distance_threshold_cm": float("nan")}, "testing")):
                with self.subTest(overrides=overrides), patch.dict(os.environ, {"ARK_API_KEY": key}):
                    with self.assertRaises(ValueError) as error:
                        ark.request_ark_review(self.frames, self.root, **{**self.args, **overrides})
                    self.assertNotIn("sensitive", str(error.exception))
            self.frames[0]["image"] = "../private.png"
            with patch.dict(os.environ, {"ARK_API_KEY": "testing"}), self.assertRaises(ValueError):
                ark.request_ark_review(self.frames, self.root, **self.args)
            tls.assert_not_called()

    def test_invalid_observations_and_decisions_rejected(self):
        for altered in (
            {**self.valid, "observation": {**self.valid["observation"], "evidence_frame_ids": ["unseen"]}},
            {**self.valid, "vlm": {"distance_cm": 40, **self.valid["vlm"]}},
            {**self.valid, "vlm": {**self.valid["vlm"], "posture": "bad"}},
            {**self.valid, "observation": {"activity": "unknown", "posture": "unknown", "evidence_frame_ids": []}},
        ):
            with self.subTest(altered=altered), self.assertRaises(ValueError):
                ark.validate_ark_review(altered, {"f0", "f1"})

    def test_failures_do_not_retry_or_return_geometry_as_visual_output(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "testing"}):
            for status, raw in ((307, b""), (401, b""), (429, b""), (200, b"not-json"),
                                (200, json.dumps({"choices": [{"finish_reason": "length"}]}).encode())):
                with self.subTest(status=status, raw=raw), patch.object(ark.http.client, "HTTPSConnection") as tls:
                    client = tls.return_value
                    response = client.getresponse.return_value
                    response.status, response.read.return_value = status, raw
                    with self.assertRaises(ValueError):
                        ark.request_ark_review(self.frames, self.root, **self.args)
                    self.assertEqual(client.request.call_count, 1)
                    client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
