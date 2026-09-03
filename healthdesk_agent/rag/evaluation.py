"""Reproducible retrieval evaluation for the checked-in HealthDesk corpus.

The evaluator deliberately separates source-, page- and chunk-level labels.  A
source hit is useful during early corpus development, but it must not be reported
as chunk recall.  The module keeps the legacy ``evaluate_retrieval`` entry point
while returning a richer v2 report.
"""

from __future__ import annotations

import hashlib
import json
import math
import platform
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .service import HealthKnowledgeService


SCHEMA_VERSION = "2.0"
DEFAULT_KS = (1, 3, 5, 10, 20)
RETRIEVAL_ACCEPTANCE_THRESHOLDS = {
    "source_hit_rate": 1.0,
    "source_recall": 1.0,
    "source_mrr": 0.90,
    "chunk_recall": 0.6833,
    "chunk_mrr": 0.6333,
    "duplicate_source_rate_max": 0.40,
    "abstention_f1": 0.80,
}


def check_retrieval_thresholds(
    reports: dict[str, dict[str, Any]],
    *,
    top_k: int = 5,
) -> dict[str, Any]:
    """Check the frozen-test Hybrid acceptance contract used by CI."""

    report = reports.get("hybrid")
    if report is None:
        return {
            "passed": False,
            "failures": ["hybrid_report_required"],
            "thresholds": RETRIEVAL_ACCEPTANCE_THRESHOLDS,
        }
    metrics = report["metrics_by_k"][str(top_k)]
    actual = {
        "source_hit_rate": metrics["source_hit_rate"],
        "source_recall": metrics.get("source_recall", metrics["source_hit_rate"]),
        "source_mrr": metrics["source_mrr"],
        "chunk_recall": metrics["chunk_recall"],
        "chunk_mrr": metrics.get("chunk_mrr", metrics["chunk_recall"]),
        "duplicate_source_rate": metrics["duplicate_source_rate"],
        "abstention_f1": report["answerability"]["abstention"]["f1"],
    }
    failures: list[str] = []
    for key in (
        "source_hit_rate",
        "source_recall",
        "source_mrr",
        "chunk_recall",
        "chunk_mrr",
        "abstention_f1",
    ):
        threshold = RETRIEVAL_ACCEPTANCE_THRESHOLDS[key]
        value = actual[key]
        if value is None or float(value) + 1e-9 < threshold:
            failures.append(f"{key}:{value}<{threshold}")
    maximum = RETRIEVAL_ACCEPTANCE_THRESHOLDS["duplicate_source_rate_max"]
    duplicate = actual["duplicate_source_rate"]
    if duplicate is None or float(duplicate) - 1e-9 > maximum:
        failures.append(f"duplicate_source_rate:{duplicate}>{maximum}")
    return {
        "passed": not failures,
        "failures": failures,
        "actual": actual,
        "thresholds": RETRIEVAL_ACCEPTANCE_THRESHOLDS,
        "required_split": "test",
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_cases(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() == ".jsonl":
        values = []
        for line_number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            try:
                values.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSONL at {path}:{line_number}: {exc}") from exc
        return values
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("cases"), list):
        return payload["cases"]
    raise ValueError(f"Evaluation file must contain a list or a 'cases' list: {path}")


def _normalise_pages(case: dict[str, Any]) -> list[dict[str, Any]]:
    pages = list(case.get("relevant_pages") or [])
    # Compatibility with the first eight checked-in regression queries.
    if not pages and case.get("expected_top_page") is not None:
        source_ids = case.get("expected_source_ids") or case.get("relevant_source_ids") or []
        if source_ids:
            page = int(case["expected_top_page"])
            pages = [
                {"source_id": str(source_ids[0]), "page_start": page, "page_end": page}
            ]
    normalised = []
    for value in pages:
        if isinstance(value, int):
            normalised.append({"source_id": "", "page_start": value, "page_end": value})
            continue
        page_start = value.get("page_start", value.get("page"))
        page_end = value.get("page_end", page_start)
        normalised.append(
            {
                "source_id": str(value.get("source_id") or ""),
                "page_start": int(page_start) if page_start is not None else None,
                "page_end": int(page_end) if page_end is not None else None,
                "relevance": int(value.get("relevance", 1)),
            }
        )
    return normalised


def load_evaluation_cases(
    path: str | Path,
    *,
    include_drafts: bool = False,
    split: str | None = None,
    chunk_label_profile: str = "",
) -> list[dict[str, Any]]:
    """Load and validate v2 JSONL cases, with compatibility for legacy JSON."""

    path = Path(path)
    raw_cases = _read_cases(path)
    cases: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_cases, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"Case {index} in {path} is not an object")
        query = str(raw.get("query") or "").strip()
        if not query:
            raise ValueError(f"Case {index} in {path} has no query")
        case_id = str(raw.get("id") or f"legacy-{index:03d}")
        if case_id in seen_ids:
            raise ValueError(f"Duplicate evaluation id: {case_id}")
        seen_ids.add(case_id)
        annotation_status = str(raw.get("annotation_status") or "verified")
        if annotation_status != "verified" and not include_drafts:
            continue
        case_split = str(raw.get("split") or "unspecified")
        if split and split != "all" and case_split != split:
            continue

        source_relevance = {
            str(key): int(value)
            for key, value in dict(raw.get("source_relevance") or {}).items()
        }
        source_ids = [
            str(value)
            for value in (
                raw.get("relevant_source_ids")
                or raw.get("expected_source_ids")
                or source_relevance.keys()
            )
        ]
        if not source_relevance:
            source_relevance = {source_id: 1 for source_id in source_ids}
        chunk_relevance = {
            str(key): int(value)
            for key, value in dict(raw.get("chunk_relevance") or {}).items()
        }
        profile_labels = dict(raw.get("chunk_relevance_by_profile") or {})
        selected_profile_labels = profile_labels.get(chunk_label_profile)
        if isinstance(selected_profile_labels, dict):
            chunk_relevance = {
                str(key): int(value)
                for key, value in selected_profile_labels.items()
            }
        chunk_ids = [
            str(value)
            for value in (
                chunk_relevance.keys()
                if isinstance(selected_profile_labels, dict)
                else raw.get("relevant_chunk_ids") or chunk_relevance.keys()
            )
        ]
        if not chunk_relevance:
            chunk_relevance = {chunk_id: 1 for chunk_id in chunk_ids}
        answerable = bool(raw.get("answerable", bool(source_ids or chunk_ids)))
        if answerable and not source_ids and not chunk_ids:
            raise ValueError(
                f"Answerable case {case_id} needs relevant_source_ids or relevant_chunk_ids"
            )
        cases.append(
            {
                **raw,
                "id": case_id,
                "query": query,
                "answerable": answerable,
                "annotation_status": annotation_status,
                "split": case_split,
                "language": str(raw.get("language") or "unknown"),
                "domain": str(raw.get("domain") or ((raw.get("domains") or ["all"])[0])),
                "domains": list(raw.get("domains") or []),
                "audience": str(raw.get("audience") or "health"),
                "relevant_source_ids": source_ids,
                "source_relevance": source_relevance,
                "relevant_chunk_ids": chunk_ids,
                "chunk_relevance": chunk_relevance,
                "relevant_pages": _normalise_pages(raw),
                "tags": [str(value) for value in raw.get("tags", [])],
            }
        )
    if not cases:
        raise ValueError(f"No verified evaluation cases found in {path}")
    return cases


def _dcg(grades: Iterable[int]) -> float:
    return sum(
        (2**grade - 1) / math.log2(rank + 1)
        for rank, grade in enumerate(grades, start=1)
    )


def _ndcg(grades: list[int], ideal_grades: list[int]) -> float:
    ideal = _dcg(sorted(ideal_grades, reverse=True)[: len(grades)])
    return _dcg(grades) / ideal if ideal else 0.0


def _mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return sum(values) / len(values) if values else None


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def _page_matches(hit: dict[str, Any], target: dict[str, Any]) -> bool:
    if target["source_id"] and str(hit.get("source_id")) != target["source_id"]:
        return False
    hit_start = hit.get("page_start")
    hit_end = hit.get("page_end", hit_start)
    target_start = target.get("page_start")
    target_end = target.get("page_end", target_start)
    if None in (hit_start, hit_end, target_start, target_end):
        return False
    return int(hit_start) <= int(target_end) and int(target_start) <= int(hit_end)


def _binary_metrics(truth: list[bool], predicted: list[bool]) -> dict[str, float]:
    tp = sum(expected and actual for expected, actual in zip(truth, predicted, strict=True))
    fp = sum((not expected) and actual for expected, actual in zip(truth, predicted, strict=True))
    fn = sum(expected and (not actual) for expected, actual in zip(truth, predicted, strict=True))
    tn = len(truth) - tp - fp - fn
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
    }


def _answerability_threshold_sweep(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Find a development-set score threshold without pretending it is calibrated.

    The retriever score is an RRF/rerank score, not a probability.  This sweep is
    therefore diagnostic only and must be re-fitted on ``dev`` after every index
    or scoring change, then evaluated once on a separate frozen test split.
    """

    scored = [item for item in results if item.get("split") == "dev"]
    observed_scores = [
        float(item["raw_top_score"])
        for item in scored
        if item.get("raw_top_score") is not None
    ]
    if not observed_scores or not any(not item["answerable"] for item in scored):
        return {
            "available": False,
            "reason": "requires answerable and unanswerable dev cases with retrieval scores",
        }
    values = sorted(set(observed_scores))
    candidates = [values[0] - 1e-9, *values, values[-1] + 1e-9]
    rows = []
    for threshold in candidates:
        truth = [bool(item["answerable"]) for item in scored]
        predicted = [
            item.get("raw_top_score") is not None
            and float(item["raw_top_score"]) >= threshold
            for item in scored
        ]
        positive = _binary_metrics(truth, predicted)
        negative = _binary_metrics(
            [not value for value in truth], [not value for value in predicted]
        )
        accuracy = sum(a == b for a, b in zip(truth, predicted, strict=True)) / len(truth)
        balanced_accuracy = (positive["recall"] + negative["recall"]) / 2
        rows.append(
            {
                "threshold": threshold,
                "accuracy": accuracy,
                "balanced_accuracy": balanced_accuracy,
                "answerable_f1": positive["f1"],
                "abstention_f1": negative["f1"],
            }
        )
    best = max(
        rows,
        key=lambda item: (
            item["balanced_accuracy"],
            item["abstention_f1"],
            item["answerable_f1"],
            -item["threshold"],
        ),
    )
    return {
        "available": True,
        "selection_rule": "max balanced_accuracy, then abstention_f1",
        "diagnostic_best": best,
        "curve": rows,
        "warning": "Tune on dev only; never report the same cases as frozen test performance.",
    }


def _score_case(case: dict[str, Any], hits: list[dict[str, Any]], k: int) -> dict[str, Any]:
    selected = hits[:k]
    source_ids = [str(hit.get("source_id") or "") for hit in selected]
    chunk_ids = [str(hit.get("chunk_id") or "") for hit in selected]
    unique_sources = list(dict.fromkeys(source_ids))
    relevant_sources = set(case["relevant_source_ids"])
    relevant_chunks = set(case["relevant_chunk_ids"])

    source_hits = relevant_sources.intersection(unique_sources)
    first_source_rank = next(
        (rank for rank, source_id in enumerate(source_ids, 1) if source_id in relevant_sources),
        None,
    )
    seen_sources: set[str] = set()
    source_grades = []
    for source_id in source_ids:
        if source_id in seen_sources:
            source_grades.append(0)
        else:
            source_grades.append(int(case["source_relevance"].get(source_id, 0)))
            seen_sources.add(source_id)
    ideal_source_grades = list(case["source_relevance"].values())

    result: dict[str, Any] = {
        "source_hit": bool(source_hits),
        "source_recall": len(source_hits) / len(relevant_sources) if relevant_sources else None,
        "source_precision_unique": (
            len(source_hits) / len(unique_sources) if unique_sources else 0.0
        ),
        "source_reciprocal_rank": 1.0 / first_source_rank if first_source_rank else 0.0,
        "source_ndcg": _ndcg(source_grades, ideal_source_grades),
        "duplicate_source_rate": 1.0 - len(unique_sources) / len(source_ids) if source_ids else 0.0,
    }
    if relevant_chunks:
        chunk_hits = relevant_chunks.intersection(chunk_ids)
        first_chunk_rank = next(
            (rank for rank, chunk_id in enumerate(chunk_ids, 1) if chunk_id in relevant_chunks),
            None,
        )
        grades = [int(case["chunk_relevance"].get(chunk_id, 0)) for chunk_id in chunk_ids]
        result.update(
            {
                "chunk_hit": bool(chunk_hits),
                "chunk_recall": len(chunk_hits) / len(relevant_chunks),
                "chunk_precision": len(chunk_hits) / len(chunk_ids) if chunk_ids else 0.0,
                "chunk_reciprocal_rank": 1.0 / first_chunk_rank if first_chunk_rank else 0.0,
                "chunk_ndcg": _ndcg(grades, list(case["chunk_relevance"].values())),
            }
        )
    else:
        result.update(
            {
                "chunk_hit": None,
                "chunk_recall": None,
                "chunk_precision": None,
                "chunk_reciprocal_rank": None,
                "chunk_ndcg": None,
            }
        )
    pages = case["relevant_pages"]
    result["page_hit"] = (
        any(_page_matches(hit, target) for hit in selected for target in pages)
        if pages
        else None
    )
    return result


def _aggregate_at_k(results: list[dict[str, Any]], k: int) -> dict[str, Any]:
    answerable = [item for item in results if item["answerable"]]
    page_labeled = [item for item in answerable if item["scores"][str(k)]["page_hit"] is not None]
    chunk_labeled = [
        item for item in answerable if item["scores"][str(k)]["chunk_recall"] is not None
    ]

    def values(field: str, rows: list[dict[str, Any]] = answerable) -> list[float]:
        return [float(item["scores"][str(k)][field]) for item in rows]

    return {
        "answerable_cases": len(answerable),
        "source_hit_rate": _mean(values("source_hit")),
        "source_recall": _mean(values("source_recall")),
        "source_precision_unique": _mean(values("source_precision_unique")),
        "source_mrr": _mean(values("source_reciprocal_rank")),
        "source_ndcg": _mean(values("source_ndcg")),
        "duplicate_source_rate": _mean(values("duplicate_source_rate")),
        "page_labeled_cases": len(page_labeled),
        "page_hit_rate": _mean(values("page_hit", page_labeled)),
        "chunk_labeled_cases": len(chunk_labeled),
        "chunk_hit_rate": _mean(values("chunk_hit", chunk_labeled)),
        "chunk_recall": _mean(values("chunk_recall", chunk_labeled)),
        "chunk_precision": _mean(values("chunk_precision", chunk_labeled)),
        "chunk_mrr": _mean(values("chunk_reciprocal_rank", chunk_labeled)),
        "chunk_ndcg": _mean(values("chunk_ndcg", chunk_labeled)),
    }


def _group_summary(results: list[dict[str, Any]], k: int, field: str) -> dict[str, Any]:
    grouped: defaultdict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in results:
        grouped[str(item.get(field) or "unknown")].append(item)
    output = {}
    for name, rows in sorted(grouped.items()):
        answerable = [row for row in rows if row["answerable"]]
        output[name] = {
            "cases": len(rows),
            "answerable_cases": len(answerable),
            "source_hit_rate": _mean(
                float(row["scores"][str(k)]["source_hit"]) for row in answerable
            ),
            "source_mrr": _mean(
                float(row["scores"][str(k)]["source_reciprocal_rank"]) for row in answerable
            ),
        }
    return output


def evaluate_retrieval(
    service: HealthKnowledgeService,
    query_file: str | Path,
    *,
    top_k: int = 5,
    ks: Iterable[int] | None = None,
    use_dense: bool = True,
    min_score: float | None = None,
    include_drafts: bool = False,
    split: str | None = None,
    warmup: bool = True,
    lexical_mode: str = "balanced",
    expand_synonyms: bool = True,
) -> dict[str, Any]:
    """Evaluate one retrieval mode against a corpus-specific Gold Set."""

    query_path = Path(query_file).resolve()
    knowledge_status = service.status()
    chunk_label_profile = str(knowledge_status.get("embedding_profile_id") or "")
    if not chunk_label_profile and int(knowledge_status.get("embedding_dimensions") or 0) == 384:
        chunk_label_profile = "legacy-minilm-l12-v1"
    requested_ks = sorted({int(value) for value in (ks or DEFAULT_KS) if int(value) > 0})
    requested_ks = sorted(set([*requested_ks, int(top_k)]))
    max_k = max(requested_ks)
    cases = load_evaluation_cases(
        query_path,
        include_drafts=include_drafts,
        split=split,
        chunk_label_profile=chunk_label_profile,
    )
    results: list[dict[str, Any]] = []
    latencies_ms: list[float] = []
    retrieval_modes: defaultdict[str, int] = defaultdict(int)
    dense_limitations: defaultdict[str, int] = defaultdict(int)
    query_token_counts: list[int] = []
    warmup_latency_ms = None
    if warmup and cases:
        warmup_started = time.perf_counter()
        service.search(
            cases[0]["query"],
            top_k=max_k,
            audience=cases[0]["audience"],
            domains=cases[0]["domains"],
            use_dense=use_dense,
            lexical_mode=lexical_mode,
            expand_synonyms=expand_synonyms,
        )
        warmup_latency_ms = (time.perf_counter() - warmup_started) * 1000

    for case in cases:
        started = time.perf_counter()
        response = service.search(
            case["query"],
            top_k=max_k,
            audience=case["audience"],
            domains=case["domains"],
            use_dense=use_dense,
            lexical_mode=lexical_mode,
            expand_synonyms=expand_synonyms,
        )
        latency_ms = (time.perf_counter() - started) * 1000
        latencies_ms.append(latency_ms)
        retrieval_modes[str(response["retrieval_mode"])] += 1
        embedding_status = response.get("embedding") or {}
        limitation = str(embedding_status.get("dense_limitation") or "")
        if limitation:
            dense_limitations[limitation] += 1
        query_token_counts.append(int(embedding_status.get("query_token_count") or 0))
        raw_hits = list(response["hits"])
        raw_top_score = float(raw_hits[0]["score"]) if raw_hits else None
        hits = raw_hits
        if min_score is not None:
            hits = [hit for hit in hits if float(hit.get("score", 0.0)) >= min_score]
        scores = {str(k): _score_case(case, hits, k) for k in requested_ks}
        predicted_answerable = bool(hits)
        result = {
            "id": case["id"],
            "query": case["query"],
            "language": case["language"],
            "domain": case["domain"],
            "split": str(case.get("split") or "unspecified"),
            "audience": case["audience"],
            "tags": case["tags"],
            "answerable": case["answerable"],
            "predicted_answerable": predicted_answerable,
            "answerability_correct": predicted_answerable == case["answerable"],
            "latency_ms": latency_ms,
            "retrieval_mode": response["retrieval_mode"],
            "top_score": float(hits[0]["score"]) if hits else None,
            "raw_top_score": raw_top_score,
            "relevant_source_ids": case["relevant_source_ids"],
            "relevant_chunk_ids": case["relevant_chunk_ids"],
            "returned_source_ids": [hit.get("source_id") for hit in hits],
            "returned_chunk_ids": [hit.get("chunk_id") for hit in hits],
            "returned_hits": hits,
            "scores": scores,
        }
        # Compatibility fields used by the original eight-query runner.
        result["source_passed"] = bool(scores[str(top_k)]["source_hit"])
        result["page_passed"] = scores[str(top_k)]["page_hit"] in (True, None)
        chunk_passed = scores[str(top_k)]["chunk_hit"] in (True, None)
        result["chunk_passed"] = chunk_passed
        result["passed"] = (
            result["source_passed"] and result["page_passed"] and chunk_passed
            if case["answerable"]
            else not predicted_answerable
        )
        result["returned_top_page"] = hits[0].get("page_start") if hits else None
        results.append(result)

    by_k = {str(k): _aggregate_at_k(results, k) for k in requested_ks}
    abstention_truth = [not item["answerable"] for item in results]
    abstention_predictions = [not item["predicted_answerable"] for item in results]
    passed = sum(bool(item["passed"]) for item in results)
    selected_metrics = by_k[str(top_k)]
    database = Path(service.db_path).resolve()
    return {
        "schema_version": SCHEMA_VERSION,
        "evaluation_type": "local_corpus_retrieval",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dataset": {
            "path": str(query_path),
            "sha256": _sha256(query_path),
            "verified_cases": len(cases),
            "include_drafts": include_drafts,
            "split_filter": split or "all",
            "chunk_label_profile": chunk_label_profile or "default",
        },
        "system": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "database": str(database),
            "database_sha256": _sha256(database) if database.exists() else None,
            "knowledge_status": knowledge_status,
            "requested_use_dense": use_dense,
            "lexical_mode": lexical_mode,
            "expand_synonyms": expand_synonyms,
            "retrieval_modes": dict(retrieval_modes),
            "dense_limitations": dict(dense_limitations),
            "query_token_count": {
                "max": max(query_token_counts) if query_token_counts else 0,
                "over_limit": int(dense_limitations.get("query_token_limit_exceeded", 0)),
            },
            "min_score": min_score,
            "warmup": warmup,
            "warmup_latency_ms": warmup_latency_ms,
        },
        "cases": len(cases),
        "passed": passed,
        "top_k": top_k,
        "recall_at_k": selected_metrics["source_recall"],
        "source_hit_rate_at_k": selected_metrics["source_hit_rate"],
        "metrics_by_k": by_k,
        "answerability": {
            "accuracy": _mean(float(item["answerability_correct"]) for item in results),
            "abstention": _binary_metrics(abstention_truth, abstention_predictions),
            "threshold_sweep": _answerability_threshold_sweep(results),
        },
        "latency_ms": {
            "mean": statistics.fmean(latencies_ms) if latencies_ms else None,
            "p50": _percentile(latencies_ms, 0.50),
            "p95": _percentile(latencies_ms, 0.95),
            "max": max(latencies_ms) if latencies_ms else None,
        },
        "groups": {
            "domain": _group_summary(results, top_k, "domain"),
            "language": _group_summary(results, top_k, "language"),
            "split": _group_summary(results, top_k, "split"),
        },
        "results": results,
    }


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def retrieval_report_markdown(reports: dict[str, dict[str, Any]]) -> str:
    """Render one or more retrieval-mode reports into a reviewable Markdown file."""

    first = next(iter(reports.values()))
    split_summary = ", ".join(
        f"{name}={value['cases']}"
        for name, value in first["groups"]["split"].items()
    )
    lines = [
        "# HealthDesk Agent RAG 检索评测报告",
        "",
        f"生成时间：{first['created_at']}",
        "",
        "> 本报告区分来源级、页码级和切块级指标。缺少 chunk Gold 标注时，"
        "chunk 指标显示为“—”，不得用来源命中率代替。",
        "",
        "## 评测范围",
        "",
        f"- Gold Set：`{first['dataset']['path']}`",
        f"- 已核验样本：{first['cases']}",
        f"- 数据划分：{split_summary}",
        f"- 知识库：`{first['system']['database']}`",
        f"- 知识库 SHA-256：`{first['system']['database_sha256']}`",
        f"- Embedding：`{first['system']['knowledge_status'].get('embedding_model')}`",
        f"- Embedding 维度：`{first['system']['knowledge_status'].get('embedding_dimensions')}`",
        f"- Embedding Profile：`{first['system']['knowledge_status'].get('embedding_profile_id')}`",
        f"- 构建指纹：`{first['system']['knowledge_status'].get('embedding_fingerprint')}`",
        f"- Dense 限制：`{first['system'].get('dense_limitations')}`",
        "",
        "## 总体指标",
        "",
        "| 模式 | K | HitRate | Recall | Precision(unique source) | MRR | nDCG | 页码命中率 | Chunk Recall | 重复来源率 | P95 ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for mode, report in reports.items():
        for k, metrics in report["metrics_by_k"].items():
            lines.append(
                "| "
                + " | ".join(
                    (
                        mode,
                        k,
                        _fmt(metrics["source_hit_rate"]),
                        _fmt(metrics["source_recall"]),
                        _fmt(metrics["source_precision_unique"]),
                        _fmt(metrics["source_mrr"]),
                        _fmt(metrics["source_ndcg"]),
                        _fmt(metrics["page_hit_rate"]),
                        _fmt(metrics["chunk_recall"]),
                        _fmt(metrics["duplicate_source_rate"]),
                        _fmt(report["latency_ms"]["p95"]),
                    )
                )
                + " |"
            )

    lines.extend(["", "## 分领域结果", ""])
    lines.extend(
        [
            "| 模式 | 领域 | 样本数 | HitRate@主K | MRR@主K |",
            "|---|---|---:|---:|---:|",
        ]
    )
    for mode, report in reports.items():
        for domain, values in report["groups"]["domain"].items():
            lines.append(
                f"| {mode} | {domain} | {values['cases']} | "
                f"{_fmt(values['source_hit_rate'])} | {_fmt(values['source_mrr'])} |"
            )

    lines.extend(["", "## 失败样本", ""])
    failures = []
    for mode, report in reports.items():
        for item in report["results"]:
            if not item["passed"]:
                failures.append((mode, item))
    if not failures:
        lines.append("当前样本未出现主 K 失败；仍需扩充难例、负例与 chunk/page Gold 标注。")
    else:
        for mode, item in failures[:30]:
            lines.append(
                f"- `{mode}` / `{item['id']}`：{item['query']}；"
                f"期望来源={item['relevant_source_ids']}；返回={item['returned_source_ids'][:5]}"
            )

    lines.extend(["", "## 不可回答与拒答", ""])
    for mode, report in reports.items():
        abstention = report["answerability"]["abstention"]
        sweep = report["answerability"]["threshold_sweep"]
        lines.append(
            f"- **{mode}**：当前拒答 F1={_fmt(abstention['f1'])}，"
            f"误答不可回答问题={abstention['fn']}。"
        )
        if sweep.get("available"):
            best = sweep["diagnostic_best"]
            lines.append(
                f"  - Dev 诊断阈值 `{best['threshold']:.6f}`，"
                f"balanced accuracy={best['balanced_accuracy']:.4f}；"
                "该阈值尚未经过冻结测试集验证。"
            )

    lines.extend(
        [
            "",
            "## 结论边界与下一步",
            "",
            "- 公开 C-MTEB/BEIR/MIRACL 只用于筛选 Embedding、Reranker 和检索策略；"
            "HealthDesk 的最终验收必须使用本地冻结测试集。",
            "- 当前报告若少于 40 条冻结测试样本，只能称为基线或回归检查，不能作为正式效果结论。",
            "- 必须补齐不可回答问题、口语改写、跨语言、表格数值、近义难负例和医疗越界样本。",
            "- 端到端回答还需单独审查事实支持、引用正确性、拒答、安全边界、桌宠风格、延迟与成本。",
            "",
        ]
    )
    return "\n".join(lines)


def write_retrieval_report(
    reports: dict[str, dict[str, Any]],
    output_dir: str | Path,
) -> dict[str, str]:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / "retrieval_metrics.json"
    markdown_path = output_dir / "retrieval_report.md"
    json_path.write_text(
        json.dumps({"schema_version": SCHEMA_VERSION, "modes": reports}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    markdown_path.write_text(retrieval_report_markdown(reports), encoding="utf-8")
    return {"json": str(json_path.resolve()), "markdown": str(markdown_path.resolve())}
