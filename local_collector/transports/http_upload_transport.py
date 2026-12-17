"""LAN-only FastAPI file upload server for Android browsers."""

from __future__ import annotations

import html
import os
import socket
import threading
from typing import Any

from healthdesk_agent.web_theme import apply_theme, theme_markup

from ..storage.db import SQLiteStorage
from ..storage.file_store import LocalFileStore
from .base import BaseTransport


UPLOAD_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>HealthDesk 文件上传</title><style>
body{font-family:system-ui;background:#f4f7fb;color:#172033;max-width:640px;margin:8vh auto;padding:20px}
.card{background:white;border-radius:18px;padding:28px;box-shadow:0 12px 35px #20305018}
button{background:#2867e8;color:white;border:0;border-radius:10px;padding:12px 20px;font-size:16px}
input{display:block;margin:22px 0;width:100%} small{color:#667085}
</style></head><body><div class="card"><h1>HealthDesk Local Collector</h1>
<p>选择手机上的图片、表格或文档，上传到这台电脑。</p>
<form action="/upload" method="post" enctype="multipart/form-data">
<input type="file" name="file" required><button type="submit">上传文件</button></form>
<p><small>请仅在可信的家庭或办公局域网中启用服务。</small></p></div></body></html>"""


UPLOAD_PAGE = apply_theme(UPLOAD_PAGE, "upload")
_RESULT_HEAD = (
    '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    '<title>HealthDesk 文件上传</title>' + theme_markup("upload") + '<body>'
)


def local_ip() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


class HttpUploadTransport(BaseTransport):
    def __init__(self, storage: SQLiteStorage, file_store: LocalFileStore, event_bus=None) -> None:
        super().__init__(event_bus)
        self.storage = storage
        self.file_store = file_store
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._session_id: int | None = None
        self.host = "0.0.0.0"
        self.port = 8765
        self.max_upload_bytes = int(os.getenv("MAX_UPLOAD_MB", "256")) * 1024 * 1024

    def _create_app(self):
        try:
            from fastapi import FastAPI, File, UploadFile
            from fastapi.responses import HTMLResponse
        except ImportError as exc:
            raise RuntimeError("缺少 FastAPI/python-multipart，请先安装 requirements.txt") from exc

        # ``from __future__ import annotations`` stores this local type as a
        # forward reference; expose it for FastAPI/Pydantic's runtime resolver.
        globals()["UploadFile"] = UploadFile

        app = FastAPI(title="HealthDesk Local Collector", docs_url=None, redoc_url=None)
        transport = self

        @app.get("/", response_class=HTMLResponse)
        async def index():
            return UPLOAD_PAGE

        @app.post("/upload", response_class=HTMLResponse)
        async def upload(file: UploadFile = File(...)):
            try:
                record = transport.file_store.save_stream(
                    file.file,
                    file.filename or "upload.bin",
                    "http_upload",
                    max_bytes=transport.max_upload_bytes,
                )
                transport.storage.insert_received_file(record, transport._session_id)
                transport.events.emit("file", record)
                transport._status("received", f"HTTP 上传成功：{record.filename}")
                safe_name = html.escape(record.filename)
                return _RESULT_HEAD + f"<h2>上传成功</h2><p>{safe_name}</p><a href='/'>继续上传</a></body></html>"
            except Exception as exc:
                transport._error(f"HTTP 文件入库失败：{exc}", exc)
                message = _RESULT_HEAD + f"<h2>上传失败</h2><p>{html.escape(str(exc))}</p></body></html>"
                return HTMLResponse(message, status_code=500)
            finally:
                await file.close()

        return app

    def start(self, host: str = "0.0.0.0", port: int = 8765) -> str:
        if self.running:
            raise RuntimeError("HTTP 上传服务已经启动")
        try:
            import uvicorn
        except ImportError as exc:
            raise RuntimeError("缺少 uvicorn，请先安装 requirements.txt") from exc
        self.host, self.port = host, int(port)
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.bind((self.host, self.port))
        except OSError as exc:
            raise RuntimeError(f"端口 {self.port} 已被占用或不可用") from exc
        finally:
            probe.close()
        app = self._create_app()
        config = uvicorn.Config(app, host=self.host, port=self.port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._session_id = self.storage.create_session("http_upload", {"host": host, "port": port})
        self._running.set()

        def serve() -> None:
            try:
                self._server.run()
            except Exception as exc:
                self._error(f"HTTP 服务启动失败：{exc}", exc)
            finally:
                self._running.clear()

        self._thread = threading.Thread(target=serve, name="collector-http", daemon=True)
        self._thread.start()
        address = f"http://{local_ip()}:{self.port}/"
        self._status("serving", f"HTTP 上传服务已启动：{address}", address=address)
        return address

    def stop(self) -> None:
        if self._server:
            self._server.should_exit = True
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=5)
        self._server = None
        self._thread = None
        self._running.clear()
        if self._session_id:
            self.storage.finish_session(self._session_id)
            self._session_id = None
        self._status("stopped", "HTTP 上传服务已停止")
