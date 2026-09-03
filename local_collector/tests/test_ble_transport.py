import sys
from types import SimpleNamespace

import pytest

from local_collector.transports import ble_transport as ble_transport_module
from local_collector.services.vital_aggregator import VitalAggregator
from local_collector.storage.db import SQLiteStorage
from local_collector.parsers.polar_verity_parser import (
    MEASUREMENT_PPG,
    PMD_CONTROL_POINT_UUID,
    PMD_DATA_UUID,
    SETTING_CHANNELS,
    SETTING_RESOLUTION,
    SETTING_SAMPLE_RATE,
)
from local_collector.transports.ble_transport import (
    BLETransport,
    GattCharacteristicInfo,
    HEART_RATE_MEASUREMENT_UUID,
    _BleConnection,
    decode_ble_payload_text,
    device_info_from_scan,
    requires_windows_repair,
)


def test_ble_device_info_contract_accepts_advertised_name():
    advertisement = SimpleNamespace(local_name="hrt", rssi=-42, service_uuids=["180d"])
    device = SimpleNamespace(name=None, address="AA:BB:CC:DD:EE:FF")
    info = device_info_from_scan(device, advertisement)
    assert info.name == "hrt"
    assert info.rssi == -42


def test_ble_binary_payload_is_not_decoded_as_utf8_text():
    assert decode_ble_payload_text(PMD_DATA_UUID, b"\x01\xff\x00") is None
    assert decode_ble_payload_text("00002a00-0000-1000-8000-00805f9b34fb", b"Polar Sense") == "Polar Sense"
    assert decode_ble_payload_text("vendor", b"\x00\x01\x02") is None


def test_ble_transport_keeps_multiple_connections(tmp_path, monkeypatch):
    class FakeBleakScanner:
        calls = 0

        @classmethod
        async def find_device_by_address(cls, address, timeout=5.0):
            cls.calls += 1
            return SimpleNamespace(address=address, name=f"Device {address}")

    class FakeBleakClient:
        instances = []

        def __init__(
            self,
            address,
            disconnected_callback=None,
            timeout=10.0,
            pair=False,
        ):
            self.address = address
            self.disconnected_callback = disconnected_callback
            self.timeout = timeout
            self.pair = pair
            self.is_connected = False
            characteristic = SimpleNamespace(
                uuid="00002a00-0000-1000-8000-00805f9b34fb",
                description="Device Name",
                properties=["read"],
            )
            self.services = [
                SimpleNamespace(
                    uuid="00001800-0000-1000-8000-00805f9b34fb",
                    characteristics=[characteristic],
                )
            ]
            self.instances.append(self)

        async def connect(self):
            self.is_connected = True

        async def disconnect(self):
            self.is_connected = False
            if self.disconnected_callback:
                self.disconnected_callback(self)

    monkeypatch.setitem(
        sys.modules,
        "bleak",
        SimpleNamespace(BleakClient=FakeBleakClient, BleakScanner=FakeBleakScanner),
    )
    storage = SQLiteStorage(tmp_path / "collector.db")
    transport = BLETransport(storage, VitalAggregator())
    transport.connect("AA:01", "PPG")
    transport.connect("AA:02", "ESS")
    assert {item["address"] for item in transport.connected_devices} == {"AA:01", "AA:02"}
    assert all(client.is_connected for client in FakeBleakClient.instances)
    assert all(client.pair is False for client in FakeBleakClient.instances)
    assert FakeBleakScanner.calls == 2

    transport.disconnect(address="AA:01")
    transport.connect("AA:01", "PPG")

    assert FakeBleakScanner.calls == 2
    assert {item["address"] for item in transport.connected_devices} == {"AA:01", "AA:02"}
    transport.stop()
    storage.close()


def test_polar_connection_rebuilds_windows_pairing(tmp_path, monkeypatch):
    address = "AA:POLAR"

    class FakeBleakScanner:
        calls = 0

        @classmethod
        async def find_device_by_address(cls, requested_address, timeout=5.0):
            cls.calls += 1
            return SimpleNamespace(address=requested_address, name="Polar Sense TEST")

    class FakeBleakClient:
        instances = []

        def __init__(
            self,
            target,
            disconnected_callback=None,
            timeout=10.0,
            pair=False,
        ):
            self.address = target.address
            self.disconnected_callback = disconnected_callback
            self.timeout = timeout
            self.pair = pair
            self.is_connected = False
            self.unpair_calls = 0
            self.start_notify_calls = []
            characteristic = SimpleNamespace(
                uuid=HEART_RATE_MEASUREMENT_UUID,
                description="Heart Rate Measurement",
                properties=["notify"],
            )
            self.services = [
                SimpleNamespace(
                    uuid="0000180d-0000-1000-8000-00805f9b34fb",
                    characteristics=[characteristic],
                )
            ]
            self.instances.append(self)

        async def unpair(self):
            self.unpair_calls += 1

        async def connect(self):
            self.is_connected = True

        async def start_notify(self, uuid, _callback):
            self.start_notify_calls.append(uuid.lower())

        async def disconnect(self):
            self.is_connected = False
            if self.disconnected_callback:
                self.disconnected_callback(self)

    monkeypatch.setattr(ble_transport_module, "WINDOWS_PLATFORM", True)
    monkeypatch.setitem(
        sys.modules,
        "bleak",
        SimpleNamespace(BleakClient=FakeBleakClient, BleakScanner=FakeBleakScanner),
    )
    storage = SQLiteStorage(tmp_path / "collector.db")
    transport = BLETransport(storage, VitalAggregator())

    transport.connect(address, "Polar Sense TEST")

    assert requires_windows_repair("Polar Sense TEST") is True
    assert FakeBleakScanner.calls == 2
    assert len(FakeBleakClient.instances) == 2
    assert FakeBleakClient.instances[0].unpair_calls == 1
    assert FakeBleakClient.instances[1].pair is True
    assert FakeBleakClient.instances[1].timeout == 60.0
    assert FakeBleakClient.instances[1].start_notify_calls == [
        HEART_RATE_MEASUREMENT_UUID
    ]
    assert transport.connected_devices == [
        {"name": "Polar Sense TEST", "address": address}
    ]
    transport.stop()
    storage.close()


def test_polar_disconnect_during_subscription_is_not_reported_connected(
    tmp_path, monkeypatch
):
    address = "AA:POLAR"

    class FakeBleakScanner:
        @classmethod
        async def find_device_by_address(cls, requested_address, timeout=5.0):
            return SimpleNamespace(address=requested_address, name="Polar Sense TEST")

    class FakeBleakClient:
        def __init__(
            self,
            target,
            disconnected_callback=None,
            timeout=10.0,
            pair=False,
        ):
            self.address = target.address
            self.disconnected_callback = disconnected_callback
            self.is_connected = False
            characteristic = SimpleNamespace(
                uuid=HEART_RATE_MEASUREMENT_UUID,
                description="Heart Rate Measurement",
                properties=["notify"],
            )
            self.services = [
                SimpleNamespace(
                    uuid="0000180d-0000-1000-8000-00805f9b34fb",
                    characteristics=[characteristic],
                )
            ]

        async def unpair(self):
            return None

        async def connect(self):
            self.is_connected = True

        async def start_notify(self, _uuid, _callback):
            self.is_connected = False
            if self.disconnected_callback:
                self.disconnected_callback(self)
            raise RuntimeError("Unreachable")

        async def disconnect(self):
            self.is_connected = False

    monkeypatch.setattr(ble_transport_module, "WINDOWS_PLATFORM", True)
    monkeypatch.setitem(
        sys.modules,
        "bleak",
        SimpleNamespace(BleakClient=FakeBleakClient, BleakScanner=FakeBleakScanner),
    )
    storage = SQLiteStorage(tmp_path / "collector.db")
    transport = BLETransport(storage, VitalAggregator())

    with pytest.raises(RuntimeError, match="订阅 GATT 通知时断开"):
        transport.connect(address, "Polar Sense TEST")

    assert transport.connected_devices == []
    transport.stop()
    storage.close()


def test_ble_scan_stops_when_registered_device_is_seen(tmp_path, monkeypatch):
    address = "AA:BB:CC:DD:EE:FF"

    class FakeBleakScanner:
        instances = []

        def __init__(self, detection_callback):
            self.detection_callback = detection_callback
            self.stopped = False
            self.instances.append(self)

        async def start(self):
            device = SimpleNamespace(address=address, name="Polar Sense TEST")
            advertisement = SimpleNamespace(
                local_name="Polar Sense TEST",
                rssi=-35,
                service_uuids=["180d"],
            )
            self.detection_callback(device, advertisement)

        async def stop(self):
            self.stopped = True

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=FakeBleakScanner))
    storage = SQLiteStorage(tmp_path / "collector.db")
    storage.remember_ble_device(address, "Polar Sense TEST", ["180d"], -40)
    transport = BLETransport(storage, VitalAggregator())

    devices = transport.scan(timeout=5, stop_on_known=True)

    assert len(devices) == 1
    assert devices[0].address == address
    assert devices[0].registered is True
    assert devices[0].available is True
    assert FakeBleakScanner.instances[0].stopped is True
    transport.stop()
    storage.close()


def test_ble_transport_starts_sdk_ppg_and_persists_frame(tmp_path):
    class FakePmdClient:
        def __init__(self):
            self.is_connected = True
            self.callbacks = {}
            self.start_notify_calls = []
            self.stop_notify_calls = []

        async def start_notify(self, uuid, callback):
            self.start_notify_calls.append(uuid.lower())
            self.callbacks[uuid.lower()] = callback

        async def stop_notify(self, uuid):
            self.stop_notify_calls.append(uuid.lower())
            self.callbacks.pop(uuid.lower(), None)

        async def write_gatt_char(self, uuid, command, response=True):
            if command[:2] == b"\x04\x01":
                settings = (
                    bytes((SETTING_SAMPLE_RATE, 2))
                    + (55).to_bytes(2, "little")
                    + (176).to_bytes(2, "little")
                    + bytes((SETTING_RESOLUTION, 1))
                    + (22).to_bytes(2, "little")
                    + bytes((SETTING_CHANNELS, 1, 4))
                )
            else:
                settings = b""
            response_payload = bytes((0xF0, command[0], command[1], 0, 0)) + settings
            sender = SimpleNamespace(uuid=PMD_CONTROL_POINT_UUID)
            self.callbacks[PMD_CONTROL_POINT_UUID](sender, bytearray(response_payload))

        async def disconnect(self):
            self.is_connected = False

    storage = SQLiteStorage(tmp_path / "collector.db")
    aggregator = VitalAggregator()
    transport = BLETransport(storage, aggregator)
    client = FakePmdClient()
    connection = _BleConnection(
        client=client,
        name="Polar Sense ABC123",
        address="AA:VS",
        session_id=storage.create_session("ble"),
        characteristics=[
            GattCharacteristicInfo("service", HEART_RATE_MEASUREMENT_UUID, "Heart Rate", ["notify"]),
            GattCharacteristicInfo("service", PMD_CONTROL_POINT_UUID, "PMD CP", ["write", "indicate"]),
            GattCharacteristicInfo("service", PMD_DATA_UUID, "PMD Data", ["notify"]),
        ],
    )
    transport._connections[connection.address] = connection
    transport._active_address = connection.address
    transport.subscribe(HEART_RATE_MEASUREMENT_UUID)

    status = transport.start_polar_stream("ppg", 55, sdk_mode=True)
    assert status["status"] == "streaming"
    assert status["selected_sample_rate_hz"] == 55
    assert connection.pmd_sdk_mode is True
    assert MEASUREMENT_PPG in connection.pmd_active_streams

    content = bytes.fromhex("01 02 03 04 05 06 FF FF 7F 00 00 00")
    payload = b"\x01" + (2_000_000_000).to_bytes(8, "little") + b"\x00" + content
    transport._handle_payload(connection.address, PMD_DATA_UUID, payload)
    trend = aggregator.trend()
    assert trend.raw_ppg_available is True
    assert trend.heart_rate_bpm is None
    assert storage.count("polar_verity_ppg_frames") == 1

    # Verity Sense exposes 0 BPM on the standard HRS characteristic while raw
    # PPG SDK mode is active. It must remain an unavailable vital, not become 0.
    transport._handle_payload(connection.address, HEART_RATE_MEASUREMENT_UUID, b"\x06\x00")
    trend = aggregator.trend()
    assert trend.raw_ppg_available is True
    assert trend.heart_rate_bpm is None
    assert trend.ppg_stream_mode == "ppg"

    transport._handle_payload(connection.address, HEART_RATE_MEASUREMENT_UUID, b"\x00\x4c")
    trend = aggregator.trend()
    assert trend.heart_rate_bpm == 76
    assert trend.raw_ppg_available is True
    assert trend.ppg_stream_mode == "ppg"

    stopped = transport.stop_polar_stream(None)
    assert stopped["status"] == "stopped"
    assert stopped["heart_rate_subscription_restarted"] is True
    assert client.stop_notify_calls == [HEART_RATE_MEASUREMENT_UUID]
    assert client.start_notify_calls.count(HEART_RATE_MEASUREMENT_UUID) == 2
    assert aggregator.trend().raw_ppg_available is False
    assert aggregator.trend().ppg_stream_mode == "heart_rate"

    sender = SimpleNamespace(uuid=HEART_RATE_MEASUREMENT_UUID)
    client.callbacks[HEART_RATE_MEASUREMENT_UUID](sender, bytearray(b"\x00\x4d"))
    assert aggregator.trend().heart_rate_bpm == 77
    transport.stop()
    storage.close()
