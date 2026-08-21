import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from healthdesk_agent.schemas import FeatureEnvelope
from local_collector.plugins.builtin_ble import (
    BTHOME_SERVICE_UUID,
    DEMO_ENVIRONMENT_SERVICE_UUID,
    BTHomeV2AdvertisementDecoder,
    build_builtin_ble_capabilities,
)
from local_collector.protocols.advertisements import BleAdvertisementFrame, DecoderRegistry
from local_collector.protocols.gatt import GattDecodeContext, GattDecoderRegistry
from local_collector.services.event_bus import EventBus
from local_collector.services.vital_aggregator import VitalAggregator
from local_collector.storage.db import SQLiteStorage
from local_collector.transports.ble_transport import BLETransport, HEART_RATE_MEASUREMENT_UUID


def _frame(**overrides):
    values = {
        "address": "AA:BB:CC:DD:EE:FF",
        "local_name": "Office sensor",
        "rssi": -55,
        "service_data": {},
        "observed_at": datetime(2026, 8, 20, tzinfo=timezone.utc),
    }
    values.update(overrides)
    return BleAdvertisementFrame(**values)


def test_advertisement_frame_copies_and_normalizes_bleak_data():
    advertisement = SimpleNamespace(
        local_name="Env",
        rssi=-42,
        service_uuids=["FCD2"],
        manufacturer_data={76: bytearray(b"\x01\x02")},
        service_data={"FCD2": bytearray(b"\x40")},
        tx_power=-8,
    )
    frame = BleAdvertisementFrame.from_scan(
        SimpleNamespace(address="AA", name="fallback"), advertisement
    )

    assert frame.local_name == "Env"
    assert frame.service_uuids == (BTHOME_SERVICE_UUID,)
    assert frame.manufacturer_data == {76: b"\x01\x02"}
    assert frame.service_data == {BTHOME_SERVICE_UUID: b"\x40"}
    advertisement.manufacturer_data[76][0] = 0xFF
    assert frame.manufacturer_data[76] == b"\x01\x02"


def test_decoder_registry_is_ordered_reversible_and_failure_isolated():
    feature = FeatureEnvelope(
        sensor_id="test:AA",
        sensor_kind="sensor_health",
        observed_at=datetime.now(timezone.utc),
        payload={"connected": True},
    )

    class Broken:
        id = "broken"
        priority = 200

        def match(self, frame):
            return 1.0

        def decode(self, frame):
            raise ValueError("bad packet")

    class Working:
        id = "working"
        priority = 100

        def match(self, frame):
            return 0.8

        def decode(self, frame):
            return [feature]

    registry = DecoderRegistry()
    dispose_broken = registry.register(Broken())
    registry.register(Working())
    outcome = registry.decode(_frame())

    assert outcome.matched_decoder_ids == ("broken", "working")
    assert outcome.features[0].feature is feature
    assert outcome.errors[0].decoder_id == "broken"
    dispose_broken()
    assert registry.decode(_frame()).matched_decoder_ids == ("working",)


def test_bthome_v2_decodes_validated_environment_and_battery_features():
    # Device info 0x40 = BTHome v2, unencrypted. Object 0x02 is signed
    # temperature * .01; object 0x03 is humidity * .01.
    payload = bytes.fromhex("40 00 07 01 58 02 C4 09 03 BF 13")
    outcome = DecoderRegistry()
    outcome.register(BTHomeV2AdvertisementDecoder())
    decoded = outcome.decode(_frame(service_data={"fcd2": payload}))

    environment = next(item.feature for item in decoded.features if item.feature.sensor_kind == "environment")
    health = next(item.feature for item in decoded.features if item.feature.sensor_kind == "sensor_health")
    assert environment.sequence == 7
    assert environment.payload["temperature_c"] == 25.0
    assert environment.payload["humidity_percent"] == 50.55
    assert health.payload["battery_percent"] == 88


def test_bthome_encrypted_payload_is_reported_without_crashing_registry():
    registry = DecoderRegistry()
    registry.register(BTHomeV2AdvertisementDecoder())
    decoded = registry.decode(_frame(service_data={BTHOME_SERVICE_UUID: b"\x41"}))
    assert decoded.features == ()
    assert "Encrypted" in decoded.errors[0].message


def test_profiles_install_only_selected_protocol_capabilities():
    polar = build_builtin_ble_capabilities("polar-office")
    ykt = build_builtin_ble_capabilities("ykt-s06")
    demo = build_builtin_ble_capabilities("demo")
    try:
        assert "hda.ble.polar-pmd" in polar.gatt_decoders.decoder_ids()
        assert "hda.ble.ess" in polar.gatt_decoders.decoder_ids()
        assert "hda.ble.ykt-s06" in polar.advertisement_decoders.decoder_ids()
        assert ykt.gatt_decoders.decoder_ids() == ("hda.ble.ess",)
        assert ykt.advertisement_decoders.decoder_ids() == ("hda.ble.ykt-s06",)
        assert demo.gatt_decoders.decoder_ids() == ()
        assert demo.advertisement_decoders.decoder_ids() == (
            "hda.ble.demo-advertisement",
        )

        payload = b"\x01" + (2345).to_bytes(2, "little", signed=True) + (4567).to_bytes(2, "little")
        decoded = demo.advertisement_decoders.decode(
            _frame(service_data={DEMO_ENVIRONMENT_SERVICE_UUID: payload})
        )
        assert decoded.features[0].feature.payload["temperature_c"] == 23.45
        assert decoded.features[0].feature.payload["humidity_percent"] == 45.67
    finally:
        polar.close()
        ykt.close()
        demo.close()


def test_builtin_capability_install_rolls_back_partial_registrations():
    class ExistingPolarDecoder:
        id = "hda.ble.polar-pmd"
        priority = 1

        def supports(self, context):
            return False

        def decode(self, context):
            raise AssertionError("not called")

    advertisements = DecoderRegistry()
    gatt = GattDecoderRegistry()
    gatt.register(ExistingPolarDecoder())

    with pytest.raises(ValueError, match="already registered"):
        build_builtin_ble_capabilities(
            "polar-office",
            advertisement_decoders=advertisements,
            gatt_decoders=gatt,
        )

    assert advertisements.decoder_ids() == ()
    assert gatt.decoder_ids() == ("hda.ble.polar-pmd",)


def test_standard_heart_rate_gatt_decoder_preserves_existing_contract():
    capabilities = build_builtin_ble_capabilities("generic-ble")
    try:
        decoded = capabilities.gatt_decoders.decode(
            GattDecodeContext("AA", "Heart Rate", HEART_RATE_MEASUREMENT_UUID, b"\x00\x48")
        )
        assert decoded is not None
        assert decoded.parser_name == "ble_heart_rate_measurement"
        assert decoded.parsed["heart_rate_bpm"] == 72
    finally:
        capabilities.close()


def test_ble_scan_routes_broadcast_environment_into_storage_and_events(tmp_path, monkeypatch):
    address = "AA:BTHOME"
    payload = bytes.fromhex("40 02 C4 09 03 BF 13")

    class FakeBleakScanner:
        def __init__(self, detection_callback):
            self.detection_callback = detection_callback

        async def start(self):
            self.detection_callback(
                SimpleNamespace(address=address, name="BTHome office"),
                SimpleNamespace(
                    local_name="BTHome office",
                    rssi=-50,
                    service_uuids=["fcd2"],
                    manufacturer_data={},
                    service_data={"fcd2": payload},
                    tx_power=None,
                ),
            )

        async def stop(self):
            return None

    monkeypatch.setitem(sys.modules, "bleak", SimpleNamespace(BleakScanner=FakeBleakScanner))
    storage = SQLiteStorage(tmp_path / "collector.db")
    storage.remember_ble_device(address, "BTHome office", ["fcd2"], -50)
    events = EventBus()
    readings = []
    events.subscribe("environment", readings.append)
    transport = BLETransport(storage, VitalAggregator(), events)
    try:
        transport.scan(timeout=5, stop_on_known=True)
        assert storage.count("sensor_samples") == 1
        assert readings[-1].temperature_c == 25.0
        assert readings[-1].humidity_percent == 50.55
        assert readings[-1].device_address == address
    finally:
        transport.stop()
        storage.close()
