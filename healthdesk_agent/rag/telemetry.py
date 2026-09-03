"""Process-level build telemetry without retaining document contents."""

from __future__ import annotations

import statistics
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Iterable


@dataclass(slots=True)
class BuildEmbeddingMetrics:
    original_chunk_count: int = 0
    final_chunk_count: int = 0
    over_limit_input_count: int = 0
    resplit_chunk_count: int = 0
    failed_source_ids: list[str] = field(default_factory=list)
    final_truncation_count: int = 0
    token_min: int = 0
    token_mean: float = 0.0
    token_p50: float = 0.0
    token_p95: float = 0.0
    token_p99: float = 0.0
    token_max: int = 0
    model_load_seconds: float = 0.0
    embedding_seconds: float = 0.0
    total_build_seconds: float = 0.0
    encoded_inputs_per_second: float = 0.0
    vector_bytes: int = 0
    database_bytes: int = 0
    peak_rss_bytes: int = 0
    embedding_batch_size: int = 8

    def set_token_counts(self, values: Iterable[int]) -> None:
        stats = token_statistics(values)
        for key, value in stats.items():
            setattr(self, f"token_{key}", value)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _percentile(values: list[int], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    position = (len(ordered) - 1) * quantile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return float(ordered[lower] + (ordered[upper] - ordered[lower]) * fraction)


def token_statistics(values: Iterable[int]) -> dict[str, float | int]:
    counts = [int(value) for value in values]
    if not counts:
        return {key: 0 for key in ("min", "mean", "p50", "p95", "p99", "max")}
    return {
        "min": min(counts),
        "mean": float(statistics.fmean(counts)),
        "p50": _percentile(counts, 0.50),
        "p95": _percentile(counts, 0.95),
        "p99": _percentile(counts, 0.99),
        "max": max(counts),
    }


class PeakRssSampler:
    def __init__(self, *, interval_seconds: float = 0.05) -> None:
        self.interval_seconds = max(0.01, float(interval_seconds))
        self.peak_rss_bytes = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _run(self) -> None:
        import psutil

        process = psutil.Process()
        while not self._stop.is_set():
            self.peak_rss_bytes = max(
                self.peak_rss_bytes,
                int(process.memory_info().rss),
            )
            self._stop.wait(self.interval_seconds)
        self.peak_rss_bytes = max(
            self.peak_rss_bytes,
            int(process.memory_info().rss),
        )

    def start(self) -> "PeakRssSampler":
        if self._thread is not None:
            return self
        self._thread = threading.Thread(
            target=self._run,
            name="rag-peak-rss-sampler",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> int:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, self.interval_seconds * 4))
            self._thread = None
        return self.peak_rss_bytes

    def __enter__(self) -> "PeakRssSampler":
        return self.start()

    def __exit__(self, *_args: object) -> None:
        self.stop()


class Timer:
    def __init__(self) -> None:
        self.started = time.perf_counter()

    @property
    def elapsed(self) -> float:
        return time.perf_counter() - self.started
