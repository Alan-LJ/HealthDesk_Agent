"""Small thread-safe broadcaster used by the SSE endpoint and desktop pet."""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue[dict[str, Any]]


class EventBroker:
    def __init__(self) -> None:
        self._subscribers: list[_Subscriber] = []
        self._lock = threading.RLock()

    def subscribe(self) -> _Subscriber:
        subscriber = _Subscriber(asyncio.get_running_loop(), asyncio.Queue(maxsize=100))
        with self._lock:
            self._subscribers.append(subscriber)
        return subscriber

    def unsubscribe(self, subscriber: _Subscriber) -> None:
        with self._lock:
            if subscriber in self._subscribers:
                self._subscribers.remove(subscriber)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        event = {"event": event_type, "data": data}
        with self._lock:
            subscribers = list(self._subscribers)
        for subscriber in subscribers:
            def deliver(target: _Subscriber = subscriber) -> None:
                if target.queue.full():
                    try:
                        target.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                target.queue.put_nowait(event)

            try:
                subscriber.loop.call_soon_threadsafe(deliver)
            except RuntimeError:
                self.unsubscribe(subscriber)

    @staticmethod
    def encode(event: dict[str, Any]) -> str:
        data = json.dumps(event["data"], ensure_ascii=False, separators=(",", ":"))
        return f"event: {event['event']}\ndata: {data}\n\n"
