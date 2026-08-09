import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from local_collector.storage.models import PolarVerityPpgFrame
from local_collector.ui.main_window import MainWindow
from local_collector.ui.widgets import PpgWaveformWidget


def test_waveform_buffer_keeps_sample_major_three_channel_data():
    app = QApplication.instance() or QApplication([])
    widget = PpgWaveformWidget(window_seconds=2)
    widget.append_samples([[10, 20, 30], [11, 18, 35]], 55)

    assert widget.sample_rate_hz == 55
    assert widget.sample_count == 2
    assert widget.current_values == (11, 18, 35)


def test_waveform_pause_freezes_preview_without_mutating_existing_data():
    app = QApplication.instance() or QApplication([])
    widget = PpgWaveformWidget(window_seconds=2)
    widget.append_samples([[1, 2, 3]], 55)
    widget.set_paused(True)
    widget.append_samples([[4, 5, 6]], 55)

    assert widget.paused is True
    assert widget.sample_count == 1
    assert widget.current_values == (1, 2, 3)


def test_waveform_uses_rolling_window_capacity():
    app = QApplication.instance() or QApplication([])
    widget = PpgWaveformWidget(window_seconds=2)
    widget.append_samples([[index, index + 1, index + 2] for index in range(150)], 55)

    assert widget.sample_count == 110
    assert widget.current_values == (149, 150, 151)


def test_main_window_routes_raw_ppg_frame_to_waveform(tmp_path):
    app = QApplication.instance() or QApplication([])
    window = MainWindow(tmp_path)
    frame = PolarVerityPpgFrame(
        pmd_timestamp_ns=2_000_000_000,
        sample_rate_hz=55,
        frame_type=0,
        compressed=True,
        channels=[[100, 200, 300], [110, 205, 290]],
        ambient=[10, 11],
        raw_payload_hex="010203",
    )

    window._show_ppg_frame(frame)

    assert window.realtime_tabs.tabText(0) == "PPG 波形"
    assert window.ppg_waveform.sample_count == 2
    assert window.ppg_waveform.current_values == (110, 205, 290)
    assert window.ppg_frame_card.value_label.text() == "2"
    window.close()
