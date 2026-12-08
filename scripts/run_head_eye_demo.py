"""Launch the standalone, offline head-eye evidence replay dashboard."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "healthdesk_agent"))
from head_eye_demo import main

if __name__ == "__main__":
    raise SystemExit(main())
