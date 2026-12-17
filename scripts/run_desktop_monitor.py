"""Manage the current user's D4 controls. No Agent, camera, or BLE startup."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import socket
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from healthdesk_agent.desktop_context import desktop_summary, get_preferences, update_preferences
from healthdesk_agent.desktop_service import DesktopMonitor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    command = parser.add_mutually_exclusive_group(required=True)
    for flag in ("enable", "disable", "status", "watch", "meeting", "end-meeting"):
        command.add_argument("--" + flag, action="store_true")
    opts = parser.parse_args()
    if opts.enable or opts.disable:
        update_preferences(enabled=opts.enable)
    elif opts.meeting or opts.end_meeting:
        update_preferences(manual_meeting=opts.meeting)
    elif opts.watch:
        # Optional companion for sessions without HealthDesk UI or API.
        # Normal app processes manage their own worker; all share one lease.
        worker = DesktopMonitor()
        missed = 0
        try:
            while get_preferences()["enabled"]:
                try:
                    with socket.create_connection(("127.0.0.1", 5600), timeout=0.4):
                        missed = 0
                except OSError:
                    missed += 1
                    if missed >= 3:
                        break
                worker.poll()
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        finally:
            worker.stop()
        return
    print(json.dumps(desktop_summary(), ensure_ascii=False))


if __name__ == "__main__":
    main()

