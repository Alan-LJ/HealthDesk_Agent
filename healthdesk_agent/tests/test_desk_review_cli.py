"""Tests for clip provenance and the local multi-image chat interface."""
import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import review_desk_clip as cli


class TestLocalVisionReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
            "/x8AAwMCAO+aUBsAAAAASUVORK5CYII="
        )
        (self.root / "camera.png").write_bytes(png)
        self.frames = [
            {"id": "a", "t_s": 0, "posture": {"score": 19}, "image": "camera.png"},
            {"id": "b", "t_s": 2, "posture": {"score": 23}, "image": "camera.png"},
        ]
        self.labels = {"activity": "screen_work", "posture": "leaning", "evidence_frame_ids": ["a", "b"]}

    def test_replay_from_another_directory_has_no_app_dependencies(self):
        manifest = self.root / "sample.json"
        manifest.write_text(json.dumps({"frames": self.frames, "observation": self.labels}), encoding="utf-8")
        command = [sys.executable, "-S", str(Path(cli.__file__).resolve()), str(manifest)]
        run = subprocess.run(command, cwd=self.root, capture_output=True, check=True, encoding="utf-8")
        report = json.loads(run.stdout)
        self.assertEqual(report["observation_source"], "recorded")
        self.assertIsNone(report["model"])
        self.assertEqual(report["observation"], self.labels)
        self.assertEqual(report["review"]["screen_distance"]["decision"], "abstain")

    def test_local_model_receives_only_pixels_ids_times_and_prompt(self):
        with patch.object(cli.http.client, "HTTPConnection") as connection:
            http = connection.return_value
            reply = http.getresponse.return_value
            reply.status = 200
            reply.read.return_value = json.dumps({
                "choices": [{"message": {"content": json.dumps(self.labels)}}],
            }).encode()
            result = cli.request_observation(self.frames, self.root, "http://localhost:8000/v1", "vision")
            connection.assert_called_once_with("127.0.0.1", 8000, timeout=60)
            method, route, body, headers = http.request.call_args.args
            self.assertEqual((method, route), ("POST", "/v1/chat/completions"))
            self.assertEqual(headers["Content-Type"], "application/json")
            content = json.loads(body)["messages"][0]["content"]
            self.assertEqual(len(content), 5)
            self.assertEqual(json.loads(content[1]["text"]), {"id": "a", "t_s": 0})
            self.assertEqual(json.loads(content[3]["text"]), {"id": "b", "t_s": 2})
            self.assertTrue(content[2]["image_url"]["url"].startswith("data:image/png;base64,"))
            self.assertEqual(result, self.labels)
            http.close.assert_called_once()

    def test_local_endpoint_rejects_ambiguous_and_remote_targets(self):
        for url in ("http://example.org/v1", "http://192.168.1.5/v1", "http://user@localhost/v1",
                    "http://127.0.0.1/v1?url=offsite", "file:///camera.png", "http://127.0.0.1/other"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                cli.local_endpoint(url)
        self.assertEqual(cli.local_endpoint("http://[::1]/v1"), ("::1", 80))

    def test_redirect_does_not_resend_clip(self):
        with patch.object(cli.http.client, "HTTPConnection") as connection:
            http = connection.return_value
            http.getresponse.return_value.status = 307
            with self.assertRaisesRegex(ValueError, "HTTP 307"):
                cli.request_observation(self.frames, self.root, "http://127.0.0.1", "vision")
            self.assertEqual(http.request.call_count, 1)
            http.close.assert_called_once()

    def test_bad_entity_and_uncited_or_extra_field_rejected(self):
        for change in ({"activity": "diagnosis"}, {"evidence_frame_ids": ["z"]},
                       {"evidence_frame_ids": ["b", "b"]}, {"distance_cm": 45},
                       {"evidence_frame_ids": []}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                cli.validate_observation({**self.labels, **change}, {"a", "b"})

    def test_manifest_timestamps_and_duplicate_ids(self):
        path = self.root / "manifest.json"
        for change in ({"id": "a"}, {"t_s": 0}, {"t_s": float("nan")}, {"posture": "wrong"}):
            frames = [self.frames[0], {**self.frames[1], **change}]
            path.write_text(json.dumps({"frames": frames}), encoding="utf-8")
            with self.subTest(change=change), self.assertRaises(ValueError):
                cli.read_manifest(path)

    def test_image_path_and_image_count_bounds(self):
        with self.assertRaisesRegex(ValueError, "inside the manifest"):
            cli.request_observation([{**self.frames[0], "image": "../outside.png"}],
                                    self.root, "http://127.0.0.1", "vision")
        with self.assertRaisesRegex(ValueError, "1 to 8"):
            cli.request_observation(self.frames * 5, self.root, "http://127.0.0.1", "vision")


if __name__ == "__main__":
    unittest.main()
