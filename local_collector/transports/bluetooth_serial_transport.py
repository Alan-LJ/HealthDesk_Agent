"""Line-oriented Bluetooth SPP/virtual COM transport."""

from __future__ import annotations

import threading
from typing import Any

from ..parsers.csv_line_parser import CsvLineParser
from ..parsers.json_line_parser import JsonLineParser
from ..storage.db import SQLiteStorage
from ..storage.models import RawPacket, utc_now_iso
from .base import BaseTransport


class BluetoothSerialTransport(BaseTransport):
    def __init__(self, storage: SQLiteStorage, event_bus=None) -> None:
        super().__init__(event_bus)
        self.storage = storage
        self.json_parser = JsonLineParser()
        self.csv_parser = CsvLineParser()
        self._serial: Any = None
        self._thread: threading.Thread | None = None
        self._session_id: int | None = None

    @staticmethod
    def list_ports() -> list[dict[str, str]]:
        try:
            from serial.tools import list_ports
        except ImportError as exc:
            raise RuntimeError("缺少 pyserial，请先安装 requirements.txt") from exc
        return [
            {"device": port.device, "description": port.description or "", "hwid": port.hwid or ""}
            for port in list_ports.comports()
        ]

    def start(self, port: str, baudrate: int = 9600) -> None:
        try:
            import serial
        except ImportError as exc:
            raise RuntimeError("缺少 pyserial，请先安装 requirements.txt") from exc
        if self.running:
            raise RuntimeError("串口已经连接")
        self._serial = serial.Serial(port=port, baudrate=int(baudrate), timeout=0.5)
        self._session_id = self.storage.create_session("bluetooth_serial", {"port": port, "baudrate": baudrate})
        self._running.set()
        self._thread = threading.Thread(target=self._read_loop, name="collector-spp", daemon=True)
        self._thread.start()
        self._status("connected", f"串口已连接：{port} @ {baudrate}")

    def _read_loop(self) -> None:
        while self.running:
            try:
                payload = self._serial.readline()
                if payload:
                    self._handle_line(payload)
            except Exception as exc:
                if self.running:
                    self._error(f"串口读取失败：{exc}", exc)
                break
        self._running.clear()

    def _handle_line(self, payload: bytes) -> None:
        text = payload.decode("utf-8", errors="replace").strip()
        parsed = self.json_parser.parse(text)
        parser_name = self.json_parser.name if parsed is not None else "raw_text"
        sample = self.json_parser.to_sensor_sample(parsed) if parsed is not None else None
        if parsed is None:
            parsed = self.csv_parser.parse(text)
            if parsed is not None:
                parser_name = self.csv_parser.name
                sample = self.csv_parser.to_sensor_sample(parsed)
        packet = RawPacket(
            source_type="bluetooth_serial",
            timestamp=utc_now_iso(),
            payload_hex=payload.hex(),
            payload_text=text,
            payload_len=len(payload),
            channel=getattr(self._serial, "port", None),
            parser_name=parser_name,
            parsed_json=parsed,
        )
        self.storage.insert_raw_packet(packet, self._session_id)
        self.events.emit("packet", packet)
        if sample:
            self.storage.insert_sensor_sample(sample, self._session_id)
            self.events.emit("sensor_sample", sample)

    def stop(self) -> None:
        self._running.clear()
        if self._serial:
            try:
                self._serial.close()
            finally:
                self._serial = None
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        self._thread = None
        if self._session_id:
            self.storage.finish_session(self._session_id)
            self._session_id = None
        self._status("stopped", "串口已断开")

