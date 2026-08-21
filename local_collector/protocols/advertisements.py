"""Normalized BLE advertisements and reversible protocol decoder registration."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol, runtime_checkable

from healthdesk_agent.schemas import FeatureEnvelope


_BLUETOOTH_BASE_SUFFIX = "-0000-1000-8000-00805f9b34fb"


def normalize_ble_uuid(value: str) -> str:
    """Normalize 16/32/128-bit UUID spellings to lowercase 128-bit form."""

    normalized = str(value).strip().lower().strip("{}")
    if normalized.startswith("0x"):
        normalized = normalized[2:]
    if len(normalized) == 4 and all(character in "0123456789abcdef" for character in normalized):
        return f"0000{normalized}{_BLUETOOTH_BASE_SUFFIX}"
    if len(normalized) == 8 and all(character in "0123456789abcdef" for character in normalized):
        return f"{normalized}{_BLUETOOTH_BASE_SUFFIX}"
    return normalized


@dataclass(frozen=True, slots=True)
class BleAdvertisementFrame:
    """Scanner-independent snapshot of one received BLE advertisement."""

    address: str
    local_name: str | None
    rssi: int | None
    service_uuids: tuple[str, ...] = ()
    manufacturer_data: dict[int, bytes] = field(default_factory=dict)
    service_data: dict[str, bytes] = field(default_factory=dict)
    tx_power: int | None = None
    observed_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if not self.address:
            raise ValueError("BLE advertisement address must not be empty")
        observed_at = self.observed_at
        if observed_at.tzinfo is None:
            observed_at = observed_at.replace(tzinfo=timezone.utc)
        else:
            observed_at = observed_at.astimezone(timezone.utc)
        object.__setattr__(self, "observed_at", observed_at)
        object.__setattr__(
            self,
            "service_uuids",
            tuple(normalize_ble_uuid(value) for value in self.service_uuids),
        )
        object.__setattr__(
            self,
            "manufacturer_data",
            {int(key): bytes(value) for key, value in self.manufacturer_data.items()},
        )
        object.__setattr__(
            self,
            "service_data",
            {normalize_ble_uuid(key): bytes(value) for key, value in self.service_data.items()},
        )

    @classmethod
    def from_scan(cls, device: Any, advertisement: Any | None = None) -> "BleAdvertisementFrame":
        advertisement = advertisement or device
        return cls(
            address=str(getattr(device, "address", "")),
            local_name=getattr(advertisement, "local_name", None)
            or getattr(device, "name", None),
            rssi=getattr(advertisement, "rssi", None)
            if advertisement is not None
            else getattr(device, "rssi", None),
            service_uuids=tuple(getattr(advertisement, "service_uuids", ()) or ()),
            manufacturer_data=dict(getattr(advertisement, "manufacturer_data", {}) or {}),
            service_data=dict(getattr(advertisement, "service_data", {}) or {}),
            tx_power=getattr(advertisement, "tx_power", None),
        )


@runtime_checkable
class AdvertisementDecoder(Protocol):
    id: str
    priority: int

    def match(self, frame: BleAdvertisementFrame) -> float: ...

    def decode(self, frame: BleAdvertisementFrame) -> list[FeatureEnvelope]: ...


@dataclass(frozen=True, slots=True)
class DecodedAdvertisementFeature:
    decoder_id: str
    match_score: float
    feature: FeatureEnvelope


@dataclass(frozen=True, slots=True)
class AdvertisementDecodeError:
    decoder_id: str
    stage: str
    message: str


@dataclass(frozen=True, slots=True)
class AdvertisementDecodeOutcome:
    frame: BleAdvertisementFrame
    matched_decoder_ids: tuple[str, ...]
    features: tuple[DecodedAdvertisementFeature, ...]
    errors: tuple[AdvertisementDecodeError, ...]


class DecoderRegistry:
    """Thread-safe advertisement decoder registry with failure isolation."""

    def __init__(self) -> None:
        self._decoders: dict[str, AdvertisementDecoder] = {}
        self._lock = threading.RLock()

    def register(self, decoder: AdvertisementDecoder) -> Callable[[], None]:
        decoder_id = str(decoder.id)
        if not decoder_id:
            raise ValueError("Advertisement decoder id must not be empty")
        with self._lock:
            if decoder_id in self._decoders:
                raise ValueError(f"Advertisement decoder already registered: {decoder_id}")
            self._decoders[decoder_id] = decoder

        def dispose() -> None:
            with self._lock:
                if self._decoders.get(decoder_id) is decoder:
                    self._decoders.pop(decoder_id, None)

        return dispose

    def decoder_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._decoders)

    def decode(self, frame: BleAdvertisementFrame) -> AdvertisementDecodeOutcome:
        with self._lock:
            decoders = tuple(self._decoders.values())
        candidates: list[tuple[int, float, str, AdvertisementDecoder]] = []
        errors: list[AdvertisementDecodeError] = []
        for decoder in decoders:
            try:
                score = float(decoder.match(frame))
            except Exception as exc:
                errors.append(AdvertisementDecodeError(decoder.id, "match", str(exc)))
                continue
            if score > 0:
                candidates.append((int(decoder.priority), min(1.0, score), decoder.id, decoder))
        candidates.sort(key=lambda item: (-item[0], -item[1], item[2]))

        matched: list[str] = []
        features: list[DecodedAdvertisementFeature] = []
        for _priority, score, decoder_id, decoder in candidates:
            matched.append(decoder_id)
            try:
                decoded = decoder.decode(frame)
                for feature in decoded:
                    if not isinstance(feature, FeatureEnvelope):
                        raise TypeError("Decoder output must contain FeatureEnvelope values")
                    features.append(DecodedAdvertisementFeature(decoder_id, score, feature))
            except Exception as exc:
                errors.append(AdvertisementDecodeError(decoder_id, "decode", str(exc)))
        return AdvertisementDecodeOutcome(
            frame=frame,
            matched_decoder_ids=tuple(matched),
            features=tuple(features),
            errors=tuple(errors),
        )
