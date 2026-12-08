"""Credential diagnostics must not expose credentials or send images."""
import json
import os
import unittest
import warnings
from unittest.mock import patch

from scripts import check_ark_connection as check


class ArkConnectionTests(unittest.TestCase):
    def setUp(self):
        config = patch("scripts.ark_config.read_local_config", return_value={})
        config.start()
        self.addCleanup(config.stop)

    def test_hidden_key_replaces_stale_value_for_scope_and_restores_it_on_failure(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "old\x01key"}), \
                patch.object(check.getpass, "getpass", return_value="fresh-test-key"):
            with self.assertRaises(RuntimeError):
                with check.prompted_ark_key():
                    self.assertEqual(os.environ["ARK_API_KEY"], "fresh-test-key")
                    raise RuntimeError("end operation")
            self.assertEqual(os.environ["ARK_API_KEY"], "old\x01key")

    def test_hidden_key_does_not_persist_when_no_inherited_key_exists(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch.object(check.getpass, "getpass", return_value="fresh-test-key"):
            with check.prompted_ark_key():
                self.assertEqual(os.environ["ARK_API_KEY"], "fresh-test-key")
            self.assertNotIn("ARK_API_KEY", os.environ)

    def test_ctrl_v_input_explains_how_to_paste_without_echoing_the_input(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "\x16"}):
            self.assertIn("Shift+Insert", check.check_connection(check.DEFAULT_MODEL)["hint"])
        with patch.object(check.getpass, "getpass", return_value="\x16"), self.assertRaisesRegex(ValueError, "Shift\\+Insert"):
            with check.prompted_ark_key():self.fail("must not accept Ctrl+V as a key")

    def test_unhidden_fallback_and_invalid_input_are_rejected(self):
        def warning_fallback(_prompt):
            warnings.warn("cannot hide", check.getpass.GetPassWarning)
            self.fail("must stop before reading an echoed key")
        for method in (warning_fallback, lambda _: "bad\x01key"):
            with patch.dict(os.environ, {"ARK_API_KEY": "old-key"}), \
                    patch.object(check.getpass, "getpass", side_effect=method):
                with self.assertRaises(ValueError):
                    with check.prompted_ark_key():self.fail("must not enter operation")
                self.assertEqual(os.environ["ARK_API_KEY"], "old-key")

    def test_bad_credentials_never_make_requests_or_echo_key(self):
        for key in ("", "key\x01secret", "key secret", "非ASCII密钥"):
            with self.subTest(key_present=bool(key)), patch.dict(os.environ, {"ARK_API_KEY": key}), \
                    patch.object(check.http.client, "HTTPSConnection") as tls:
                result = check.check_connection(check.DEFAULT_MODEL)
                self.assertFalse(result["ok"])
                tls.assert_not_called()
                if key:self.assertNotIn(key, json.dumps(result, ensure_ascii=False))

    def test_successful_check_sends_only_bounded_text(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "test-key"}), patch.object(check.http.client, "HTTPSConnection") as tls:
            client = tls.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode()
            result = check.check_connection(check.DEFAULT_MODEL)
            self.assertTrue(result["ok"])
            self.assertEqual(result["images_sent"], 0)
            body = json.loads(client.request.call_args.args[2])
            self.assertEqual(body["messages"], [{"role": "user", "content": "Reply with OK."}])
            self.assertEqual(body["max_tokens"], 32)
            client.close.assert_called_once()
            self.assertNotIn("test-key", json.dumps(result))

    def test_http_errors_are_sanitized_and_close_connection(self):
        for status in (400, 401, 403, 404, 429, 500):
            with self.subTest(status=status), patch.dict(os.environ, {"ARK_API_KEY": "test-key"}), \
                    patch.object(check.http.client, "HTTPSConnection") as tls:
                client = tls.return_value
                client.getresponse.return_value.status = status
                result = check.check_connection(check.DEFAULT_MODEL)
                self.assertEqual(result["http_status"], status)
                self.assertFalse(result["ok"])
                client.close.assert_called_once()

    def test_404_codes_distinguish_activation_permission_and_path_without_raw_message(self):
        for code in check.ARK_ERROR_HINTS:
            with self.subTest(code=code), patch.dict(os.environ, {"ARK_API_KEY": "test-key"}), \
                    patch.object(check.http.client, "HTTPSConnection") as tls:
                response = tls.return_value.getresponse.return_value
                response.status = 404
                response.read.return_value = json.dumps({"error": {"code": code,
                    "message": "private account 123456789 and test-key"}}).encode()
                result = check.check_connection(check.DEFAULT_MODEL)
                self.assertEqual(result["provider_error_code"], code)
                self.assertEqual(result["hint"], check.ARK_ERROR_HINTS[code])
                self.assertEqual(result["images_sent"], 0)
                self.assertNotIn("private account", json.dumps(result))
                self.assertNotIn("123456789", json.dumps(result))
                self.assertNotIn("test-key", json.dumps(result))

    def test_unstructured_or_oversized_error_body_does_not_escape(self):
        bodies = (b"404 page not found", b"x" * (check.MAX_RESPONSE_BYTES + 1),
                  json.dumps({"error": {"code": "test-key", "message": "private"}}).encode())
        for raw in bodies:
            with self.subTest(size=len(raw)), patch.dict(os.environ, {"ARK_API_KEY": "test-key"}), \
                    patch.object(check.http.client, "HTTPSConnection") as tls:
                response = tls.return_value.getresponse.return_value
                response.status, response.read.return_value = 404, raw
                result = check.check_connection(check.DEFAULT_MODEL)
                self.assertEqual(result["http_status"], 404)
                self.assertNotIn("provider_error_code", result)
                self.assertNotIn("test-key", json.dumps(result))

    def test_network_failures_and_invalid_models_do_not_leak_provider_messages(self):
        with patch.dict(os.environ, {"ARK_API_KEY": "test-key"}), patch.object(check.http.client, "HTTPSConnection") as tls:
            result = check.check_connection("not-a-model")
            self.assertEqual(result["reason"], "invalid_model_id")
            tls.assert_not_called()
            tls.return_value.request.side_effect = TimeoutError("private provider details")
            result = check.check_connection(check.DEFAULT_MODEL)
            self.assertEqual(result["reason"], "network_error")
            self.assertNotIn("private provider", json.dumps(result))
            tls.return_value.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
