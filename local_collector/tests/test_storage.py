from pathlib import Path

from local_collector.storage.db import SQLiteStorage
from local_collector.storage.models import (
    PolarH10Sample,
    PolarVerityPpgFrame,
    RawPacket,
    ReceivedFile,
)


def test_storage_insert_raw_packet(tmp_path: Path):
    storage = SQLiteStorage(tmp_path / "collector.db")
    packet_id = storage.insert_raw_packet(RawPacket(source_type="ble", payload_hex="3c", payload_len=1))
    assert packet_id > 0
    assert storage.count("raw_packets") == 1
    storage.close()


def test_storage_insert_received_file(tmp_path: Path):
    storage = SQLiteStorage(tmp_path / "collector.db")
    file_id = storage.insert_received_file(
        ReceivedFile(
            source_type="http_upload",
            filename="report.pdf",
            mime_type="application/pdf",
            file_size=5,
            sha256="a" * 64,
            storage_path=str(tmp_path / "report.pdf"),
        )
    )
    assert file_id > 0
    assert storage.count("received_files") == 1
    storage.close()


def test_storage_insert_polar_sample(tmp_path: Path):
    storage = SQLiteStorage(tmp_path / "collector.db")
    sample_id = storage.insert_polar_sample(
        PolarH10Sample(heart_rate_bpm=76, rr_intervals_ms=[812.5], raw_payload_hex="104c4003")
    )
    assert sample_id > 0
    assert storage.count("polar_h10_samples") == 1
    storage.close()


def test_storage_insert_polar_verity_ppg_frame(tmp_path: Path):
    storage = SQLiteStorage(tmp_path / "collector.db")
    frame_id = storage.insert_polar_verity_ppg_frame(
        PolarVerityPpgFrame(
            pmd_timestamp_ns=2_000_000_000,
            sample_rate_hz=55,
            frame_type=0,
            compressed=True,
            channels=[[10, 20, 30], [11, 21, 31]],
            ambient=[1, 2],
            raw_payload_hex="01",
        )
    )
    assert frame_id > 0
    assert storage.count("polar_verity_ppg_frames") == 1
    storage.close()


def test_storage_remembers_successfully_connected_ble_device(tmp_path: Path):
    storage = SQLiteStorage(tmp_path / "collector.db")
    storage.remember_ble_device("AA:BB", "Polar Sense TEST", ["180d"], -42)
    storage.remember_ble_device("AA:BB", "Polar Sense TEST", [], -35)

    devices = storage.known_ble_devices()

    assert storage.count("ble_devices") == 1
    assert devices[0]["address"] == "AA:BB"
    assert devices[0]["name"] == "Polar Sense TEST"
    assert devices[0]["service_uuids"] == ["180d"]
    assert devices[0]["rssi"] == -35
    assert devices[0]["registered"] is True
    storage.close()


def test_storage_backfills_ble_registry_from_existing_sessions(tmp_path: Path):
    path = tmp_path / "collector.db"
    storage = SQLiteStorage(path)
    storage.create_session("ble", {"address": "AA:OLD", "name": "Polar Sense OLD"})
    storage.close()

    migrated = SQLiteStorage(path)
    devices = migrated.known_ble_devices()

    assert devices[0]["address"] == "AA:OLD"
    assert devices[0]["name"] == "Polar Sense OLD"
    migrated.close()
