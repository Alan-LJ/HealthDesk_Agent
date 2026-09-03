"""Application entry point: ``python -m local_collector.app``."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path


COLLECTOR_INSTANCE_SERVER = "HealthDesk-Local-Data-Collector-v1"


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
    parser.add_argument(
        "--enable-agent-push",
        action="store_true",
        help="Push normalized sensor features to the local HealthDesk Agent API",
    )
    args = parser.parse_args(argv)
    configure_logging(Path(args.data_dir) / "logs")
    try:
        from PySide6.QtNetwork import QLocalServer, QLocalSocket
        from PySide6.QtWidgets import QApplication
        from .ui.main_window import MainWindow
    except ImportError as exc:
        print("无法启动桌面 UI：缺少 PySide6。请先运行 pip install -r requirements.txt", file=sys.stderr)
        logging.getLogger(__name__).exception("UI dependency missing")
        return 2

    app = QApplication(sys.argv[:1])
    app.setApplicationName("HealthDesk Local Data Collector")
    app.setOrganizationName("HealthDesk")

    def notify_existing_instance(timeout_ms: int = 800) -> bool:
        socket = QLocalSocket()
        socket.connectToServer(COLLECTOR_INSTANCE_SERVER)
        if not socket.waitForConnected(timeout_ms):
            return False
        socket.write(b"show")
        socket.flush()
        socket.waitForBytesWritten(timeout_ms)
        socket.disconnectFromServer()
        return True

    if notify_existing_instance():
        logging.getLogger(__name__).info("Collector already running; activation requested")
        return 0

    # A previous abnormal exit may leave a stale local-server endpoint.
    QLocalServer.removeServer(COLLECTOR_INSTANCE_SERVER)
    instance_server = QLocalServer(app)
    if not instance_server.listen(COLLECTOR_INSTANCE_SERVER):
        # Cover the race where another process became primary after our first probe.
        if notify_existing_instance():
            return 0
        logging.getLogger(__name__).error(
            "Unable to create Collector single-instance server: %s",
            instance_server.errorString(),
        )
        return 3

    window = MainWindow(
        args.data_dir,
        enable_agent_push=args.enable_agent_push,
    )

    def activate_window() -> None:
        while instance_server.hasPendingConnections():
            connection = instance_server.nextPendingConnection()
            connection.disconnectFromServer()
            connection.deleteLater()
        window.showNormal()
        window.show()
        window.raise_()
        window.activateWindow()

    instance_server.newConnection.connect(activate_window)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
