import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from local_collector.storage.models import VitalTrend
from local_collector.storage.db import SQLiteStorage
from local_collector.ui.main_window import MainWindow


def test_ble_metric_cards_have_stable_non_overlapping_grid(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path)
    window.resize(1440, 900)
    window.show()
    app.processEvents()

    window._show_trend(
        VitalTrend(
            heart_rate_bpm=76,
            avg_hr_30s=75.5,
            avg_hr_60s=74.8,
            ppg_stream_mode="ppg",
            ppg_sample_rate_hz=55,
            ppg_channel_count=3,
            raw_ppg_available=True,
            signal_quality="medium",
            confidence=0.75,
            last_update_time="2026-08-05T08:28:47.912487+00:00",
        )
    )
    app.processEvents()
    assert window.hr_card.value_label.text() == "76"
    assert window.hr_card.value_label.width() >= 40
    assert window.last_update_label.text() == "最后更新：2026-08-05 16:28:47（北京时间）"

    cards = [
        window.hr_card,
        window.avg30_card,
        window.avg60_card,
        window.rmssd_card,
        window.quality_card,
        window.rr_card,
        window.raw_ppg_card,
        window.ppg_frame_card,
        window.temperature_card,
        window.humidity_card,
    ]
    assert all(card.height() >= 70 for card in cards)
    assert len({(card.x(), card.y()) for card in cards}) == len(cards)
    for index, card in enumerate(cards):
        assert all(not card.geometry().intersects(other.geometry()) for other in cards[index + 1 :])

    window.close()


def test_collector_loads_registered_ble_device_for_direct_reconnect(tmp_path):
    storage = SQLiteStorage(tmp_path / "local_collector.db")
    storage.remember_ble_device("AA:BB", "Polar Sense TEST", ["180d"], -35)
    storage.close()

    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path)
    window.show()
    app.processEvents()

    assert window.ble_device_table.rowCount() == 1
    assert window.ble_device_table.currentRow() == 0
    assert window._ble_devices[0]["address"] == "AA:BB"
    assert window.fast_scan_checkbox.isChecked() is True
    assert "可直接连接" in window.ble_status.text()
    window.close()
