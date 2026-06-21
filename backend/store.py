"""
Primary data store (source of truth) backed by SQLite.

Why SQLite: it is the simplest store that is genuinely durable, transactional,
and "easy to run locally" (a single file, no server). It holds the authoritative
query-count data. Everything fast (the Trie, the cache) is derived from it and
can be rebuilt from it.

Schema
------
queries(
    query         TEXT PRIMARY KEY,   -- normalized (lowercased, trimmed) query
    count         INTEGER NOT NULL,   -- all-time popularity
    last_searched REAL                -- unix ts of the most recent search
)

The only "hot path" read is the initial bulk load used to build the Trie; per
keystroke suggestions are served from the Trie/cache, not from SQLite. Writes
arrive in aggregated batches from the BatchWriter, never one-per-search.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from config import DB_PATH
from metrics import metrics


class Store:
    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: FastAPI may touch the store from worker
        # threads; we guard every access with our own lock to stay safe.
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS queries (
                    query         TEXT PRIMARY KEY,
                    count         INTEGER NOT NULL DEFAULT 0,
                    last_searched REAL
                )
                """
            )
            # Index speeds up any ordered/range scans and keeps the option of a
            # SQL-only fallback open; the Trie is the primary read path.
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_queries_count ON queries(count DESC)"
            )
            self._conn.commit()

    # -- bulk load ----------------------------------------------------------
    def bulk_upsert(self, rows: list[tuple[str, int]]) -> int:
        """Insert/replace many (query, count) rows. Used by the dataset loader."""
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO queries(query, count, last_searched)
                VALUES(?, ?, NULL)
                ON CONFLICT(query) DO UPDATE SET count = excluded.count
                """,
                rows,
            )
            self._conn.commit()
        metrics.record_db_write(len(rows))
        return len(rows)

    def load_all(self) -> list[tuple[str, int]]:
        """Return every (query, count) row -- used once at startup to build the Trie."""
        with self._lock:
            cur = self._conn.execute("SELECT query, count FROM queries")
            rows = [(r["query"], r["count"]) for r in cur.fetchall()]
        metrics.record_db_read(len(rows))
        return rows

    def count_rows(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) AS c FROM queries")
            return cur.fetchone()["c"]

    # -- batched increments (called by BatchWriter) -------------------------
    def apply_increments(self, deltas: dict[str, int], ts: float) -> list[tuple[str, int]]:
        """
        Apply aggregated per-query increments in a single transaction.

        Returns the resulting (query, new_count) list so callers can refresh the
        Trie/cache. This is the ONLY write path during normal operation, and it
        writes one row per *distinct* query per flush -- not one per search.
        """
        if not deltas:
            return []
        updated: list[tuple[str, int]] = []
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("BEGIN")
            for query, delta in deltas.items():
                cur.execute(
                    """
                    INSERT INTO queries(query, count, last_searched)
                    VALUES(?, ?, ?)
                    ON CONFLICT(query) DO UPDATE SET
                        count = count + excluded.count,
                        last_searched = excluded.last_searched
                    """,
                    (query, delta, ts),
                )
            self._conn.commit()
            # read back the new counts for the touched queries
            qmarks = ",".join("?" * len(deltas))
            cur.execute(
                f"SELECT query, count FROM queries WHERE query IN ({qmarks})",
                list(deltas.keys()),
            )
            updated = [(r["query"], r["count"]) for r in cur.fetchall()]
        metrics.record_db_write(len(deltas))   # rows written this flush
        metrics.record_db_read(len(updated))
        return updated

    def top_queries(self, n: int) -> list[tuple[str, int]]:
        """Top-N queries by all-time count (used for basic trending)."""
        with self._lock:
            cur = self._conn.execute(
                "SELECT query, count FROM queries ORDER BY count DESC, query ASC LIMIT ?",
                (n,),
            )
            rows = [(r["query"], r["count"]) for r in cur.fetchall()]
        metrics.record_db_read(len(rows))
        return rows

    def get_counts(self, queries: list[str]) -> dict[str, int]:
        """Look up all-time counts for several queries at once."""
        if not queries:
            return {}
        with self._lock:
            qmarks = ",".join("?" * len(queries))
            cur = self._conn.execute(
                f"SELECT query, count FROM queries WHERE query IN ({qmarks})",
                list(queries),
            )
            result = {r["query"]: r["count"] for r in cur.fetchall()}
        metrics.record_db_read(len(result))
        return result

    def get_count(self, query: str) -> int | None:
        with self._lock:
            cur = self._conn.execute(
                "SELECT count FROM queries WHERE query = ?", (query,)
            )
            row = cur.fetchone()
        metrics.record_db_read()
        return row["count"] if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()
