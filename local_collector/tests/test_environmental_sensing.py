import pytest

from local_collector.parsers.environmental_sensing_parser import parse_humidity, parse_temperature
from local_collector.services.environment_aggregator import EnvironmentAggregator
from local_collector.transports.ble_transport import classify_heart_rate_source


def test_parses_standard_ess_temperature_and_humidity():
    assert parse_temperature((2434).to_bytes(2, "little", signed=True)) == 24.34
    assert parse_temperature((-525).to_bytes(2, "little", signed=True)) == -5.25
    assert parse_humidity((4860).to_bytes(2, "little")) == 48.6


def test_rejects_invalid_environment_payloads():
    with pytest.raises(ValueError):
        parse_temperature(b"\x01")
    with pytest.raises(ValueError):
        parse_humidity((12000).to_bytes(2, "little"))


def test_environment_aggregator_combines_partial_characteristics():
    aggregator = EnvironmentAggregator()
    first = aggregator.update(temperature_c=23.5, device_address="AA", at=100)
    assert first.temperature_c == 23.5
    assert first.signal_quality == "medium"
    complete = aggregator.update(humidity_percent=45.0, device_address="AA", at=101)
    assert complete.temperature_c == 23.5
    assert complete.humidity_percent == 45.0
    assert complete.signal_quality == "high"
    assert aggregator.reading(now=500).signal_quality == "low"


def test_classifies_optical_and_chest_strap_sources():
    assert classify_heart_rate_source("Polar Verity Sense 123") == ("polar_verity_sense", "optical_ppg")
    assert classify_heart_rate_source("Polar H10 456") == ("polar_h10", "ecg_chest_strap")
