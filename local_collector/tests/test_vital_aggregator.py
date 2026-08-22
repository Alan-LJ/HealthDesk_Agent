import pytest

from local_collector.services.vital_aggregator import VitalAggregator


def test_vital_aggregator_empty():
    trend = VitalAggregator().trend(now=100)
    assert trend.heart_rate_bpm is None
    assert trend.rmssd_ms is None
    assert trend.signal_quality == "unknown"
    assert trend.confidence == 0.0


def test_vital_aggregator_rmssd():
    aggregator = VitalAggregator()
    trend = aggregator.add_sample(75, [800.0, 810.0, 790.0, 805.0, 795.0], at=100)
    assert trend.avg_hr_30s == 75
    assert trend.rr_count_60s == 5
    assert trend.rmssd_ms == pytest.approx((100 + 400 + 225 + 100) ** 0.5 / 2)
    assert trend.signal_quality == "high"
    assert trend.confidence == 0.95


def test_vital_aggregator_quality_ages():
    aggregator = VitalAggregator()
    aggregator.add_sample(75, at=100)
    assert aggregator.trend(now=120).signal_quality == "medium"
    assert aggregator.trend(now=131).signal_quality == "low"


def test_vital_aggregator_tracks_raw_ppg_without_claiming_heart_rate():
    aggregator = VitalAggregator()
    trend = aggregator.update_ppg_stream(55, 3, at=100, reset_vitals=True)
    assert trend.heart_rate_bpm is None
    assert trend.raw_ppg_available is True
    assert trend.ppg_stream_mode == "ppg"
    assert trend.ppg_sample_rate_hz == 55
    assert trend.ppg_channel_count == 3

    resumed = aggregator.resume_heart_rate_stream(at=101)
    assert resumed.heart_rate_bpm is None
    assert resumed.raw_ppg_available is False
    assert resumed.ppg_stream_mode == "heart_rate"
    assert resumed.ppg_sample_rate_hz is None
    assert resumed.ppg_channel_count is None


def test_vital_aggregator_accepts_polar_ppi_batch():
    trend = VitalAggregator().add_ppi_samples(72, [800.0, 810.0, 790.0, 805.0, 795.0], at=100)
    assert trend.heart_rate_bpm == 72
    assert trend.ppg_stream_mode == "ppi"
    assert trend.rr_count_60s == 5
    assert trend.raw_ppg_available is False
