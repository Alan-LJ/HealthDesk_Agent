import csv
from pathlib import Path

import pytest

from healthdesk_agent.rag.answer_evaluation import HUMAN_FIELDS, summarise_human_review


def test_summarise_human_review_csv(tmp_path: Path):
    path = tmp_path / "review.csv"
    fields = [*HUMAN_FIELDS, "reviewer", "notes"]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow(
            {
                **{field: 4 for field in HUMAN_FIELDS},
                "reviewer": "reviewer-a",
                "notes": "",
            }
        )
    report = summarise_human_review(path)
    assert report["reviewed_cases"] == 1
    assert report["rubric_averages"]["answer_correctness_1_5"] == 4.0


def test_summarise_human_review_rejects_incomplete_csv(tmp_path: Path):
    path = tmp_path / "review.csv"
    fields = [*HUMAN_FIELDS, "reviewer", "notes"]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow({"reviewer": "reviewer-a"})
    with pytest.raises(ValueError, match="未填写 answer_correctness"):
        summarise_human_review(path)
