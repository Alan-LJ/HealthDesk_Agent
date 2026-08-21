"""Built-in, reviewed BLE advertisement and GATT protocol plugins."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from healthdesk_agent.harness import (
    DEFAULT_CAPABILITY_PROFILE,
    PluginCatalog,
    build_builtin_catalog,
)
from healthdesk_agent.schemas import FeatureEnvelope

from ..parsers.environmental_sensing_parser import (
    HUMIDITY_UUID,
    TEMPERATURE_UUID,
    parse_humidity,
    parse_temperature,
)
from ..parsers.polar_h10_parser import parse_heart_rate_measurement
from ..parsers.polar_verity_parser import (
    PMD_CONTROL_POINT_UUID,
    PMD_DATA_UUID,
    PMD_SERVICE_UUID,
    PmdControlPointResponse,
    PmdPpgFrame,
    PmdPpiFrame,
    parse_control_point_response,
    parse_pmd_data,
)
from ..protocols.advertisements import (
    AdvertisementDecoder,
    BleAdvertisementFrame,
    DecoderRegistry,
    normalize_ble_uuid,
)
from ..protocols.gatt import (
    GattDecodeContext,
    GattDecodeResult,
    GattDecoderRegistry,
    GattPayloadDecoder,
)
from .ykt_s06 import YktS06AdvertisementDecoder


HEART_RATE_MEASUREMENT_UUID = "00002a37-0000-1000-8000-00805f9b34fb"
BTHOME_SERVICE_UUID = "0000fcd2-0000-1000-8000-00805f9b34fb"
DEMO_ENVIRONMENT_SERVICE_UUID = "a3e0fe10-7e6d-4c5b-9a81-10f77e9a0001"


def _signal_quality(rssi: int | None) -> tuple[str, float]:
    if rssi is None:
        return "medium", 0.75
    if rssi >= -65:
        return "high", 0.95
    if rssi >= -80:
        return "medium", 0.8
    return "low", 0.6


def _environment_feature(
    frame: BleAdvertisementFrame,
    *,
    source: str,
    temperature_c: float | None,
    humidity_percent: float | None,
    sequence: int | None = None,
) -> FeatureEnvelope:
    quality, confidence = _signal_quality(frame.rssi)
    return FeatureEnvelope(
        sensor_id=f"{source}:{frame.address}",
        sensor_kind="environment",
        observed_at=frame.observed_at,
        sequence=sequence,
        quality=quality,
        confidence=confidence,
        payload={
            "source": source,
            "device_name": frame.local_name,
            "device_address": frame.address,
            "temperature_c": temperature_c,
            "humidity_percent": humidity_percent,
            "signal_quality": quality,
            "confidence": confidence,
            "last_update_time": frame.observed_at.isoformat(),
            "diagnostic_allowed": False,
            "medical_claim_allowed": False,
        },
    )


class BTHomeV2AdvertisementDecoder(AdvertisementDecoder):
    """Decode unencrypted BTHome v2 temperature/humidity service data."""

    id = "hda.ble.bthome-v2"
    priority = 100

    def match(self, frame: BleAdvertisementFrame) -> float:
        return 1.0 if BTHOME_SERVICE_UUID in frame.service_data else 0.0

    def decode(self, frame: BleAdvertisementFrame) -> list[FeatureEnvelope]:
        payload = frame.service_data[BTHOME_SERVICE_UUID]
        if not payload:
            raise ValueError("BTHome service data is empty")
        device_info = payload[0]
        if (device_info >> 5) & 0x07 != 2:
            raise ValueError("Only BTHome version 2 advertisements are supported")
        if device_info & 0x01:
            raise ValueError("Encrypted BTHome advertisements are not decoded")

        temperature: float | None = None
        humidity: float | None = None
        battery: int | None = None
        sequence: int | None = None
        offset = 1
        # BTHome object IDs are self-describing only through the public object
        # table.  The MVP implements the environmental objects it publishes.
        object_lengths = {0x00: 1, 0x01: 1, 0x02: 2, 0x03: 2, 0x2E: 1}
        while offset < len(payload):
            object_id = payload[offset]
            offset += 1
            length = object_lengths.get(object_id)
            if length is None:
                break
            if offset + length > len(payload):
                raise ValueError(f"Truncated BTHome object 0x{object_id:02x}")
            value = payload[offset : offset + length]
            offset += length
            if object_id == 0x00:
                sequence = value[0]
            elif object_id == 0x01:
                battery = value[0]
            elif object_id == 0x02:
                temperature = round(int.from_bytes(value, "little", signed=True) * 0.01, 2)
            elif object_id == 0x03:
                humidity = round(int.from_bytes(value, "little", signed=False) * 0.01, 2)
            elif object_id == 0x2E:
                humidity = float(value[0])

        features: list[FeatureEnvelope] = []
        if temperature is not None or humidity is not None:
            features.append(
                _environment_feature(
                    frame,
                    source="ble_bthome_v2",
                    temperature_c=temperature,
                    humidity_percent=humidity,
                    sequence=sequence,
                )
            )
        if battery is not None:
            quality, confidence = _signal_quality(frame.rssi)
            if 0 <= battery <= 100:
                safe_rssi = frame.rssi
                if safe_rssi is not None and not -150 <= safe_rssi <= 20:
                    safe_rssi = None
                features.append(
                    FeatureEnvelope(
                        sensor_id=f"bthome-health:{frame.address}",
                        sensor_kind="sensor_health",
                        observed_at=frame.observed_at,
                        sequence=sequence,
                        quality=quality,
                        confidence=confidence,
                        payload={
                            "connected": True,
                            "battery_percent": battery,
                            "rssi": safe_rssi,
                            "error": None,
                        },
                    )
                )
        return features


class DemoEnvironmentAdvertisementDecoder(AdvertisementDecoder):
    """Decode a small deterministic payload used by offline demos and tests."""

    id = "hda.ble.demo-advertisement"
    priority = 100

    def match(self, frame: BleAdvertisementFrame) -> float:
        return 1.0 if DEMO_ENVIRONMENT_SERVICE_UUID in frame.service_data else 0.0

    def decode(self, frame: BleAdvertisementFrame) -> list[FeatureEnvelope]:
        payload = frame.service_data[DEMO_ENVIRONMENT_SERVICE_UUID]
        if len(payload) != 5 or payload[0] != 1:
            raise ValueError("Demo environment payload must be version 1 and 5 bytes")
        temperature = int.from_bytes(payload[1:3], "little", signed=True) * 0.01
        humidity = int.from_bytes(payload[3:5], "little", signed=False) * 0.01
        return [
            _environment_feature(
                frame,
                source="ble_demo_environment",
                temperature_c=temperature,
                humidity_percent=humidity,
            )
        ]


class PolarAdvertisementMatcher(AdvertisementDecoder):
    """Identify Polar devices while leaving measurements to GATT decoders."""

    id = "hda.ble.polar-pmd"
    priority = 20

    def match(self, frame: BleAdvertisementFrame) -> float:
        if normalize_ble_uuid(PMD_SERVICE_UUID) in frame.service_uuids:
            return 0.95
        name = (frame.local_name or "").casefold()
        return 0.7 if "polar" in name else 0.0

    def decode(self, frame: BleAdvertisementFrame) -> list[FeatureEnvelope]:
        # Discovery is transient.  A name/service match alone is not a health
        # measurement and must not be promoted to a persistent FeatureEnvelope.
        return []


def summarize_ppg_frame(frame: PmdPpgFrame) -> dict[str, Any]:
    channels = [list(values) for values in zip(*(sample.channels for sample in frame.samples))]
    last = list(frame.samples[-1].channels) if frame.samples else []
    ambient = [sample.ambient for sample in frame.samples]
    return {
        "measurement": "ppg",
        "pmd_timestamp_ns": frame.timestamp_ns,
        "sample_rate_hz": frame.sample_rate_hz,
        "sample_count": len(frame.samples),
        "channel_count": 3,
        "frame_type": frame.frame_type,
        "compressed": frame.compressed,
        "last_ppg": last,
        "ppg_ranges": [[min(values), max(values)] for values in channels] if channels else [],
        "ambient_range": [min(ambient), max(ambient)] if ambient else [],
    }


class StandardHeartRateGattDecoder(GattPayloadDecoder):
    id = "hda.ble.standard-heart-rate"
    priority = 100

    def supports(self, context: GattDecodeContext) -> bool:
        return context.characteristic_uuid == HEART_RATE_MEASUREMENT_UUID

    def decode(self, context: GattDecodeContext) -> GattDecodeResult:
        parsed = parse_heart_rate_measurement(context.payload)
        return GattDecodeResult(self.id, "ble_heart_rate_measurement", parsed, parsed)


class EssGattDecoder(GattPayloadDecoder):
    id = "hda.ble.ess"
    priority = 100

    def supports(self, context: GattDecodeContext) -> bool:
        return context.characteristic_uuid in {TEMPERATURE_UUID, HUMIDITY_UUID}

    def decode(self, context: GattDecodeContext) -> GattDecodeResult:
        if context.characteristic_uuid == TEMPERATURE_UUID:
            parsed = {"temperature_c": parse_temperature(context.payload)}
            parser_name = "ble_ess_temperature"
        else:
            parsed = {"humidity_percent": parse_humidity(context.payload)}
            parser_name = "ble_ess_humidity"
        return GattDecodeResult(self.id, parser_name, parsed, parsed)


class PolarPmdGattDecoder(GattPayloadDecoder):
    id = "hda.ble.polar-pmd"
    priority = 100

    def supports(self, context: GattDecodeContext) -> bool:
        return context.characteristic_uuid in {PMD_CONTROL_POINT_UUID, PMD_DATA_UUID}

    def decode(self, context: GattDecodeContext) -> GattDecodeResult:
        if context.characteristic_uuid == PMD_CONTROL_POINT_UUID:
            response = parse_control_point_response(context.payload)
            parsed = {
                "opcode": response.opcode,
                "measurement_type": response.measurement_type,
                "status": response.status,
                "more": response.more,
                "parameters_hex": response.parameters.hex(),
            }
            return GattDecodeResult(
                self.id, "polar_verity_pmd_control_point", parsed, response
            )

        frame = parse_pmd_data(context.payload, sample_rate_hz=context.sample_rate_hz)
        if isinstance(frame, PmdPpgFrame):
            parsed = summarize_ppg_frame(frame)
        else:
            parsed = {
                "measurement": "ppi",
                "pmd_timestamp_ns": frame.timestamp_ns,
                "sample_count": len(frame.samples),
                "heart_rate_bpm": frame.samples[-1].heart_rate_bpm if frame.samples else None,
                "pp_intervals_ms": [sample.pp_interval_ms for sample in frame.samples],
            }
        return GattDecodeResult(self.id, "polar_verity_pmd_data", parsed, frame)


@dataclass(slots=True)
class BuiltinBleCapabilities:
    profile_name: str
    catalog: PluginCatalog
    advertisement_decoders: DecoderRegistry
    gatt_decoders: GattDecoderRegistry
    auto_characteristics: frozenset[str]
    _disposers: list[Callable[[], None]]

    def close(self) -> None:
        while self._disposers:
            self._disposers.pop()()


def build_builtin_ble_capabilities(
    profile_name: str = DEFAULT_CAPABILITY_PROFILE,
    *,
    advertisement_decoders: DecoderRegistry | None = None,
    gatt_decoders: GattDecoderRegistry | None = None,
) -> BuiltinBleCapabilities:
    """Install the BLE capabilities selected by a static built-in profile."""

    catalog = build_builtin_catalog()
    selected = {manifest.plugin_id for manifest in catalog.resolve_profile(profile_name)}
    advertisements = advertisement_decoders or DecoderRegistry()
    gatt = gatt_decoders or GattDecoderRegistry()
    disposers: list[Callable[[], None]] = []
    auto_characteristics: set[str] = set()

    try:
        if "hda.ble.standard-heart-rate" in selected:
            disposers.append(gatt.register(StandardHeartRateGattDecoder()))
            auto_characteristics.add(HEART_RATE_MEASUREMENT_UUID)
        if "hda.ble.polar-pmd" in selected:
            disposers.append(advertisements.register(PolarAdvertisementMatcher()))
            disposers.append(gatt.register(PolarPmdGattDecoder()))
            auto_characteristics.update({PMD_CONTROL_POINT_UUID, PMD_DATA_UUID})
        if "hda.ble.ess" in selected:
            disposers.append(gatt.register(EssGattDecoder()))
            auto_characteristics.update({TEMPERATURE_UUID, HUMIDITY_UUID})
        if "hda.ble.bthome-v2" in selected:
            disposers.append(advertisements.register(BTHomeV2AdvertisementDecoder()))
        if "hda.ble.ykt-s06" in selected:
            disposers.append(advertisements.register(YktS06AdvertisementDecoder()))
        if "hda.ble.demo-advertisement" in selected:
            disposers.append(advertisements.register(DemoEnvironmentAdvertisementDecoder()))
    except Exception:
        while disposers:
            disposers.pop()()
        raise

    return BuiltinBleCapabilities(
        profile_name=profile_name,
        catalog=catalog,
        advertisement_decoders=advertisements,
        gatt_decoders=gatt,
        auto_characteristics=frozenset(auto_characteristics),
        _disposers=disposers,
    )
