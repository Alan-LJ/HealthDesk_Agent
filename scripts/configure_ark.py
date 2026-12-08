"""Save Ark Key and Model to the ignored configuration in this project's root."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.ark_config import DEFAULT_MODEL, CONFIG_PATH, save_local_config, valid_api_key


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-env", action="store_true", required=True,
                        help="Save ARK_API_KEY from this terminal without printing it")
    parser.add_argument("--model", default=(os.getenv("ARK_MODEL") or DEFAULT_MODEL).strip())
    args = parser.parse_args(argv)
    key = (os.getenv("ARK_API_KEY") or "").strip()
    if not valid_api_key(key):
        parser.exit(2, "当前终端的 ARK_API_KEY 为空或格式不正确。可直接编辑项目根目录的 ark_config.local.json。\n")
    try:
        path = save_local_config(key, args.model)
    except (OSError, ValueError):
        parser.exit(2, "保存配置失败，请检查目录写入权限及 Model 格式；密钥未输出。\n")
    print(f"已保存项目配置：{path}\n以后自动读取文件，无需弹窗或重新设置终端变量。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
