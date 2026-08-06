from local_collector.storage.models import RawPacket
from local_collector.ui.main_window import format_beijing_time, format_packet_line


def test_beijing_time_format_converts_utc_without_exposing_iso_noise():
    assert format_beijing_time("2026-08-05T08:28:47.912487+00:00") == "2026-08-05 16:28:47（北京时间）"
    assert format_beijing_time("2026-08-05T08:28:47Z") == "2026-08-05 16:28:47（北京时间）"


def test_beijing_time_format_does_not_double_shift_aware_timestamp():
    assert format_beijing_time("2026-08-05T16:28:47+08:00") == "2026-08-05 16:28:47（北京时间）"
    assert format_beijing_time(None) == "—"
    assert format_beijing_time("not-a-time") == "—"


def test_ppg_packet_log_is_structured_and_has_no_utf8_replacement_garbage():
    packet = RawPacket(
        source_type="ble",
        device_name="Polar Sense TEST",
        channel="fb005c82-02e7-f387-1cad-8acd2d8df0c8",
        parser_name="polar_verity_pmd_data",
        payload_hex="01ff00aa" * 20,
        payload_text=None,
        parsed_json={
            "measurement": "ppg",
            "sample_rate_hz": 55,
            "sample_count": 39,
            "compressed": True,
            "last_ppg": [435968, 431800, 434420],
            "ppg_ranges": [[435000, 436000], [431000, 432000], [434000, 435000]],
            "ambient_range": [170000, 171000],
        },
    )
    line = format_packet_line(packet, "12:34:56")
    assert "PPG 55 Hz" in line
    assert "39 samples" in line
    assert "CH1 435000..436000" in line
    assert "last=[435968, 431800, 434420]" in line
    assert "text=" not in line
    assert "�" not in line
    assert "…(+" in line


def test_text_packet_still_displays_text():
    packet = RawPacket(
        source_type="ble",
        device_name="text-device",
        parser_name="raw_bytes",
        payload_hex="6f6b",
        payload_text="ok",
    )
    assert "text=ok" in format_packet_line(packet, "12:00:00")
