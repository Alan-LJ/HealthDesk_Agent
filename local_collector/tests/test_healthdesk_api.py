from local_collector.adapters.healthdesk_api import HealthDeskApiClient
from local_collector.storage.models import EnvironmentReading, VitalTrend


def test_builds_versioned_feature_envelopes():
    client = HealthDeskApiClient(base_url="http://127.0.0.1:1")
    vital = client.feature_envelope(
        VitalTrend(
            source="polar_verity_sense",
            device_type="optical_ppg",
            heart_rate_bpm=72,
            last_update_time="2026-08-03T00:00:00+00:00",
        )
    )
    environment = client.feature_envelope(
        EnvironmentReading(
            device_address="AA:BB",
            temperature_c=24.0,
            humidity_percent=45.0,
            last_update_time="2026-08-03T00:00:01+00:00",
        )
    )
    assert vital["schema_version"] == "1.0"
    assert vital["sensor_kind"] == "ppg_vital"
    assert vital["payload"]["heart_rate_bpm"] == 72
    assert environment["sensor_kind"] == "environment"
    assert environment["sensor_id"] == "AA:BB"
