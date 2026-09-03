"""Reproduce the frozen pre-E5 MiniLM Hybrid retrieval baseline."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from healthdesk_agent.rag.embeddings import (  # noqa: E402
    MEMORY_DEFAULT_EMBEDDING_MODEL,
    MEMORY_MINILM_PROFILE,
    EmbeddingInputTooLong,
    FastEmbedder,
)
from healthdesk_agent.rag.evaluation import (  # noqa: E402
    evaluate_retrieval,
    write_retrieval_report,
)
from healthdesk_agent.rag.service import HealthKnowledgeService  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db",
        default="data/rag/baselines/healthdesk_knowledge_minilm_20260828.db",
    )
    parser.add_argument("--gold", default="rag_evaluation/gold/local_gold_v1.jsonl")
    parser.add_argument(
        "--output",
        default="rag_evaluation/runs/e5-migration-minilm-baseline-profile-labels",
    )
    parser.add_argument("--split", choices=("dev", "test", "all"), default="test")
    args = parser.parse_args()

    service = HealthKnowledgeService(args.db)
    retriever = service._get()
    embedder = FastEmbedder(
        MEMORY_MINILM_PROFILE,
        Path(args.db).resolve().parent.parent / "models",
        local_files_only=True,
    )

    def legacy_dense(
        query: str,
        limit: int,
        domains: list[str],
        audience: str,
        source_ids: list[str] | None = None,
    ) -> tuple[list[str], str, int]:
        try:
            prepared = embedder.prepare_query(query)
        except EmbeddingInputTooLong as exc:
            return [], "query_token_limit_exceeded", exc.token_count
        query_vector = embedder.embed_query(prepared)
        filters, parameters = retriever._filter_sql(
            domains,
            audience,
            source_ids=source_ids,
        )
        rows = retriever.connection.execute(
            f"""SELECT e.chunk_id, e.vector, e.dimensions
                FROM embeddings e
                JOIN chunks c ON c.chunk_id=e.chunk_id
                JOIN sources s ON s.source_id=c.source_id
                WHERE e.model=? AND e.dimensions=? AND {filters}""",
            [MEMORY_DEFAULT_EMBEDDING_MODEL, 384, *parameters],
        ).fetchall()
        query_norm = float(np.linalg.norm(query_vector)) or 1.0
        scored: list[tuple[float, str]] = []
        for row in rows:
            vector = np.frombuffer(row["vector"], dtype=np.float32)
            if vector.size != query_vector.size or not np.all(np.isfinite(vector)):
                continue
            denominator = query_norm * (float(np.linalg.norm(vector)) or 1.0)
            scored.append(
                (
                    float(np.dot(query_vector, vector) / denominator),
                    str(row["chunk_id"]),
                )
            )
        scored.sort(reverse=True)
        return [chunk_id for _score, chunk_id in scored[:limit]], "", prepared.token_count

    retriever._dense = legacy_dense
    try:
        reports = {
            "lexical": evaluate_retrieval(
                service,
                args.gold,
                top_k=5,
                use_dense=False,
                split=args.split,
            ),
            "hybrid": evaluate_retrieval(
                service,
                args.gold,
                top_k=5,
                use_dense=True,
                split=args.split,
            ),
        }
        files = write_retrieval_report(reports, args.output)
        print(
            json.dumps(
                {
                    "files": files,
                    "gold_sha256": reports["hybrid"]["dataset"]["sha256"],
                    "database_sha256": reports["hybrid"]["system"]["database_sha256"],
                    "embedding_model": MEMORY_DEFAULT_EMBEDDING_MODEL,
                    "metrics_at_5": reports["hybrid"]["metrics_by_k"]["5"],
                    "latency_ms": reports["hybrid"]["latency_ms"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        service.close()


if __name__ == "__main__":
    main()
