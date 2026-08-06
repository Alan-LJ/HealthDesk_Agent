"""Application entry point: ``python -m local_collector.app``."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path


def configure_logging(log_dir: str | Path) -> None:
    directory = Path(log_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(directory / "local_collector.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HealthDesk Local Data Collector")
    parser.add_argument("--data-dir", default="data", help="SQLite、接收文件和日志的目录")
    args = parser.parse_args(argv)
    configure_logging(Path(args.data_dir) / "logs")
    try:
        from PySide6.QtWidgets import QApplication
        from .ui.main_window import MainWindow
    except ImportError as exc:
        print("无法启动桌面 UI：缺少 PySide6。请先运行 pip install -r requirements.txt", file=sys.stderr)
        logging.getLogger(__name__).exception("UI dependency missing")
        return 2

    app = QApplication(sys.argv[:1])
    app.setApplicationName("HealthDesk Local Data Collector")
    app.setOrganizationName("HealthDesk")
    window = MainWindow(args.data_dir)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

