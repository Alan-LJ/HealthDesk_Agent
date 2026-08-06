"""Environment-variable helpers for optional desktop-pet integrations."""

from __future__ import annotations

import os
from typing import Any

try:
    import winreg
except ImportError:  # pragma: no cover - only relevant outside Windows
    winreg = None  # type: ignore[assignment]


def _clean_environment_value(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def read_environment_variable(name: str) -> str:
    """Read an environment variable, including persisted Windows values.

    ``setx`` writes to the registry but does not update the process that ran it.
    Reading the user/machine registry as a fallback lets a child app launched
    from that same terminal see the newly persisted value without exposing it.
    """

    variable_name = str(name).strip()
    if not variable_name:
        return ""

    process_value = _clean_environment_value(os.getenv(variable_name))
    if process_value:
        return process_value

    if os.name != "nt" or winreg is None:
        return ""

    locations = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
        ),
    )
    for root, subkey in locations:
        try:
            with winreg.OpenKey(root, subkey) as key:
                value, _ = winreg.QueryValueEx(key, variable_name)
        except (FileNotFoundError, OSError):
            continue
        cleaned = _clean_environment_value(value)
        if cleaned:
            return cleaned
    return ""
