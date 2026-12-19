"""Launch HealthDesk's local, intermittent screen guard or its camera-free demo."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import queue
import signal
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
GUARD_COMMANDS = ("open", "show", "pause", "quit", "start", "autostart", "dismiss")


def server_name():
    suffix = hashlib.sha256((str(ROOT.resolve())+getpass.getuser()).encode()).hexdigest()[:16]
    return "HealthDesk.ScreenGuard."+suffix


def send_command(name, command, demo=None):
    from PySide6.QtNetwork import QLocalSocket
    socket = QLocalSocket()
    socket.connectToServer(name)
    if not socket.waitForConnected(400):
        return False, None
    data = {"command": command}
    if demo is not None:
        data["demo"] = demo
    socket.write((json.dumps(data)+"\n").encode())
    socket.flush()
    socket.waitForBytesWritten(400)
    socket.waitForReadyRead(600)
    try:
        reply = json.loads(bytes(socket.readAll()))
    except ValueError:
        reply = {"ok": True, "message": "控制命令已发送到正在运行的屏幕守护。"}
    socket.disconnectFromServer()
    return True, reply


def parent_commands(commands, *, notify_only=False):
    """Only the child reads this pipe. EOF always clears a transient reminder."""
    from healthdesk_agent.screen_guard import risk_command
    allowed = ("dismiss",) if notify_only else GUARD_COMMANDS
    try:
        # Avoid leaving a daemon thread holding the interpreter's stdin buffer on exit.
        with open(sys.stdin.fileno(), "rb", buffering=0, closefd=False) as source:
            for line in source:
                try:
                    command = json.loads(line).get("command")
                    if command in allowed or risk_command(command):
                        commands.put(command)
                except (ValueError, AttributeError):
                    continue
    finally:
        commands.put("quit")


def notify_only(app, name):
    """Show an approved pet reminder without a guard window or camera, counting only its category."""
    from PySide6.QtCore import QTimer
    from healthdesk_agent.desktop_context import desktop_blocked
    from healthdesk_agent.desktop_usage import count_popup
    from healthdesk_agent.screen_alert import PinkOverlay
    from healthdesk_agent.screen_guard import TINT_SECONDS, risk_command

    commands = queue.Queue()
    threading.Thread(target=parent_commands, args=(commands,), kwargs={"notify_only": True},
                     daemon=True, name="notification-owner").start()
    overlay = PinkOverlay(app.primaryScreen(), on_notice=count_popup)
    idle_until = time.monotonic() + TINT_SECONDS
    presented = False
    timer = QTimer(app)
    timer.setInterval(100)

    def receive():
        nonlocal presented
        if (presented and not overlay.active) or (not presented and time.monotonic() >= idle_until):
            app.quit()
            return
        if desktop_blocked():
            overlay.dismiss()
            app.quit()
            return
        while not commands.empty():
            command = commands.get_nowait()
            if command in ("dismiss", "quit"):
                overlay.dismiss()
                app.quit()
                return
            if not presented:
                # An independently started guard owns the same primary screen.
                # Route there before creating a new visible surface.
                exists, _ = send_command(name, command)
                if exists:
                    if not commands.empty() and commands.get_nowait() in ("dismiss", "quit"):
                        send_command(name, "dismiss")
                    app.quit()
                    return
            overlay.notify(risk_command(command))
            presented = True

    timer.timeout.connect(receive)
    timer.start()
    try:
        return app.exec()
    finally:
        timer.stop()
        overlay.close()


def self_check(app):
    from healthdesk_agent.screen_guard_ui import GuardWindow, demo_samples
    from PySide6.QtCore import Qt
    with tempfile.TemporaryDirectory() as temporary:
        window = GuardWindow(demo=True, data_dir=Path(temporary))
        window.timer.stop()
        window.show()
        app.processEvents()
        overlay = window.overlay
        for flag in (Qt.WindowType.WindowTransparentForInput, Qt.WindowType.WindowDoesNotAcceptFocus,
                     Qt.WindowType.WindowStaysOnTopHint, Qt.WindowType.FramelessWindowHint):
            assert overlay.windowFlags() & flag
        assert overlay.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        window.policy.start()
        states = set()
        for t, distance, score, slot in demo_samples():
            window.accept_measurement({"t": t, "distance_cm": distance, "score": score, "source": "demo"}, now=t, slot=slot)
            states.add(window.policy.state)
            app.processEvents()
        assert {"mild", "strong", "normal"} <= states
        window.pause()
        assert not overlay.isVisible() and window.policy.opacity == 0
        assert window.process is None
        try:
            window.launch_worker("burst")
        except RuntimeError:
            pass
        else:
            raise AssertionError("demo must not create a camera process")
        window.shutdown()
        stub = Path(temporary) / "synthetic_camera_worker.py"
        raw = {"mode": "upper_body_v2", "neck_inclination": 2., "head_tilt": 1., "shoulder_tilt": 1.,
            "recorded_at": 1., "head_scale_ratio": .2, "screen_distance": {"reference_distance_cm": 60.,
            "iris_diameter_px": 10., "frame_width": 640, "frame_height": 480, "recorded_at": 1.},
            "face_range": {"reference_distance_cm": 60., "reference_depth": 60.,
            "frame_width": 640, "frame_height": 480, "method": "face_pnp_v1"}}
        stub.write_text('''import json, sys, time
def emit(phase, **values): print(json.dumps(dict(phase=phase, **values)),flush=True)
mode=sys.argv[sys.argv.index('--mode')+1]
emit('loading_dependencies')
emit('dependencies_ready')
emit('opening_camera',camera_index=0)
emit('started')
if mode=='watch':
    for line in sys.stdin:
        if json.loads(line).get('command')=='stop': break
emit('released')
if mode=='calibrate': emit('calibrated',calibration='''+repr(raw)+''')
elif mode=='burst': emit('measurement',source='camera',t=time.monotonic(),distance_cm=45.,score=95.)
''', encoding="utf-8")
        actual_path = Path(temporary) / "synthetic_transport"
        transport = GuardWindow(data_dir=actual_path, worker=stub, monitor_desktop=False)
        transport.timer.stop()
        transport.show()
        app.processEvents()

        def finish_child():
            deadline = time.monotonic()+5
            while transport.process is not None and time.monotonic() < deadline:
                transport.process.waitForFinished(100)
                app.processEvents()
            assert transport.process is None

        transport.calibrate()
        assert transport.level.text() == "正在校准"
        assert not transport.calibrate_button.isEnabled() and not transport.start_button.isEnabled()
        finish_child()
        assert transport.calibration_path.is_file()
        transport.start()
        transport.tick()
        finish_child()
        assert transport.policy.counts["distance"] == 1
        transport.launch_worker("watch")
        transport.process.waitForStarted(1000)
        transport.pause()
        transport.command("open")
        finish_child()
        # Resuming resets the schedule after tick() has read the current time.
        # The new measurement may therefore be due on the following tick.
        transport.tick()
        transport.tick()
        finish_child()
        reopened = transport.running and transport.policy.counts["distance"] == 1
        transport.pause()
        transport.shutdown()
        assert reopened and transport.policy.state == "paused" and transport.process is None
        print(json.dumps({"status": "ok", "states_exercised": sorted(states), "camera_opened": False,
                          "overlay_flags_checked": True, "synthetic_worker_transport": True,
                          "reopened_after_pause": True, "screen_restored": True, "ark_calls": 0}))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="ten-times accelerated synthetic measurements; no camera")
    parser.add_argument("--start", action="store_true", help="begin using existing calibration after opening")
    parser.add_argument("--managed", action="store_true",
                        help="open from the pet, resume with valid calibration and exit when the owner's stdin closes")
    parser.add_argument("--notify-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--command", choices=("show", "pause", "quit", "dismiss"), help="control the existing instance only")
    parser.add_argument("--self-check", action="store_true", help="offscreen UI/policy checks without a camera")
    parser.add_argument("--snapshot", type=Path, help="save an offscreen synthetic strong-pink UI and exit")
    args = parser.parse_args(argv)
    if args.self_check or args.snapshot:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
    try:
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QFont, QFontDatabase
        from PySide6.QtNetwork import QLocalServer
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication(sys.argv[:1])
        app.setQuitOnLastWindowClosed(False)
        if not QFontDatabase.families() and sys.platform == "win32":
            fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
            for filename in ("msyh.ttc", "msyhbd.ttc"):
                if (fonts / filename).is_file():
                    QFontDatabase.addApplicationFont(str(fonts / filename))
        app.setFont(QFont("Microsoft YaHei", 10))
        if args.notify_only:
            return notify_only(app, server_name())
        if args.command:
            exists, reply = send_command(server_name(), args.command)
            if not exists:
                print("屏幕守护当前未运行。")
                return 1
            print(json.dumps(reply, ensure_ascii=False))
            return 0 if reply.get("ok") else 2
        from healthdesk_agent.screen_guard import risk_command
        from healthdesk_agent.screen_guard_ui import GuardWindow, demo_samples
        if args.self_check:
            return self_check(app)
        if args.snapshot:
            with tempfile.TemporaryDirectory() as temporary:
                real_time = [0.]
                window = GuardWindow(demo=True, data_dir=Path(temporary), clock=lambda: real_time[0])
                window.timer.stop()
                window.policy.start()
                for t, distance, score, slot in demo_samples():
                    if t > 143:
                        break
                    real_time[0] = t / 10
                    window.overlay.expire()
                    window.accept_measurement({"t": t, "distance_cm": distance, "score": score, "source": "demo"}, now=t, slot=slot)
                window.message("模拟演示 · 视距风险升级，主屏将在 5 秒内自动恢复。")
                window.show()
                app.processEvents()
                args.snapshot.parent.mkdir(parents=True, exist_ok=True)
                if not window.grab().save(str(args.snapshot), "PNG"):
                    raise OSError("cannot save screenshot")
                window.shutdown()
            return 0
        name = server_name()
        # A deliberate pet click brings the panel forward and resumes monitoring.
        # An automatic launch must respect a pause in an existing instance.
        if args.managed:
            command = "autostart" if args.start else "open"
        else:
            command = "start" if args.start else "show"
        exists, reply = send_command(name, command, args.demo)
        if exists:
            print(json.dumps(reply, ensure_ascii=False))
            return 0 if reply.get("ok") else 2
        server = QLocalServer(app)
        if os.name != "nt":
            QLocalServer.removeServer(name)
        if not server.listen(name):
            raise RuntimeError("屏幕守护实例正在启动，请稍后重试。")
        commands = queue.Queue()
        window = GuardWindow(demo=args.demo, commands=commands)

        def accept_connections():
            while server.hasPendingConnections():
                socket = server.nextPendingConnection()
                socket._guard_buffer = b""

                def receive(s=socket):
                    s._guard_buffer += bytes(s.readAll())
                    if len(s._guard_buffer) > 4096:
                        s.disconnectFromServer()
                        return
                    if b"\n" not in s._guard_buffer:
                        return
                    try:
                        request = json.loads(s._guard_buffer.split(b"\n", 1)[0])
                        if "demo" in request and request["demo"] != window.demo:
                            response = {"ok": False, "message": "另一模式正在运行，请先退出当前屏幕守护，再切换模拟 / 实测。"}
                        elif (request.get("command") not in GUARD_COMMANDS
                              and not risk_command(request.get("command"))):
                            response = {"ok": False, "message": "无效命令"}
                        else:
                            window.command(request["command"])
                            response = {"ok": True, "demo": window.demo}
                        s.write((json.dumps(response, ensure_ascii=False)+"\n").encode())
                        s.flush()
                    except (ValueError, AttributeError):
                        pass
                    s.disconnectFromServer()
                socket.readyRead.connect(receive)
                socket.disconnected.connect(socket.deleteLater)
                if socket.bytesAvailable():
                    receive()

        server.newConnection.connect(accept_connections)
        if args.managed:
            threading.Thread(target=parent_commands, args=(commands,), daemon=True, name="screen-guard-owner").start()
        signal.signal(signal.SIGINT, lambda *_: window.shutdown())
        if not (args.managed and args.start and window.desktop_quiet):
            window.show()
        if args.managed or args.start or args.demo:
            QTimer.singleShot(0, window.start)
        try:
            return app.exec()
        finally:
            window.overlay.dismiss()
            if window.process is not None:
                process = window.process
                process.closeWriteChannel()
                if not process.waitForFinished(4000):
                    process.kill()
                    process.waitForFinished(1000)
            if not window.log_file.closed:
                window.finish_shutdown()
            server.close()
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        parser.exit(2, f"屏幕守护启动失败：{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
