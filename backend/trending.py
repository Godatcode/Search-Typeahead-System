"""
Trending searches: basic (count-only) and recency-aware ranking.

Basic (60% rubric path)
    Sort queries purely by all-time search count. Historically popular queries
    always appear first.

Recency-aware (the +20% enhancement)
    Combine historical popularity with recent activity so a query that is being
    searched a lot *right now* can rise above an all-time favourite:

        score(q) = ALPHA * log1p(all_time_count(q))            # historical
                 + BETA  * sum_over_recent_events(exp(-LAMBDA * age_seconds))

    The recency term is a time-decayed count over a sliding window of recent
    search events. This directly answers the four points the assignment requires
    us to explain:

      1. How recent searches are tracked
         -> every POST /search is recorded into per-minute buckets covering the
            last TRENDING_WINDOW_SECONDS. Buckets older than the window are
            evicted, so memory is bounded.
      2. How recent activity affects ranking
         -> the BETA * decayed-count term lifts queries with fresh activity.
      3. How we avoid permanently over-ranking briefly-popular queries
         -> the window slides and old buckets are evicted, and exp(-LAMBDA*age)
            decays each event's weight to ~0 over time. A short burst therefore
            fades; only sustained activity keeps a query trending. (Contrast with
            pure all-time count, which can never decay.)
      4. How the cache is updated/invalidated when rankings change
         -> handled by the caller: the batch flush invalidates affected prefix
            cache entries and the trending result is recomputed (and itself
            cached with a short TTL).

We use log1p on the historical count so a query with a million all-time searches
doesn't drown out everything; both terms then live on comparable scales.
"""
from __future__ import annotations

import math
import threading

from config import (
    TRENDING_ALPHA,
    TRENDING_BETA,
    TRENDING_BUCKET_SECONDS,
    TRENDING_DECAY_LAMBDA,
    TRENDING_LIMIT,
    TRENDING_WINDOW_SECONDS,
)


class TrendingService:
    def __init__(
        self,
        store,
        bucket_seconds: float = TRENDING_BUCKET_SECONDS,
        window_seconds: float = TRENDING_WINDOW_SECONDS,
    ):
        self.store = store
        self.bucket_seconds = bucket_seconds
        self.window_seconds = window_seconds
        self.n_buckets = max(1, int(window_seconds // bucket_seconds))
        # bucket_index -> {query: count_in_that_bucket}
        self._buckets: dict[int, dict[str, int]] = {}
        self._lock = threading.Lock()

    # -- event recording ----------------------------------------------------
    def record(self, query: str, ts: float, weight: int = 1) -> None:
        """Record `weight` recent searches of `query` at time `ts`."""
        idx = int(ts // self.bucket_seconds)
        with self._lock:
            bucket = self._buckets.get(idx)
            if bucket is None:
                bucket = {}
                self._buckets[idx] = bucket
            bucket[query] = bucket.get(query, 0) + weight
            self._evict(ts)

    def record_many(self, deltas: dict[str, int], ts: float) -> None:
        """Record a whole batch of aggregated recent searches at once."""
        idx = int(ts // self.bucket_seconds)
        with self._lock:
            bucket = self._buckets.setdefault(idx, {})
            for q, w in deltas.items():
                bucket[q] = bucket.get(q, 0) + w
            self._evict(ts)

    def _evict(self, now: float) -> None:
        """Drop buckets that have slid out of the window."""
        cutoff = int(now // self.bucket_seconds) - self.n_buckets
        stale = [i for i in self._buckets if i <= cutoff]
        for i in stale:
            del self._buckets[i]

    # -- recency scoring ----------------------------------------------------
    def _recency_scores(self, now: float) -> dict[str, float]:
        scores: dict[str, float] = {}
        with self._lock:
            for idx, bucket in self._buckets.items():
                bucket_time = idx * self.bucket_seconds
                age = max(0.0, now - bucket_time)
                decay = math.exp(-TRENDING_DECAY_LAMBDA * age)
                for q, c in bucket.items():
                    scores[q] = scores.get(q, 0.0) + c * decay
        return scores

    # -- public API ---------------------------------------------------------
    def trending(self, mode: str, now: float, limit: int = TRENDING_LIMIT) -> dict:
        if mode == "basic":
            rows = self.store.top_queries(limit)
            items = [
                {"query": q, "count": c, "score": float(c)} for q, c in rows
            ]
            return {"mode": "basic", "items": items}

        # recency-aware
        recency = self._recency_scores(now)
        # candidate set = queries with recent activity + global top-by-count
        global_top = self.store.top_queries(max(limit * 5, 50))
        candidates = set(recency.keys()) | {q for q, _ in global_top}
        counts = self.store.get_counts(list(candidates))
        # fill in counts for global_top (already known) to save a few reads
        for q, c in global_top:
            counts.setdefault(q, c)

        scored = []
        for q in candidates:
            all_time = counts.get(q, 0)
            rec = recency.get(q, 0.0)
            score = TRENDING_ALPHA * math.log1p(all_time) + TRENDING_BETA * rec
            scored.append(
                {
                    "query": q,
                    "count": all_time,
                    "recency_score": round(rec, 3),
                    "score": round(score, 4),
                }
            )
        scored.sort(key=lambda x: (-x["score"], x["query"]))
        return {"mode": "recency", "items": scored[:limit]}

    def active_query_count(self) -> int:
        with self._lock:
            return len({q for b in self._buckets.values() for q in b})
