from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from healthdesk_agent import pet_environment as environment


class EnvironmentVariableTests(unittest.TestCase):
    def test_process_value_takes_priority(self) -> None:
        with patch.object(environment.os, "getenv", return_value=" process-key "):
            self.assertEqual(
                environment.read_environment_variable("DASHSCOPE_API_KEY"),
                "process-key",
            )

    def test_windows_user_registry_is_used_after_setx(self) -> None:
        fake_registry = MagicMock()
        fake_registry.HKEY_CURRENT_USER = object()
        fake_registry.HKEY_LOCAL_MACHINE = object()
        fake_registry.QueryValueEx.return_value = (" persisted-key ", 1)

        with (
            patch.object(environment.os, "getenv", return_value=None),
            patch.object(environment.os, "name", "nt"),
            patch.object(environment, "winreg", fake_registry),
        ):
            self.assertEqual(
                environment.read_environment_variable("DASHSCOPE_API_KEY"),
                "persisted-key",
            )
            fake_registry.OpenKey.assert_called_once_with(
                fake_registry.HKEY_CURRENT_USER,
                "Environment",
            )

    def test_missing_value_returns_empty_string(self) -> None:
        fake_registry = MagicMock()
        fake_registry.HKEY_CURRENT_USER = object()
        fake_registry.HKEY_LOCAL_MACHINE = object()
        fake_registry.OpenKey.side_effect = FileNotFoundError

        with (
            patch.object(environment.os, "getenv", return_value=""),
            patch.object(environment.os, "name", "nt"),
            patch.object(environment, "winreg", fake_registry),
        ):
            self.assertEqual(
                environment.read_environment_variable("DASHSCOPE_API_KEY"),
                "",
            )
