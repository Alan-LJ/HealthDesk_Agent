import json
from pathlib import Path

import pytest

from healthdesk_agent.rag.evaluation import (
    evaluate_retrieval,
    load_evaluation_cases,
    retrieval_report_markdown,
)


class FakeKnowledgeService:
    def __init__(self, db_path: Path, responses: dict[str, list[dict]]) -> None:
        self.db_path = db_path
        self.responses = responses

    def status(self) -> dict:
        return {"ready": True, "embedding_model": "fake-embedding"}

    def search(self, query: str, **_kwargs) -> dict:
        return {
            "query": query,
            "retrieval_mode": "fake",
            "hits": self.responses[query],
        }


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )


def test_loader_excludes_drafts_and_validates_answerable_cases(tmp_path: Path):
    gold = tmp_path / "gold.jsonl"
    _write_jsonl(
        gold,
        [
            {
                "id": "verified",
                "query": "verified question",
                "answerable": True,
                "relevant_source_ids": ["source-a"],
                "annotation_status": "verified",
                "split": "dev",
            },
            {
                "id": "draft",
                "query": "draft question",
                "answerable": False,
                "annotation_status": "draft",
            },
        ],
    )
    assert [case["id"] for case in load_evaluation_cases(gold)] == ["verified"]
    assert len(load_evaluation_cases(gold, include_drafts=True)) == 2
    assert [case["id"] for case in load_evaluation_cases(gold, split="dev")] == [
        "verified"
    ]


def test_loader_selects_chunk_labels_for_active_embedding_profile(tmp_path: Path):
    gold = tmp_path / "profile-gold.jsonl"
    _write_jsonl(
        gold,
        [
            {
                "id": "profile-labels",
                "query": "profile-aware labels",
                "answerable": True,
                "relevant_source_ids": ["source-a"],
                "relevant_chunk_ids": ["legacy-chunk"],
                "chunk_relevance": {"legacy-chunk": 3},
                "chunk_relevance_by_profile": {
                    "rag-multilingual-e5-large-v1": {"e5-child-a": 3, "e5-child-b": 2}
                },
            }
        ],
    )

    legacy = load_evaluation_cases(gold)
    e5 = load_evaluation_cases(
        gold,
        chunk_label_profile="rag-multilingual-e5-large-v1",
    )

    assert legacy[0]["relevant_chunk_ids"] == ["legacy-chunk"]
    assert e5[0]["relevant_chunk_ids"] == ["e5-child-a", "e5-child-b"]
    assert e5[0]["chunk_relevance"]["e5-child-a"] == 3


def test_evaluator_separates_source_page_chunk_and_abstention(tmp_path: Path):
    db = tmp_path / "knowledge.db"
    db.write_bytes(b"evaluation fixture")
    gold = tmp_path / "gold.jsonl"
    _write_jsonl(
        gold,
        [
            {
                "id": "answerable",
                "query": "answerable question",
                "answerable": True,
                "split": "dev",
                "domain": "office_health",
                "relevant_source_ids": ["source-a"],
                "relevant_chunk_ids": ["chunk-good"],
                "relevant_pages": [
                    {"source_id": "source-a", "page_start": 5, "page_end": 5}
                ],
            },
            {
                "id": "unanswerable",
                "query": "unanswerable question",
                "answerable": False,
                "split": "dev",
            },
        ],
    )
    service = FakeKnowledgeService(
        db,
        {
            "answerable question": [
                {
                    "source_id": "source-a",
                    "chunk_id": "chunk-good",
                    "page_start": 5,
                    "page_end": 5,
                    "score": 0.9,
                },
                {
                    "source_id": "source-a",
                    "chunk_id": "duplicate-from-same-source",
                    "page_start": 6,
                    "page_end": 6,
                    "score": 0.8,
                },
            ],
            "unanswerable question": [
                {
                    "source_id": "wrong-source",
                    "chunk_id": "wrong-chunk",
                    "page_start": 1,
                    "page_end": 1,
                    "score": 0.2,
                }
            ],
        },
    )
    report = evaluate_retrieval(service, gold, top_k=2, ks=[1, 2], warmup=False)
    metrics = report["metrics_by_k"]["2"]
    assert metrics["source_hit_rate"] == 1.0
    assert metrics["page_hit_rate"] == 1.0
    assert metrics["chunk_recall"] == 1.0
    assert metrics["duplicate_source_rate"] == 0.5
    assert report["answerability"]["abstention"]["fn"] == 1
    sweep = report["answerability"]["threshold_sweep"]
    assert sweep["available"] is True
    assert sweep["diagnostic_best"]["balanced_accuracy"] == 1.0
    markdown = retrieval_report_markdown({"fake": report})
    assert "Chunk Recall" in markdown
    assert "不可回答与拒答" in markdown


def test_answerable_case_without_gold_is_rejected(tmp_path: Path):
    gold = tmp_path / "invalid.jsonl"
    _write_jsonl(gold, [{"query": "question", "answerable": True}])
    with pytest.raises(ValueError, match="needs relevant_source_ids"):
        load_evaluation_cases(gold)
