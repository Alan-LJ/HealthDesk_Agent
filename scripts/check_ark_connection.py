"""Check the current terminal's Doubao credentials with text only; never print the key."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import getpass
import http.client
import json
import math
import os
from pathlib import Path
import re
import sys
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.ark_config import load_settings, temporary_api_key

if __package__:
    from .ark_desk_vision import ARK_HOST, ARK_PATH, DEFAULT_MODEL, MAX_RESPONSE_BYTES
else:
    from ark_desk_vision import ARK_HOST, ARK_PATH, DEFAULT_MODEL, MAX_RESPONSE_BYTES


def _valid_key(key):
    return bool(key) and key.isascii() and key.isprintable() and not any(c.isspace() for c in key)


ARK_ERROR_HINTS = {
    "ModelNotOpen": "当前账号尚未开通该模型，请在方舟控制台开通对应模型服务。",
    "InvalidEndpointOrModel.NotFound": "模型或接入点不存在，或当前账号无权访问。请从当前账号控制台的 API 示例复制 model 字段。",
    "InvalidEndpointOrModel.ModelIDAccessDisabled": "当前账号不允许直接使用 Model ID，请改用当前账号有权限的自定义推理接入点 ID（ep- 开头）。",
    "PathNotFound": "服务未识别 API 路径，请核对密钥适用的服务入口与当前请求地址。",
    "InvalidAction": "服务未识别请求方法或路径，请核对密钥适用的服务入口与当前请求地址。",
}


def provider_error_details(raw, api_key):
    """Expose bounded error codes, never the provider's raw message, account ID or key."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, UnicodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    error = data.get("error")
    code = error.get("code") if isinstance(error, dict) else data.get("code")
    if (not isinstance(code, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,119}", code)
            or (api_key and api_key in code)):
        return {}
    result = {"provider_error_code": code}
    if code in ARK_ERROR_HINTS:
        result["hint"] = ARK_ERROR_HINTS[code]
    return result


@contextmanager
def prompted_ark_key(*, dialog=False):
    """Use a hidden, freshly entered key for this process; restore inherited state afterwards."""
    if dialog:
        if __package__:
            from .ark_key_dialog import read_ark_key_dialog
        else:
            from ark_key_dialog import read_ark_key_dialog
        key = read_ark_key_dialog().strip()
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                key = getpass.getpass("请输入火山方舟 API Key（隐藏输入，只粘贴密钥本身）：").strip()
            except getpass.GetPassWarning:
                raise ValueError("当前窗口不支持隐藏输入，请改用 --key-dialog 密码窗口。") from None
    if "\x16" in key:
        raise ValueError("检测到 Ctrl+V 控制字符，请重新运行，并使用终端粘贴菜单或 Shift+Insert 粘贴密钥。")
    if not _valid_key(key):
        raise ValueError("输入的 Key 仍含空白、控制字符或非英文字符，请重新从方舟控制台复制密钥本身。")
    with temporary_api_key(key):
        yield


def check_connection(model=None, timeout=20.):
    try:
        settings = load_settings(model)
    except ValueError:
        return {"ok": False, "reason": "invalid_local_config", "hint": "请检查项目根目录 ark_config.local.json 的格式。"}
    key, model = settings.api_key, settings.model
    if not key:
        return {"ok": False, "reason": "missing_api_key", "hint": "请填写项目根目录 ark_config.local.json，或在当前终端配置 ARK_API_KEY。"}
    if not _valid_key(key):
        hint = ("Key 中检测到 Ctrl+V 控制字符，请使用 --prompt-key 并通过终端粘贴菜单或 Shift+Insert 重新输入。"
                if "\x16" in key else "当前进程中的 Key 含不可用字符，请在当前终端重新粘贴方舟 API Key。")
        return {"ok": False, "reason": "invalid_key_format", "hint": hint}
    if not isinstance(model, str) or not re.fullmatch(r"(?:doubao-|ep-)[A-Za-z0-9_.-]+", model):
        return {"ok": False, "reason": "invalid_model_id", "hint": "请使用豆包模型 ID 或 ep- 开头的方舟接入点 ID。"}
    if not math.isfinite(timeout) or not 1 <= timeout <= 60:
        raise ValueError("timeout must be between 1 and 60 seconds")
    body = json.dumps({"model": model, "max_tokens": 32, "thinking": {"type": "disabled"},
                       "messages": [{"role": "user", "content": "Reply with OK."}]}).encode("utf-8")
    connection = http.client.HTTPSConnection(ARK_HOST, timeout=timeout)
    try:
        connection.request("POST", ARK_PATH, body, {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        response = connection.getresponse()
        if response.status != 200:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            details = provider_error_details(raw, key) if isinstance(raw, bytes) and len(raw) <= MAX_RESPONSE_BYTES else {}
            hints = {400: "请求参数不被当前模型支持。", 401: "鉴权失败，请核对是否为火山方舟 API Key。",
                     403: "请检查 Key 权限和模型开通状态。", 404: "请结合具体错误码核对模型、账号权限和服务入口。",
                     429: "请求受限，请检查限流与账户额度。"}
            return {"ok": False, "reason": "http_error", "http_status": response.status,
                    "model_requested": model, "api_url": f"https://{ARK_HOST}{ARK_PATH}", "images_sent": 0,
                    "hint": hints.get(response.status, "方舟请求未完成，请稍后检查服务状态。"), **details}
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            return {"ok": False, "reason": "oversized_response"}
        try:
            data = json.loads(raw)
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("missing text")
        except (ValueError, KeyError, IndexError, TypeError):
            return {"ok": False, "reason": "invalid_response"}
        return {"ok": True, "model_requested": model, "http_status": 200,
                "images_sent": 0, "hint": "豆包文本连接验证成功，可以继续验证单片段图片输入。"}
    except (OSError, http.client.HTTPException) as exc:
        return {"ok": False, "reason": "network_error", "error_type": type(exc).__name__,
                "hint": "连接失败，请检查网络。"}
    finally:
        connection.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="Override project-local ARK_MODEL")
    parser.add_argument("--timeout-s", type=float, default=20.)
    key_input = parser.add_mutually_exclusive_group()
    key_input.add_argument("--prompt-key", action="store_true", help="Read a fresh hidden key instead of the inherited environment value")
    key_input.add_argument("--key-dialog", action="store_true", help="Read the key in a masked window with a Paste button")
    args = parser.parse_args(argv)
    try:
        with prompted_ark_key(dialog=args.key_dialog) if args.prompt_key or args.key_dialog else nullcontext():
            result = check_connection(args.model, args.timeout_s)
    except (KeyboardInterrupt, EOFError):
        print("\n验证已取消。")
        return 130
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
