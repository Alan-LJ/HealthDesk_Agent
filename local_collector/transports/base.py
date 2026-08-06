"""Common transport lifecycle and structured status events."""

from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from ..services.event_bus import EventBus


@dataclass(slots=True)
class TransportStatus:
    state: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


class BaseTransport(ABC):
    def __init__(self, event_bus: EventBus | None = None) -> None:
        self.events = event_bus or EventBus()
        self._running = threading.Event()
        self.log = logging.getLogger(f"{__name__}.{type(self).__name__}")

    @property
    def running(self) -> bool:
        return self._running.is_set()

    def _status(self, state: str, message: str, **details: Any) -> None:
        self.events.emit("status", TransportStatus(state, message, details))

    def _error(self, message: str, exc: Exception | None = None) -> None:
        if exc:
            self.log.exception(message, exc_info=exc)
        else:
            self.log.error(message)
        self.events.emit("error", message)

    @abstractmethod
    def stop(self) -> None:
        raise NotImplementedError

