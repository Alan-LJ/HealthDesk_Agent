import os
import json
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from healthdesk_agent.posture import PostureSnapshot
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


def test_connected_ble_devices_are_rendered_first_and_keep_selection(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path)
    window.show()
    app.processEvents()

    devices = [
        {
            "name": "Nearby One",
            "address": "AA:01",
            "rssi": -30,
            "service_uuids": [],
            "available": True,
        },
        {
            "name": "Connected Sensor",
            "address": "BB:02",
            "rssi": -60,
            "service_uuids": ["1809"],
            "available": True,
        },
        {
            "name": "Nearby Two",
            "address": "CC:03",
            "rssi": -40,
            "service_uuids": [],
            "available": True,
        },
    ]
    window._show_ble_devices(devices)
    window.ble_device_table.selectRow(1)

    window._show_ble_connections([{"name": "Connected Sensor", "address": "bb:02"}])

    assert [device["address"] for device in window._ble_devices] == ["BB:02", "AA:01", "CC:03"]
    assert window.ble_device_table.item(0, 0).text() == "Connected Sensor（已连接）"
    assert window.ble_device_table.item(0, 1).text() == "BB:02"
    assert window.ble_device_table.currentRow() == 0

    window._show_ble_connections([])

    assert [device["address"] for device in window._ble_devices] == ["AA:01", "BB:02", "CC:03"]
    assert window.ble_device_table.currentRow() == 1
    window.close()


def test_agent_status_recovers_after_a_successful_push(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path)
    window.show()
    app.processEvents()

    window.push_checkbox.blockSignals(True)
    window.push_checkbox.setChecked(True)
    window.push_checkbox.blockSignals(False)
    window._show_ble_connections([{"name": "Polar Sense TEST", "address": "AA:BB"}])

    window._show_agent_status(False, "Agent API 不可用：HTTP 422")
    assert "Agent 暂不可用" in window.ble_status.text()

    window._show_agent_status(True, "ppg_vital 已推送到 Agent")
    assert window.ble_status.text() == "● 已连接 1 个：Polar Sense TEST"
    window.close()


def test_stop_button_stops_all_active_pmd_streams(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path)
    window.show()
    app.processEvents()
    calls = []

    def stop_polar_stream(stream_type, disable_sdk_mode=True):
        calls.append((stream_type, disable_sdk_mode))
        return {"status": "stopped", "stream_type": "all"}

    class FinishedSignal:
        def connect(self, callback):
            callback()

    def run_task(function, on_result, _error_title):
        result = function()
        if on_result:
            on_result(result)
        return SimpleNamespace(signals=SimpleNamespace(finished=FinishedSignal()))

    window.ble.stop_polar_stream = stop_polar_stream
    window._run_task = run_task
    window.polar_stream_combo.setCurrentIndex(1)
    window.stop_polar_stream()

    assert calls == [(None, True)]
    assert window.polar_stream_status.text() == "PMD：已停止"
    window.close()


def test_collector_replaces_gatt_panel_with_posture_assessment(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path)
    window.show()
    app.processEvents()

    posture_group = window.findChild(
        type(window.posture_start_button.parentWidget()), "postureAssessmentGroup"
    )
    assert posture_group is not None
    assert posture_group.title() == "本地坐姿评估"
    assert window.posture_start_button.text() == "启动坐姿评估"
    assert window.posture_recalibrate_button.text() == "重新校准"
    assert not hasattr(window, "gatt_table")
    window.close()


def test_collector_starts_stops_and_persists_posture_session(
    tmp_path, monkeypatch
):
    app = QApplication.instance() or QApplication([])

    class FakePostureWorker:
        def __init__(self, config, event_queue):
            self.config = config
            self.event_queue = event_queue
            self.running = False
            self.preview_enabled = False
            self.camera_description = "测试摄像头"

        def set_preview_enabled(self, enabled):
            self.preview_enabled = enabled

        def start(self):
            self.running = True

        def stop(self):
            self.running = False

        def request_recalibration(self):
            pass

        def latest_preview_png(self):
            return None

    monkeypatch.setattr(
        "local_collector.ui.main_window.CameraPostureWorker", FakePostureWorker
    )
    window = MainWindow(tmp_path)
    window.show()
    app.processEvents()

    window.start_posture_assessment()
    assert window.posture_worker is not None
    assert window.posture_worker.running is True
    assert window.posture_worker.preview_enabled is True
    assert window.posture_start_button.isEnabled() is False
    config_path = tmp_path / "desktop_pet" / "config.json"
    assert json.loads(config_path.read_text(encoding="utf-8"))["posture_enabled"] is True

    snapshot = PostureSnapshot(
        camera_index=0,
        person_detected=True,
        calibrated=True,
        posture_state="good",
        score=92,
        angles=None,
        confidence=0.88,
        observed_at="2026-08-22T10:00:00+00:00",
    )
    window._record_posture_snapshot(snapshot)
    assert window.storage.count("sensor_samples") == 1

    window.stop_posture_assessment()
    assert window.posture_worker is None
    assert window.posture_start_button.isEnabled() is True
    assert json.loads(config_path.read_text(encoding="utf-8"))["posture_enabled"] is False
    window.close()
