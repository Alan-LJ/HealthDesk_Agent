"""Project-local Ark configuration. Secret values never appear in repr or diagnostics."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import tempfile

DEFAULT_MODEL = "doubao-seed-2-1-turbo-260628"
CONFIG_PATH = Path(__file__).resolve().parents[1] / "ark_config.local.json"
_KEY_OVERRIDE = ContextVar("hda_ark_interactive_key", default=None)


@dataclass(frozen=True)
class ArkSettings:
    api_key: str = field(repr=False)
    model: str


def valid_api_key(value):
    return isinstance(value, str) and 1 <= len(value) <= 4096 and value.isascii() and value.isprintable() and not any(c.isspace() for c in value)


def valid_model(value):
    return isinstance(value, str) and len(value) <= 200 and re.fullmatch(r"(?:doubao-|ep-)[A-Za-z0-9_.-]+", value) is not None


def read_local_config(path=None):
    path = Path(path) if path is not None else CONFIG_PATH
    if not path.exists():
        return {}
    try:
        with path.open("rb") as stream:
            raw = stream.read(16385)
        if len(raw) > 16384:
            raise ValueError()
        data = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(data, dict) or set(data) - {"ARK_API_KEY", "ARK_MODEL"}:
            raise ValueError()
        if any(not isinstance(v, str) for v in data.values()):
            raise ValueError()
        values = {k: v.strip() for k, v in data.items()}
        if values.get("ARK_API_KEY") and not valid_api_key(values["ARK_API_KEY"]):
            raise ValueError()
        if values.get("ARK_MODEL") and not valid_model(values["ARK_MODEL"]):
            raise ValueError()
        return values
    except (OSError, ValueError, UnicodeError):
        raise ValueError("ark_config.local.json 无法读取或格式不正确，请检查 JSON、ARK_API_KEY 和 ARK_MODEL 字段。") from None


def load_settings(model=None):
    local = read_local_config()
    key = _KEY_OVERRIDE.get()
    if key is None:
        key = local.get("ARK_API_KEY") or (os.getenv("ARK_API_KEY") or "").strip()
    chosen = model or local.get("ARK_MODEL") or (os.getenv("ARK_MODEL") or "").strip() or DEFAULT_MODEL
    return ArkSettings(key, chosen)


@contextmanager
def temporary_api_key(key):
    token = _KEY_OVERRIDE.set(key)
    previous = os.environ.get("ARK_API_KEY")
    os.environ["ARK_API_KEY"] = key
    try:
        yield
    finally:
        _KEY_OVERRIDE.reset(token)
        if previous is None:
            os.environ.pop("ARK_API_KEY", None)
        else:
            os.environ["ARK_API_KEY"] = previous


def save_local_config(api_key, model, path=None):
    if not valid_api_key(api_key) or not valid_model(model):
        raise ValueError("Key 或 Model 格式不正确，未保存配置。")
    path = Path(path) if path is not None else CONFIG_PATH
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".ark_config.", suffix=".tmp", delete=False) as stream:
            temp_path = Path(stream.name)
            json.dump({"ARK_API_KEY": api_key, "ARK_MODEL": model}, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return path
