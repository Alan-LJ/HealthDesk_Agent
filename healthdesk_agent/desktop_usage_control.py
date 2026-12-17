"""Private controls for the daily usage window launched by Xiao Jia."""
from __future__ import annotations

import json
import os
import sys
import threading

from PySide6.QtCore import QObject, Qt, Signal, Slot


class _PetControls(QObject):
    command = Signal(str)

    @Slot(str)
    def apply(self, command: str) -> None:
        window = self.parent()
        if command == "quit":
            window.close()
        elif command == "show":
            window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
            window.show()
            window.raise_()
            window.activateWindow()
            window.refresh()

    def read_pipe(self) -> None:
        # Avoid holding Python's buffered stdin lock during interpreter shutdown.
        try:
            with open(sys.stdin.fileno(), "rb", buffering=0, closefd=False) as source:
                for line in source:
                    try:
                        command = json.loads(line).get("command")
                    except (ValueError, AttributeError):
                        continue
                    if command == "quit":
                        break
                    if command == "show":
                        self.command.emit(command)
        except (OSError, ValueError, AttributeError):
            pass
        self.command.emit("quit")  # Also close if the pet disappears without a quit command.


def bind_pet_controls(window) -> None:
    """Leave independently opened windows alone. Only the pet provides a pipe."""
    if os.environ.get("HDA_USAGE_MANAGED") != "1":
        return
    controls = _PetControls(window)
    controls.command.connect(controls.apply, Qt.ConnectionType.QueuedConnection)
    threading.Thread(target=controls.read_pipe, name="usage-pet-control", daemon=True).start()
