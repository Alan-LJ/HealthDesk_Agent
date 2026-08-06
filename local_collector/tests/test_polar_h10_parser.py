import pytest

from local_collector.parsers.polar_h10_parser import parse_heart_rate_measurement


def test_polar_h10_parse_uint8_hr():
    result = parse_heart_rate_measurement(bytes([0x00, 72]))
    assert result["heart_rate_bpm"] == 72
    assert result["heart_rate_format"] == "uint8"


def test_polar_h10_parse_uint16_hr():
    result = parse_heart_rate_measurement(bytes([0x01, 0x2C, 0x01]))
    assert result["heart_rate_bpm"] == 300
    assert result["heart_rate_format"] == "uint16"


def test_polar_h10_parse_rr_intervals():
    payload = bytes([0x10, 60, 0x00, 0x04, 0x00, 0x02])
    result = parse_heart_rate_measurement(payload)
    assert result["rr_intervals_ms"] == pytest.approx([1000.0, 500.0])


def test_polar_h10_rejects_truncated_payload():
    with pytest.raises(ValueError):
        parse_heart_rate_measurement(bytes([0x01, 0x20]))

