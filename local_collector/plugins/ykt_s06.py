"""YKT-S06 private advertisement protocol from vendor document 26.0716.184."""

from __future__ import annotations

from dataclasses import dataclass

from healthdesk_agent.schemas import FeatureEnvelope

from ..protocols.advertisements import AdvertisementDecoder, BleAdvertisementFrame


YKT_S06_COMPANY_ID = 0x594B
YKT_S06_PROTOCOL_VERSION = 0x0A
YKT_S06_PRIVATE_PAYLOAD_LENGTH = 16
YKT_S06_INVALID_READING = -32768

YKT_S06_CHANNELS = {
    0: "internal_temperature_humidity",
    1: "external_sht4x",
    2: "dual_ds18b20",
    3: "dual_pt100",
    4: "dual_ntc",
}

_TEMPERATURE_RANGES = {
    0: (-40.0, 125.0),
    1: (-40.0, 125.0),
    2: (-55.0, 125.0),
    3: (-50.0, 450.0),
    4: (-20.0, 85.0),
}

_ALARM_BITS = {
    0: "temperature_high",
    1: "temperature_low",
    2: "humidity_high",
    3: "humidity_low",
}

_STATUS_ERRORS = {
    0: None,
    1: "source_1_unavailable",
    2: "source_2_unavailable",
    3: "source_1_and_source_2_unavailable",
}


@dataclass(frozen=True, slots=True)
class YktS06Advertisement:
    protocol_version: int
    beacon_mac: str
    battery_percent: int
    sampling_channel: int
    channel_name: str
    sensor_status: int
    source_1: float | None
    source_2: float | None
    recording_active: bool
    alarm_flags: tuple[str, ...]


def _scaled_value(raw: int) -> float | None:
    if raw == YKT_S06_INVALID_READING:
        return None
    return round(raw / 100.0, 2)


def _validated_temperature(value: float | None, sampling_channel: int) -> float | None:
    if value is None:
        return None
    lower, upper = _TEMPERATURE_RANGES[sampling_channel]
    if not lower <= value <= upper:
        raise ValueError(
            f"YKT-S06 temperature {value} is outside channel {sampling_channel} "
            f"range [{lower}, {upper}]"
        )
    return value


def parse_ykt_s06_private_advertisement(payload: bytes) -> YktS06Advertisement:
    """Parse the 16 bytes following Bleak's ``manufacturer_data[0x594B]``.

    The document numbers offsets from the two-byte company ID.  Bleak removes
    those bytes and exposes the numeric company ID as the mapping key, so all
    offsets here are shifted by two bytes.
    """

    payload = bytes(payload)
    if len(payload) != YKT_S06_PRIVATE_PAYLOAD_LENGTH:
        raise ValueError(
            "YKT-S06 private advertisement requires exactly 16 manufacturer bytes"
        )
    protocol_version = payload[0]
    if protocol_version != YKT_S06_PROTOCOL_VERSION:
        raise ValueError(
            f"Unsupported YKT-S06 protocol version: 0x{protocol_version:02x}"
        )
    battery_percent = payload[7]
    if not 0 <= battery_percent <= 100:
        raise ValueError(f"Invalid YKT-S06 battery percentage: {battery_percent}")
    sampling_channel = payload[8]
    if sampling_channel not in YKT_S06_CHANNELS:
        raise ValueError(f"Unsupported YKT-S06 sampling channel: {sampling_channel}")
    sensor_status = payload[9]
    if sensor_status not in _STATUS_ERRORS:
        raise ValueError(f"Unsupported YKT-S06 sensor status: {sensor_status}")
    recording_state = payload[14]
    if recording_state not in (0, 1):
        raise ValueError(f"Invalid YKT-S06 recording state: {recording_state}")

    raw_source_1 = int.from_bytes(payload[10:12], "big", signed=True)
    raw_source_2 = int.from_bytes(payload[12:14], "big", signed=True)
    if raw_source_1 == YKT_S06_INVALID_READING:
        sensor_status |= 0x01
    if raw_source_2 == YKT_S06_INVALID_READING:
        sensor_status |= 0x02
    source_1 = None if sensor_status & 0x01 else _scaled_value(raw_source_1)
    source_2 = None if sensor_status & 0x02 else _scaled_value(raw_source_2)
    source_1 = _validated_temperature(source_1, sampling_channel)
    if sampling_channel in (0, 1):
        if source_2 is not None and not 0.0 <= source_2 <= 100.0:
            raise ValueError(f"Invalid YKT-S06 humidity percentage: {source_2}")
    else:
        source_2 = _validated_temperature(source_2, sampling_channel)

    mac = ":".join(f"{value:02X}" for value in payload[1:7])
    alarm_byte = payload[15]
    alarms = tuple(
        label for bit, label in _ALARM_BITS.items() if alarm_byte & (1 << bit)
    )
    return YktS06Advertisement(
        protocol_version=protocol_version,
        beacon_mac=mac,
        battery_percent=battery_percent,
        sampling_channel=sampling_channel,
        channel_name=YKT_S06_CHANNELS[sampling_channel],
        sensor_status=sensor_status,
        source_1=source_1,
        source_2=source_2,
        recording_active=bool(recording_state),
        alarm_flags=alarms,
    )


def _signal_quality(rssi: int | None) -> tuple[str, float]:
    if rssi is None:
        return "medium", 0.75
    if rssi >= -65:
        return "high", 0.95
    if rssi >= -80:
        return "medium", 0.8
    return "low", 0.6


def _safe_rssi(rssi: int | None) -> int | None:
    return rssi if rssi is None or -150 <= rssi <= 20 else None


def _environment_feature(
    frame: BleAdvertisementFrame,
    *,
    sensor_id: str,
    source: str,
    temperature_c: float | None,
    humidity_percent: float | None,
) -> FeatureEnvelope:
    quality, confidence = _signal_quality(frame.rssi)
    return FeatureEnvelope(
        sensor_id=sensor_id,
        sensor_kind="environment",
        observed_at=frame.observed_at,
        quality=quality,
        confidence=confidence,
        payload={
            "source": source,
            "device_name": frame.local_name or "YKT-S06",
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


class YktS06AdvertisementDecoder(AdvertisementDecoder):
    """Decode the factory-default YKT-S06 private advertisement mode."""

    id = "hda.ble.ykt-s06"
    priority = 110

    def match(self, frame: BleAdvertisementFrame) -> float:
        return 1.0 if YKT_S06_COMPANY_ID in frame.manufacturer_data else 0.0

    def decode(self, frame: BleAdvertisementFrame) -> list[FeatureEnvelope]:
        sample = parse_ykt_s06_private_advertisement(
            frame.manufacturer_data[YKT_S06_COMPANY_ID]
        )
        stable_id = sample.beacon_mac.lower().replace(":", "")
        base_sensor_id = f"ykt-s06:{stable_id}"
        features: list[FeatureEnvelope] = []

        if sample.sampling_channel in (0, 1):
            if sample.source_1 is not None or sample.source_2 is not None:
                features.append(
                    _environment_feature(
                        frame,
                        sensor_id=base_sensor_id,
                        source=f"ble_ykt_s06_{sample.channel_name}",
                        temperature_c=sample.source_1,
                        humidity_percent=sample.source_2,
                    )
                )
        else:
            for index, temperature in enumerate(
                (sample.source_1, sample.source_2), start=1
            ):
                if temperature is None:
                    continue
                features.append(
                    _environment_feature(
                        frame,
                        sensor_id=f"{base_sensor_id}:probe-{index}",
                        source=f"ble_ykt_s06_{sample.channel_name}_probe_{index}",
                        temperature_c=temperature,
                        humidity_percent=None,
                    )
                )

        quality, confidence = _signal_quality(frame.rssi)
        features.append(
            FeatureEnvelope(
                sensor_id=f"{base_sensor_id}:health",
                sensor_kind="sensor_health",
                observed_at=frame.observed_at,
                quality="low" if sample.sensor_status else quality,
                confidence=confidence,
                payload={
                    "connected": True,
                    "battery_percent": sample.battery_percent,
                    "rssi": _safe_rssi(frame.rssi),
                    "error": _STATUS_ERRORS[sample.sensor_status],
                    "recording_active": sample.recording_active,
                    "alarm_flags": list(sample.alarm_flags),
                },
            )
        )
        return features
