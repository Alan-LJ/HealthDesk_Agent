"""Small retrieval regression set for the checked-in HealthDesk corpus."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .service import HealthKnowledgeService


def evaluate_retrieval(
    service: HealthKnowledgeService,
    query_file: str | Path,
    *,
    top_k: int = 5,
) -> dict[str, Any]:
    cases = json.loads(Path(query_file).read_text(encoding="utf-8"))
    results = []
    passed = 0
    for case in cases:
        response = service.search(
            case["query"],
            top_k=top_k,
            audience=case.get("audience", "health"),
            domains=case.get("domains", []),
        )
        returned = [hit["source_id"] for hit in response["hits"]]
        expected = set(case["expected_source_ids"])
        source_ok = bool(expected.intersection(returned))
        expected_page = case.get("expected_top_page")
        page_ok = bool(
            expected_page is None
            or (
                response["hits"]
                and response["hits"][0].get("page_start") is not None
                and int(response["hits"][0]["page_start"]) <= int(expected_page)
                <= int(response["hits"][0].get("page_end") or response["hits"][0]["page_start"])
            )
        )
        ok = source_ok and page_ok
        passed += int(ok)
        results.append(
            {
                **case,
                "passed": ok,
                "source_passed": source_ok,
                "page_passed": page_ok,
                "returned_source_ids": returned,
                "returned_top_page": response["hits"][0].get("page_start") if response["hits"] else None,
            }
        )
    return {
        "cases": len(cases),
        "passed": passed,
        "recall_at_k": passed / max(1, len(cases)),
        "top_k": top_k,
        "results": results,
    }
