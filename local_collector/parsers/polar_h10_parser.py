"""Parser for the Bluetooth SIG Heart Rate Measurement characteristic."""

from __future__ import annotations


def parse_heart_rate_measurement(payload: bytes) -> dict:
    if len(payload) < 2:
        raise ValueError("Heart Rate Measurement payload is too short")

    flags = payload[0]
    offset = 1
    is_uint16 = bool(flags & 0x01)
    required = 2 if is_uint16 else 1
    if len(payload) < offset + required:
        raise ValueError("Payload is missing the heart-rate value")

    heart_rate = int.from_bytes(payload[offset : offset + required], "little")
    offset += required

    contact_supported = bool(flags & 0x04)
    contact_detected = bool(flags & 0x02) if contact_supported else None
    if not contact_supported:
        contact_status = "not_supported"
    else:
        contact_status = "detected" if contact_detected else "not_detected"

    energy_expended = None
    if flags & 0x08:
        if len(payload) < offset + 2:
            raise ValueError("Payload flag indicates energy expended, but bytes are missing")
        energy_expended = int.from_bytes(payload[offset : offset + 2], "little")
        offset += 2

    rr_intervals_ms: list[float] = []
    if flags & 0x10:
        if (len(payload) - offset) % 2:
            raise ValueError("RR interval bytes are not aligned to uint16 values")
        while offset < len(payload):
            raw_rr = int.from_bytes(payload[offset : offset + 2], "little")
            rr_intervals_ms.append(raw_rr * 1000.0 / 1024.0)
            offset += 2

    return {
        "heart_rate_bpm": heart_rate,
        "heart_rate_format": "uint16" if is_uint16 else "uint8",
        "sensor_contact_status": contact_status,
        "energy_expended": energy_expended,
        "rr_intervals_ms": rr_intervals_ms,
        "flags": flags,
    }


class PolarH10Parser:
    name = "polar_h10_heart_rate"

    def parse(self, payload: bytes) -> dict:
        return parse_heart_rate_measurement(payload)

