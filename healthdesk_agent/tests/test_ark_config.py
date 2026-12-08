"""Project-local credentials, precedence and atomic writes using fake secrets only."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import ark_config as config
from scripts import check_ark_connection as check
from scripts import configure_ark as configure


class ArkConfigTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "ark_config.local.json"
        target = patch.object(config, "CONFIG_PATH", self.path)
        target.start()
        self.addCleanup(target.stop)

    def test_file_overrides_stale_environment_and_model_argument_overrides_file(self):
        config.save_local_config("local-test-secret", config.DEFAULT_MODEL)
        with patch.dict(os.environ, {"ARK_API_KEY": "bad\x16key", "ARK_MODEL": "doubao-old-model"}):
            result = config.load_settings()
            self.assertEqual(result.api_key, "local-test-secret")
            self.assertEqual(result.model, config.DEFAULT_MODEL)
            self.assertEqual(config.load_settings("ep-explicit-test").model, "ep-explicit-test")
            self.assertNotIn("local-test-secret", repr(result))

    def test_interactive_override_is_temporary_and_never_rewrites_file(self):
        config.save_local_config("local-test-secret", config.DEFAULT_MODEL)
        before = self.path.read_bytes()
        with config.temporary_api_key("interactive-test-secret"):
            self.assertEqual(config.load_settings().api_key, "interactive-test-secret")
            with config.temporary_api_key("nested-test-secret"):
                self.assertEqual(config.load_settings().api_key, "nested-test-secret")
            self.assertEqual(config.load_settings().api_key, "interactive-test-secret")
        self.assertEqual(config.load_settings().api_key, "local-test-secret")
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_or_blank_file_uses_environment(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "environment-test-secret", "ARK_MODEL": "ep-env-test"}):
            self.assertEqual(config.load_settings().api_key, "environment-test-secret")
            self.path.write_text('{"ARK_API_KEY":"", "ARK_MODEL":""}', encoding="utf-8-sig")
            self.assertEqual(config.load_settings().model, "ep-env-test")

    def test_invalid_files_are_rejected_without_secret_values_in_error(self):
        bad = ('{"ARK_API_KEY":"private-secret",',
               '{"ARK_API_KEY":"private-secret", "unexpected":"private-secret"}',
               '{"ARK_API_KEY":123}', '{"ARK_MODEL":"private-secret"}',
               '{"ARK_API_KEY":"bad secret"}')
        for text in bad:
            with self.subTest(case=text[:16]):
                self.path.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError) as exc:config.load_settings()
                self.assertNotIn("private-secret", str(exc.exception))
                self.assertNotIn("bad secret", str(exc.exception))

    def test_failed_atomic_replace_keeps_original_and_cleans_temp(self):
        config.save_local_config("original-test-secret", config.DEFAULT_MODEL)
        before = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("test write error")):
            with self.assertRaises(OSError):config.save_local_config("new-test-secret", config.DEFAULT_MODEL)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob(".ark_config.*.tmp")), [])

    def test_save_command_uses_calling_terminal_without_echoing_key(self):
        output = StringIO()
        with patch.dict(os.environ, {"ARK_API_KEY": "environment-test-secret"}), redirect_stdout(output):
            self.assertEqual(configure.main(["--from-env", "--model", config.DEFAULT_MODEL]), 0)
        self.assertEqual(config.read_local_config()["ARK_API_KEY"], "environment-test-secret")
        self.assertNotIn("environment-test-secret", output.getvalue())

    def test_invalid_environment_is_not_saved(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "bad\x16key"}), redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):configure.main(["--from-env"])
        self.assertFalse(self.path.exists())

    def test_connection_uses_saved_key_and_model_without_touching_environment(self):
        config.save_local_config("file-test-secret", "ep-file-test")
        with patch.dict(os.environ, {"ARK_API_KEY": "stale\x16key"}), \
                patch.object(check.http.client, "HTTPSConnection") as tls:
            response = tls.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"choices":[{"message":{"content":"OK"}}]}'
            result = check.check_connection()
            self.assertTrue(result["ok"])
            args = tls.return_value.request.call_args.args
            self.assertEqual(args[3]["Authorization"], "Bearer file-test-secret")
            self.assertEqual(json.loads(args[2])["model"], "ep-file-test")
            self.assertEqual(os.environ["ARK_API_KEY"], "stale\x16key")


if __name__ == "__main__":
    unittest.main()
