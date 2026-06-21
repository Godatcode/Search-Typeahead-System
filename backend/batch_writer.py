"""
Batch writer for search-count updates.

Problem (spec section 8): writing to the primary store synchronously on every
POST /search creates one DB write per search -- expensive and a bottleneck under
load. Instead we buffer search events, aggregate repeated queries, and flush them
to SQLite in batches.

Pipeline
    POST /search
        -> append (query) to an in-memory buffer  (O(1), returns immediately)
        -> append a line to an append-only WAL file (durability; see below)
    background flusher (a daemon thread)
        -> wakes every FLUSH_INTERVAL_SECONDS, OR is signalled early when the
           buffer reaches BATCH_SIZE
        -> aggregates the buffer into {query: delta}  (repeated queries collapse
           into a single row -- this is where the write reduction comes from)
        -> store.apply_increments(): ONE transaction, one UPSERT per distinct
           query (not per search)
        -> refreshes the Trie for the changed queries and feeds the recent-event
           counts to the TrendingService
        -> invalidates the affected prefix cache entries so stale rankings aren't
           served (spec: cache "support expiry or invalidation")

Write reduction
    metrics tracks raw_search_events vs db_writes. With repeated/aggregated
    queries the ratio is well above 1x; reported via GET /metrics and the perf
    report.

Failure trade-off (spec: "discuss... what happens if the application crashes
before a batch is flushed")
    Anything still in the in-memory buffer at crash time would normally be lost,
    so counts would silently undercount. To make the trade-off explicit and
    recoverable we also append each event to a Write-Ahead Log (WAL) BEFORE
    acking the request. On startup we replay any WAL beyond the last flushed
    point so buffered-but-unflushed events are recovered. The WAL is truncated
    after a successful flush.

    The trade-off is therefore: WAL on  = durable, but one small sequential file
    append per request (still far cheaper than a synchronous indexed DB write);
    WAL off = maximum throughput, but a crash loses the un-flushed buffer. The
    knob is config.WAL_ENABLED. We accept eventual consistency for popularity
    counts either way -- a few lost increments don't corrupt the system, they
    only slightly understate popularity.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from config import (
    BATCH_SIZE,
    FLUSH_INTERVAL_SECONDS,
    WAL_ENABLED,
    WAL_PATH,
)
from metrics import metrics


class BatchWriter:
    def __init__(
        self,
        store,
        trie,
        cache,
        trending,
        batch_size: int = BATCH_SIZE,
        flush_interval: float = FLUSH_INTERVAL_SECONDS,
        wal_path: Path = WAL_PATH,
        wal_enabled: bool = WAL_ENABLED,
    ):
        self.store = store
        self.trie = trie
        self.cache = cache
        self.trending = trending
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self.wal_path = Path(wal_path)
        self.wal_enabled = wal_enabled

        self._buffer: list[str] = []
        self._lock = threading.Lock()
        self._flush_signal = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._wal_file = None
        if self.wal_enabled:
            self.wal_path.parent.mkdir(parents=True, exist_ok=True)
            self._wal_file = open(self.wal_path, "a", encoding="utf-8")

    # -- crash recovery -----------------------------------------------------
    def recover_from_wal(self) -> int:
        """
        Replay any events left in the WAL from a previous run (i.e. buffered but
        not flushed before a crash/stop). Returns the number of events recovered.
        """
        if not self.wal_enabled or not self.wal_path.exists():
            return 0
        with open(self.wal_path, "r", encoding="utf-8") as f:
            lines = [ln.rstrip("\n") for ln in f if ln.strip()]
        if not lines:
            return 0
        for q in lines:
            self._buffer.append(q)
        metrics.record_search_event(len(lines))
        self._flush_locked(reason="wal-recovery")
        return len(lines)

    # -- ingest -------------------------------------------------------------
    def submit(self, query: str) -> None:
        """Record one search. Returns immediately; the DB write happens later."""
        if self.wal_enabled and self._wal_file is not None:
            self._wal_file.write(query + "\n")
            self._wal_file.flush()
            os.fsync(self._wal_file.fileno())   # durable before we ack
        with self._lock:
            self._buffer.append(query)
            metrics.record_search_event()
            if len(self._buffer) >= self.batch_size:
                self._flush_signal.set()        # wake the flusher early

    # -- flushing -----------------------------------------------------------
    def _flush_locked(self, reason: str = "") -> int:
        """Aggregate + write the current buffer. Caller need not hold the lock."""
        with self._lock:
            if not self._buffer:
                return 0
            batch = self._buffer
            self._buffer = []

        # aggregate repeated queries -> this is the write reduction
        deltas: dict[str, int] = {}
        for q in batch:
            deltas[q] = deltas.get(q, 0) + 1

        ts = time.time()
        updated = self.store.apply_increments(deltas, ts)   # one txn

        # refresh derived structures for the changed queries
        for query, new_count in updated:
            self.trie.update(query, new_count)
        self.trending.record_many(deltas, ts)

        # invalidate affected prefix cache entries (all prefixes of changed
        # queries) so suggestions reflect the new counts
        self._invalidate_for(deltas.keys())

        # the buffer is now safely in the DB -> WAL can be truncated
        self._truncate_wal()

        metrics.record_flush()
        return len(batch)

    def _invalidate_for(self, queries) -> None:
        prefixes: set[str] = set()
        for q in queries:
            for i in range(1, len(q) + 1):
                prefixes.add(q[:i])
        if prefixes:
            self.cache.invalidate_prefixes(prefixes)

    def _truncate_wal(self) -> None:
        if not self.wal_enabled or self._wal_file is None:
            return
        self._wal_file.truncate(0)
        self._wal_file.seek(0)
        self._wal_file.flush()
        os.fsync(self._wal_file.fileno())

    def flush_now(self) -> int:
        """Force a synchronous flush (used by tests/benchmarks/shutdown)."""
        return self._flush_locked(reason="manual")

    # -- background loop ----------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            # wake on interval OR early signal (buffer hit batch size)
            self._flush_signal.wait(timeout=self.flush_interval)
            self._flush_signal.clear()
            try:
                self._flush_locked(reason="interval")
            except Exception as exc:  # keep the thread alive on errors
                print(f"[batch_writer] flush error: {exc}")

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._run, name="batch-writer", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._flush_signal.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._flush_locked(reason="shutdown")   # drain remaining buffer
        if self._wal_file is not None:
            self._wal_file.close()

    def pending(self) -> int:
        with self._lock:
            return len(self._buffer)
