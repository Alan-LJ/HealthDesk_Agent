"""Build daily/weekly/monthly local health records from existing SQLite data."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from healthdesk_agent.health_archive import HealthArchiveBuilder  # noqa: E402


def _date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("日期必须使用 YYYY-MM-DD 格式") from exc


def main() -> None:
    parser = argparse.ArgumentParser(
        description="从 HealthDesk SQLite 数据库生成分层健康档案。"
    )
    parser.add_argument("--agent-db", default="data/healthdesk_agent.db")
    parser.add_argument("--collector-db", default="data/local_collector.db")
    parser.add_argument("--output", default="health_records")
    parser.add_argument("--user-id", default="local-user")
    parser.add_argument("--start-date", type=_date)
    parser.add_argument("--end-date", type=_date)
    parser.add_argument(
        "--include-empty", action="store_true", help="也为没有数据的日期建立空档案"
    )
    args = parser.parse_args()
    if (args.start_date is None) != (args.end_date is None):
        parser.error("--start-date 和 --end-date 需要同时提供")
    builder = HealthArchiveBuilder(
        agent_db=args.agent_db,
        collector_db=args.collector_db,
        output_root=args.output,
        user_id=args.user_id,
    )
    result = builder.build(
        start_date=args.start_date,
        end_date=args.end_date,
        include_empty=args.include_empty,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
