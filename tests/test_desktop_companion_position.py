import json
from types import SimpleNamespace

import app.desktop_companion as desktop_companion
from app.desktop_companion import DesktopCompanion, _resolve_restored_position


def test_resolve_restored_position_keeps_position_on_connected_secondary_screen():
    screens = [(0, 0, 1920, 1080), (1920, 0, 3840, 1080)]

    position = _resolve_restored_position(
        (2200, 180),
        (380, 520),
        screens,
        screens[0],
    )

    assert position == (2200, 180)


def test_resolve_restored_position_centers_on_primary_when_secondary_is_disconnected():
    primary = (0, 0, 1920, 1080)

    position = _resolve_restored_position(
        (2200, 180),
        (380, 520),
        [primary],
        primary,
    )

    assert position == (770, 280)


def test_restore_position_applies_primary_center_for_stale_secondary_coordinates(tmp_path, monkeypatch):
    position_file = tmp_path / "desktop_companion_position.json"
    position_file.write_text(json.dumps({"x": 2200, "y": 180}), encoding="utf-8")
    monkeypatch.setattr(desktop_companion, "POSITION_FILE", position_file)

    class FakeRoot:
        def __init__(self) -> None:
            self.geometry_value = ""

        def geometry(self, value: str) -> None:
            self.geometry_value = value

    companion = DesktopCompanion.__new__(DesktopCompanion)
    companion.root = FakeRoot()
    companion.canvas_w = 380
    companion.canvas_h = 520
    companion._virtual_screen_bounds = lambda: (0, 0, 1920, 1080)
    companion._screen_layout = lambda: ([(0, 0, 1920, 1080)], (0, 0, 1920, 1080))

    companion._restore_position()

    assert companion.root.geometry_value == "380x520+770+280"


def test_drag_above_screen_origin_keeps_negative_absolute_y_coordinate():
    class FakeRoot:
        @staticmethod
        def winfo_x() -> int:
            return 400

        @staticmethod
        def winfo_y() -> int:
            return 100

    companion = DesktopCompanion.__new__(DesktopCompanion)
    companion.root = FakeRoot()
    companion.was_dragged = False
    companion._clamp_position = lambda x, y: (x, y)
    applied_positions: list[tuple[int, int]] = []
    companion._apply_window_geometry = lambda x, y: applied_positions.append((x, y))

    companion._on_press(SimpleNamespace(x_root=500, y_root=300))
    companion._on_drag(SimpleNamespace(x_root=500, y_root=150))

    assert companion.was_dragged is True
    assert applied_positions == [(400, -50)]


def test_windows_geometry_uses_set_window_pos_for_negative_coordinates(monkeypatch):
    class FakeNativeCall:
        def __init__(self, result) -> None:
            self.result = result
            self.args = ()
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            self.args = args
            return self.result

    class FakeSetWindowPos:
        def __init__(self) -> None:
            self.args = ()
            self.argtypes = None
            self.restype = None

        def __call__(self, *args):
            self.args = args
            return 1

    class FakeRoot:
        def __init__(self) -> None:
            self.fallback_geometry = None

        @staticmethod
        def update_idletasks() -> None:
            return None

        @staticmethod
        def winfo_id() -> int:
            return 123

        def geometry(self, value: str) -> None:
            self.fallback_geometry = value

    get_ancestor = FakeNativeCall(456)
    set_window_pos = FakeSetWindowPos()
    monkeypatch.setattr(desktop_companion.sys, "platform", "win32")
    monkeypatch.setattr(
        desktop_companion.ctypes,
        "windll",
        SimpleNamespace(
            user32=SimpleNamespace(
                GetAncestor=get_ancestor,
                SetWindowPos=set_window_pos,
            )
        ),
    )

    companion = DesktopCompanion.__new__(DesktopCompanion)
    companion.root = FakeRoot()
    companion.canvas_w = 380
    companion.canvas_h = 520

    companion._apply_window_geometry(-120, -80)

    assert get_ancestor.args[1] == desktop_companion.GA_ROOT
    assert set_window_pos.args[0] == 456
    assert set_window_pos.args[2:6] == (-120, -80, 380, 520)
    assert companion.root.fallback_geometry is None
