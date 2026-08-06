"""Parsers for Bluetooth SIG Environmental Sensing characteristics."""

from __future__ import annotations


ENVIRONMENTAL_SENSING_SERVICE_UUID = "0000181a-0000-1000-8000-00805f9b34fb"
TEMPERATURE_UUID = "00002a6e-0000-1000-8000-00805f9b34fb"
HUMIDITY_UUID = "00002a6f-0000-1000-8000-00805f9b34fb"


def parse_temperature(payload: bytes) -> float:
    """Decode 0.01 °C signed little-endian ESS Temperature values."""

    if len(payload) < 2:
        raise ValueError("Temperature characteristic requires at least 2 bytes")
    value = int.from_bytes(payload[:2], byteorder="little", signed=True) / 100.0
    if not -100.0 <= value <= 200.0:
        raise ValueError(f"Temperature value is outside the supported range: {value}")
    return value


def parse_humidity(payload: bytes) -> float:
    """Decode 0.01 %RH unsigned little-endian ESS Humidity values."""

    if len(payload) < 2:
        raise ValueError("Humidity characteristic requires at least 2 bytes")
    value = int.from_bytes(payload[:2], byteorder="little", signed=False) / 100.0
    if not 0.0 <= value <= 100.0:
        raise ValueError(f"Humidity value is outside the supported range: {value}")
    return value
