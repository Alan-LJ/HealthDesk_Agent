"""Failure-tolerant publisher for normalized HealthDesk Agent feature envelopes."""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from typing import Any

from ..storage.models import EnvironmentReading, VitalTrend


class HealthDeskApiClient:
    def __init__(
        self,
        base_url: str | None = None,
        interval_sec: float | None = None,
        on_status: Callable[[bool, str], None] | None = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("HEALTHDESK_AGENT_API", "http://127.0.0.1:8000")).rstrip("/")
        self.interval_sec = float(interval_sec or os.getenv("PUSH_INTERVAL_SEC", "5"))
        self.on_status = on_status
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sequence = 0
        self._last_sent: dict[tuple[str, str], str] = {}
        self._lock = threading.Lock()
        self.log = logging.getLogger(__name__)

    @property
    def enabled_by_environment(self) -> bool:
        return os.getenv("ENABLE_PUSH_TO_AGENT", "false").strip().lower() in {"1", "true", "yes", "on"}

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _next_sequence(self) -> int:
        with self._lock:
            self._sequence += 1
            return self._sequence

    def feature_envelope(self, item: VitalTrend | EnvironmentReading | dict[str, Any]) -> dict[str, Any]:
        if isinstance(item, dict):
            return item
        if isinstance(item, VitalTrend):
            return {
                "schema_version": "1.0",
                "sensor_id": item.source,
                "sensor_kind": "ppg_vital",
                "observed_at": item.last_update_time,
                "sequence": self._next_sequence(),
                "quality": item.signal_quality,
                "confidence": item.confidence,
                "payload": item.model_dump(),
            }
        if isinstance(item, EnvironmentReading):
            return {
                "schema_version": "1.0",
                "sensor_id": item.device_address or item.source,
                "sensor_kind": "environment",
                "observed_at": item.last_update_time,
                "sequence": self._next_sequence(),
                "quality": item.signal_quality,
                "confidence": item.confidence,
                "payload": item.model_dump(),
            }
        raise TypeError(f"Unsupported Agent feature type: {type(item).__name__}")

    def push_feature(
        self,
        item: VitalTrend | EnvironmentReading | dict[str, Any],
        *,
        deduplicate: bool = False,
    ) -> None:
        envelope = self.feature_envelope(item)
        deduplication_key = (str(envelope["sensor_kind"]), str(envelope["sensor_id"]))
        observed_at = str(envelope["observed_at"])
        if deduplicate:
            with self._lock:
                if self._last_sent.get(deduplication_key) == observed_at:
                    return
        data = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"{self.base_url}/api/v1/ingestion/features",
            data=data,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=4) as response:
                if not 200 <= response.status < 300:
                    raise RuntimeError(f"Agent API 返回 HTTP {response.status}")
            with self._lock:
                self._last_sent[deduplication_key] = observed_at
            self._notify(True, f"{envelope['sensor_kind']} 已推送到 Agent")
        except (OSError, urllib.error.URLError, RuntimeError) as exc:
            self.log.warning("HealthDesk Agent push failed: %s", exc)
            self._notify(False, f"Agent API 不可用：{exc}")

    def push_vital_trend(self, trend: VitalTrend) -> None:
        """Backwards-compatible entry point used by older integrations."""

        self.push_feature(trend)

    def start(self, provider: Callable[[], Any]) -> None:
        if self.running:
            return
        self._stop.clear()

        def loop() -> None:
            while not self._stop.wait(self.interval_sec):
                try:
                    value = provider()
                    items = value if isinstance(value, Iterable) and not isinstance(value, (dict, str, bytes, VitalTrend, EnvironmentReading)) else [value]
                    for item in items:
                        if item is not None:
                            self.push_feature(item, deduplicate=True)
                except Exception as exc:
                    self.log.exception("Unexpected Agent adapter error")
                    self._notify(False, f"Agent 推送失败：{exc}")

        self._thread = threading.Thread(target=loop, name="collector-agent-push", daemon=True)
        self._thread.start()
        self._notify(True, f"Agent 推送已启用（每 {self.interval_sec:g} 秒）")

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
        self._thread = None
        self._notify(False, "Agent 推送已关闭")

    def _notify(self, ok: bool, message: str) -> None:
        if self.on_status:
            self.on_status(ok, message)
