"""Injectable GATT payload decoder interface."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable, Protocol, runtime_checkable

from .advertisements import normalize_ble_uuid


@dataclass(frozen=True, slots=True)
class GattDecodeContext:
    device_address: str
    device_name: str | None
    characteristic_uuid: str
    payload: bytes
    sample_rate_hz: int = 55

    def __post_init__(self) -> None:
        object.__setattr__(self, "characteristic_uuid", normalize_ble_uuid(self.characteristic_uuid))
        object.__setattr__(self, "payload", bytes(self.payload))


@dataclass(frozen=True, slots=True)
class GattDecodeResult:
    decoder_id: str
    parser_name: str
    parsed: dict[str, Any]
    native: Any = None


@runtime_checkable
class GattPayloadDecoder(Protocol):
    id: str
    priority: int

    def supports(self, context: GattDecodeContext) -> bool: ...

    def decode(self, context: GattDecodeContext) -> GattDecodeResult: ...


class GattDecoderRegistry:
    """Select the highest-priority registered decoder for a GATT payload."""

    def __init__(self) -> None:
        self._decoders: dict[str, GattPayloadDecoder] = {}
        self._lock = threading.RLock()

    def register(self, decoder: GattPayloadDecoder) -> Callable[[], None]:
        decoder_id = str(decoder.id)
        if not decoder_id:
            raise ValueError("GATT decoder id must not be empty")
        with self._lock:
            if decoder_id in self._decoders:
                raise ValueError(f"GATT decoder already registered: {decoder_id}")
            self._decoders[decoder_id] = decoder

        def dispose() -> None:
            with self._lock:
                if self._decoders.get(decoder_id) is decoder:
                    self._decoders.pop(decoder_id, None)

        return dispose

    def decoder_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._decoders)

    def decode(self, context: GattDecodeContext) -> GattDecodeResult | None:
        with self._lock:
            decoders = tuple(self._decoders.values())
        supported = [decoder for decoder in decoders if decoder.supports(context)]
        supported.sort(key=lambda decoder: (-int(decoder.priority), decoder.id))
        if not supported:
            return None
        return supported[0].decode(context)
