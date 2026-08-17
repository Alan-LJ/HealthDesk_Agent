"""Safe facade consumed by Agent tools and FastAPI endpoints."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .retriever import DEFAULT_LEXICAL_QUERY_MODE, HybridRetriever


class HealthKnowledgeService:
    def __init__(self, db_path: str | Path = "data/rag/healthdesk_knowledge.db") -> None:
        self.db_path = Path(db_path)
        self._retriever: HybridRetriever | None = None
        self._lock = threading.RLock()

    @property
    def ready(self) -> bool:
        return self.db_path.exists() and self.db_path.stat().st_size > 0

    def _get(self) -> HybridRetriever:
        if not self.ready:
            raise FileNotFoundError(f"Knowledge database not built: {self.db_path}")
        with self._lock:
            if self._retriever is None:
                self._retriever = HybridRetriever(self.db_path)
            return self._retriever

    def status(self) -> dict[str, Any]:
        if not self.ready:
            return {"ready": False, "database": str(self.db_path), "reason": "not_built"}
        return self._get().status()

    def search(
        self,
        query: str,
        *,
        top_k: int = 5,
        domains: list[str] | None = None,
        audience: str = "health",
        use_dense: bool = True,
        lexical_mode: str = DEFAULT_LEXICAL_QUERY_MODE,
        expand_synonyms: bool = True,
    ) -> dict[str, Any]:
        hits, mode = self._get().search(
            query,
            top_k=top_k,
            domains=domains,
            audience=audience,
            use_dense=use_dense,
            lexical_mode=lexical_mode,
            expand_synonyms=expand_synonyms,
        )
        return {
            "query": query,
            "retrieval_mode": mode,
            "lexical_mode": lexical_mode,
            "synonym_expansion": expand_synonyms,
            # Child chunks are capped during ingestion; 4096 chars preserves the
            # complete searchable unit for raw-mode inspection in normal builds.
            "hits": [hit.to_dict(max_chars=4096) for hit in hits],
            "safety_notice": "资料用于健康教育和办公健康趋势解释，不用于医疗诊断。",
        }

    def close(self) -> None:
        with self._lock:
            if self._retriever is not None:
                self._retriever.close()
                self._retriever = None
