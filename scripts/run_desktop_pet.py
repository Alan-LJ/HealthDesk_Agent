"""Run the HealthDesk desktop pet from a source checkout."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from healthdesk_agent.desktop_pet import main


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Start the HealthDesk desktop pet")
    parser.add_argument("--show-usage", action="store_true")
    parser.add_argument("--show-pet", action="store_true")
    parser.add_argument("--startup-report", type=Path, help=argparse.SUPPRESS)
    main(**vars(parser.parse_args()))
