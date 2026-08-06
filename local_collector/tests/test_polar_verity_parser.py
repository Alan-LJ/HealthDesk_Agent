import pytest

from local_collector.parsers.polar_verity_parser import (
    MEASUREMENT_PPG,
    OP_GET_SDK_MODE_SETTINGS,
    SETTING_CHANNELS,
    SETTING_RESOLUTION,
    SETTING_SAMPLE_RATE,
    build_query_settings,
    build_start_measurement,
    parse_control_point_response,
    parse_ppg_frame,
    parse_ppi_frame,
    parse_settings,
    select_stream_settings,
)


def _int24(value: int) -> bytes:
    return (value & 0xFFFFFF).to_bytes(3, "little")


def test_parse_official_polar_raw_ppg_vector():
    content = bytes.fromhex(
        "01 02 03 04 05 06 FF FF 7F 00 00 00 "
        "FF FF FF 0F EF EF 00 00 80 0F EF EF"
    )
    payload = bytes((MEASUREMENT_PPG,)) + (2_000_000_000).to_bytes(8, "little") + b"\x00" + content
    frame = parse_ppg_frame(payload, 55)
    assert frame.timestamp_ns == 2_000_000_000
    assert frame.compressed is False
    assert frame.samples[0].channels == (197121, 394500, 8388607)
    assert frame.samples[0].ambient == 0
    assert frame.samples[1].channels == (-1, -1052913, -8388608)
    assert frame.samples[1].ambient == -1052913


def test_parse_compressed_ppg_delta_block():
    reference = b"".join(_int24(value) for value in (100, 200, -100, -200))
    # Four signed 4-bit LSB-first deltas: +1, -1, +2, -2.
    content = reference + bytes.fromhex("04 01 F1 E2")
    payload = bytes((MEASUREMENT_PPG,)) + (1_000_000_000).to_bytes(8, "little") + b"\x80" + content
    frame = parse_ppg_frame(payload, 55)
    assert frame.compressed is True
    assert frame.samples[0].channels == (100, 200, -100)
    assert frame.samples[1].channels == (101, 199, -98)
    assert frame.samples[1].ambient == -202
    assert frame.samples[1].timestamp_ns == 1_000_000_000


def test_parse_official_polar_ppi_vector():
    content = bytes.fromhex("80 80 80 80 80 FF 00 01 00 01 00 00")
    payload = b"\x03" + (2_000_000_000).to_bytes(8, "little") + b"\x00" + content
    frame = parse_ppi_frame(payload)
    assert len(frame.samples) == 2
    assert frame.samples[0].heart_rate_bpm == 128
    assert frame.samples[0].pp_interval_ms == 32896
    assert frame.samples[0].error_estimate_ms == 32896
    assert frame.samples[0].blocker_bit is True
    assert frame.samples[0].skin_contact_status is True
    assert frame.samples[0].skin_contact_supported is True
    assert frame.samples[1].heart_rate_bpm == 0
    assert frame.samples[1].pp_interval_ms == 1
    assert frame.samples[1].skin_contact_status is False


def test_settings_query_selection_and_start_command():
    raw = (
        bytes((SETTING_SAMPLE_RATE, 3))
        + (28).to_bytes(2, "little")
        + (55).to_bytes(2, "little")
        + (176).to_bytes(2, "little")
        + bytes((SETTING_RESOLUTION, 1))
        + (22).to_bytes(2, "little")
        + bytes((SETTING_CHANNELS, 1, 4))
    )
    settings = parse_settings(raw)
    selected = select_stream_settings(settings, 135)
    assert selected == {SETTING_SAMPLE_RATE: 176, SETTING_RESOLUTION: 22, SETTING_CHANNELS: 4}
    assert build_query_settings(MEASUREMENT_PPG, sdk_mode=True) == bytes(
        (OP_GET_SDK_MODE_SETTINGS, MEASUREMENT_PPG)
    )
    assert build_start_measurement(MEASUREMENT_PPG, selected).startswith(b"\x02\x01")


def test_control_point_response_contract():
    response = parse_control_point_response(bytes.fromhex("F0 01 01 00 00 00"))
    assert response.succeeded
    assert response.parameters == b"\x00"
    rejected = parse_control_point_response(bytes.fromhex("F0 02 01 08 00"))
    with pytest.raises(ValueError, match="invalid_sample_rate"):
        rejected.require_success()
