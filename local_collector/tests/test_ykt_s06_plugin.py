import sys
from types import SimpleNamespace

import pytest

from local_collector.plugins.ykt_s06 import (
    YKT_S06_COMPANY_ID,
    YktS06AdvertisementDecoder,
    parse_ykt_s06_private_advertisement,
)
from local_collector.protocols.advertisements import BleAdvertisementFrame, DecoderRegistry
from local_collector.services.event_bus import EventBus
from local_collector.services.vital_aggregator import VitalAggregator
from local_collector.storage.db import SQLiteStorage
from local_collector.transports.ble_transport import BLETransport


def _payload(
    *,
    battery=100,
    channel=0,
    status=0,
    source_1=2500,
    source_2=6000,
    recording=1,
    alarms=0,
):
    return (
        bytes.fromhex("0A D9 4B 54 00 00 01")
        + bytes((battery, channel, status))
        + int(source_1).to_bytes(2, "big", signed=True)
        + int(source_2).to_bytes(2, "big", signed=True)
        + bytes((recording, alarms))
    )


def _frame(payload, *, rssi=-48):
    return BleAdvertisementFrame(
        address="AA:BB:CC:DD:EE:FF",
        local_name="YKT-S06",
        rssi=rssi,
        manufacturer_data={YKT_S06_COMPANY_ID: payload},
    )


def test_parses_vendor_document_private_advertisement_sample():
    sample = parse_ykt_s06_private_advertisement(_payload())

    assert sample.protocol_version == 0x0A
    assert sample.beacon_mac == "D9:4B:54:00:00:01"
    assert sample.battery_percent == 100
    assert sample.sampling_channel == 0
    assert sample.channel_name == "internal_temperature_humidity"
    assert sample.source_1 == 25.0
    assert sample.source_2 == 60.0
    assert sample.recording_active is True
    assert sample.alarm_flags == ()


def test_decodes_external_temperature_humidity_and_device_health():
    registry = DecoderRegistry()
    registry.register(YktS06AdvertisementDecoder())
    decoded = registry.decode(
        _frame(
            _payload(
                battery=87,
                channel=1,
                source_1=-525,
                source_2=4860,
                recording=0,
                alarms=0b1001,
            )
        )
    )

    environment = next(
        item.feature for item in decoded.features if item.feature.sensor_kind == "environment"
    )
    health = next(
        item.feature for item in decoded.features if item.feature.sensor_kind == "sensor_health"
    )
    assert environment.sensor_id == "ykt-s06:d94b54000001"
    assert environment.payload["source"] == "ble_ykt_s06_external_sht4x"
    assert environment.payload["temperature_c"] == -5.25
    assert environment.payload["humidity_percent"] == 48.6
    assert health.payload["battery_percent"] == 87
    assert health.payload["recording_active"] is False
    assert health.payload["alarm_flags"] == ["temperature_high", "humidity_low"]


@pytest.mark.parametrize(
    ("channel", "channel_name"),
    [(2, "dual_ds18b20"), (3, "dual_pt100"), (4, "dual_ntc")],
)
def test_dual_temperature_channels_become_two_logical_environment_sensors(
    channel, channel_name
):
    decoder = YktS06AdvertisementDecoder()
    features = decoder.decode(
        _frame(_payload(channel=channel, source_1=2350, source_2=2410))
    )
    environment = [item for item in features if item.sensor_kind == "environment"]

    assert [item.sensor_id for item in environment] == [
        "ykt-s06:d94b54000001:probe-1",
        "ykt-s06:d94b54000001:probe-2",
    ]
    assert [item.payload["temperature_c"] for item in environment] == [23.5, 24.1]
    assert all(channel_name in item.payload["source"] for item in environment)


def test_sensor_status_and_invalid_sentinel_do_not_publish_failed_source():
    decoder = YktS06AdvertisementDecoder()
    features = decoder.decode(
        _frame(
            _payload(
                channel=0,
                status=0,
                source_1=-32768,
                source_2=5575,
            )
        )
    )
    environment = next(item for item in features if item.sensor_kind == "environment")
    health = next(item for item in features if item.sensor_kind == "sensor_health")

    assert environment.payload["temperature_c"] is None
    assert environment.payload["humidity_percent"] == 55.75
    assert health.payload["connected"] is True
    assert health.payload["error"] == "source_1_unavailable"
    assert health.quality == "low"


@pytest.mark.parametrize(
    "payload",
    [
        b"\x0a",
        bytes.fromhex("0B D9 4B 54 00 00 01 64 00 00 09 C4 17 70 01 00"),
        _payload(battery=101),
        _payload(channel=5),
        _payload(status=4),
        _payload(recording=2),
    ],
)
def test_rejects_malformed_or_unsupported_private_advertisements(payload):
    with pytest.raises(ValueError):
        parse_ykt_s06_private_advertisement(payload)


def test_ykt_decoder_does_not_claim_other_manufacturer_data():
    decoder = YktS06AdvertisementDecoder()
    frame = BleAdvertisementFrame(
        address="AA",
        local_name="YKT-S06",
        rssi=-50,
        manufacturer_data={0x004C: _payload()},
    )
    assert decoder.match(frame) == 0.0


def test_collector_keeps_monitoring_ykt_broadcasts_after_interactive_scan(
    tmp_path, monkeypatch
):
    address = "AA:YKT"

    class FakeBleakScanner:
        instances = []

        def __init__(self, detection_callback):
            self.detection_callback = detection_callback
            self.stopped = False
            self.instances.append(self)

        async def start(self):
            self.emit(_payload(source_1=2500))

        def emit(self, payload):
            self.detection_callback(
                SimpleNamespace(address=address, name="YKT-S06"),
                SimpleNamespace(
                    local_name="YKT-S06",
                    rssi=-45,
                    service_uuids=["181a"],
                    manufacturer_data={YKT_S06_COMPANY_ID: payload},
                    service_data={},
                    tx_power=None,
                ),
            )

        async def stop(self):
            self.stopped = True

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=FakeBleakScanner))
    storage = SQLiteStorage(tmp_path / "collector.db")
    storage.remember_ble_device(address, "YKT-S06", ["181a"], -45)
    events = EventBus()
    readings = []
    events.subscribe("environment", readings.append)
    transport = BLETransport(storage, VitalAggregator(), events, capability_profile="ykt-s06")
    try:
        transport.scan(
            timeout=5,
            stop_on_known=True,
            keep_advertisement_monitoring=True,
        )
        scanner = FakeBleakScanner.instances[0]
        assert transport.advertisement_monitoring is True
        assert scanner.stopped is False
        assert storage.count("sensor_samples") == 2
        assert readings[-1].temperature_c == 25.0

        scanner.emit(_payload(source_1=2600))
        assert storage.count("sensor_samples") == 3
        assert readings[-1].temperature_c == 26.0
    finally:
        transport.stop()
        storage.close()
    assert scanner.stopped is True
