"""Run the HealthDesk desktop pet from a source checkout."""

from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from healthdesk_agent.desktop_pet import main


if __name__ == "__main__":
    main(show_usage="--show-usage" in sys.argv[1:])
