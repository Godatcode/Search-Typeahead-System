"""
In-memory metrics counters.

Kept deliberately simple (a single process, a few atomic-ish counters) so the
numbers the assignment asks for -- cache hit rate, DB read/write counts, and the
write-reduction ratio from batching -- can be read straight off `GET /metrics`
and dropped into the performance report.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Metrics:
    cache_hits: int = 0
    cache_misses: int = 0
    db_reads: int = 0            # reads from the SQLite primary store
    db_writes: int = 0           # row-level writes (upserts) to the primary store
    raw_search_events: int = 0   # every POST /search before batching
    batch_flushes: int = 0       # number of times the buffer was flushed
    # rolling sample of /suggest latencies (ms) for p50/p95/p99 reporting
    _latencies_ms: deque = field(default_factory=lambda: deque(maxlen=5000))
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # -- cache --------------------------------------------------------------
    def record_cache_hit(self) -> None:
        with self._lock:
            self.cache_hits += 1

    def record_cache_miss(self) -> None:
        with self._lock:
            self.cache_misses += 1

    # -- db -----------------------------------------------------------------
    def record_db_read(self, n: int = 1) -> None:
        with self._lock:
            self.db_reads += n

    def record_db_write(self, n: int = 1) -> None:
        with self._lock:
            self.db_writes += n

    # -- batching -----------------------------------------------------------
    def record_search_event(self, n: int = 1) -> None:
        with self._lock:
            self.raw_search_events += n

    def record_flush(self) -> None:
        with self._lock:
            self.batch_flushes += 1

    # -- latency ------------------------------------------------------------
    def record_latency_ms(self, ms: float) -> None:
        with self._lock:
            self._latencies_ms.append(ms)

    # -- derived ------------------------------------------------------------
    def _percentile(self, samples: list[float], pct: float) -> float:
        if not samples:
            return 0.0
        samples = sorted(samples)
        k = max(0, min(len(samples) - 1, int(round((pct / 100.0) * (len(samples) - 1)))))
        return round(samples[k], 3)

    def snapshot(self) -> dict:
        with self._lock:
            total = self.cache_hits + self.cache_misses
            hit_rate = (self.cache_hits / total) if total else 0.0
            samples = list(self._latencies_ms)
            write_reduction = (
                self.raw_search_events / self.db_writes if self.db_writes else None
            )
            return {
                "cache": {
                    "hits": self.cache_hits,
                    "misses": self.cache_misses,
                    "hit_rate": round(hit_rate, 4),
                },
                "db": {"reads": self.db_reads, "writes": self.db_writes},
                "batching": {
                    "raw_search_events": self.raw_search_events,
                    "db_writes": self.db_writes,
                    "flushes": self.batch_flushes,
                    "write_reduction_ratio": (
                        round(write_reduction, 2) if write_reduction else None
                    ),
                },
                "suggest_latency_ms": {
                    "count": len(samples),
                    "p50": self._percentile(samples, 50),
                    "p95": self._percentile(samples, 95),
                    "p99": self._percentile(samples, 99),
                    "max": round(max(samples), 3) if samples else 0.0,
                },
                "ts": time.time(),
            }

    def reset(self) -> None:
        """Reset counters (used by the benchmark to measure a clean window)."""
        with self._lock:
            self.cache_hits = self.cache_misses = 0
            self.db_reads = self.db_writes = 0
            self.raw_search_events = self.batch_flushes = 0
            self._latencies_ms.clear()


# Single shared instance for the whole app.
metrics = Metrics()
