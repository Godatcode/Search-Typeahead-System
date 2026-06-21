"""
Central configuration for the Search Typeahead System.

Every tunable knob the system uses lives here so design choices are easy to find,
explain in the viva, and change without hunting through the code. Each value can
be overridden with an environment variable (useful for benchmarks/demos).
"""
from __future__ import annotations

import os
from pathlib import Path


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent          # repo root
DATA_DIR = BASE_DIR / "data"
DB_PATH = Path(os.environ.get("TYPEAHEAD_DB", DATA_DIR / "typeahead.db"))
WAL_PATH = Path(os.environ.get("TYPEAHEAD_WAL", DATA_DIR / "search_events.wal"))
CSV_PATH = DATA_DIR / "queries.csv"

# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------
MAX_SUGGESTIONS = _int("MAX_SUGGESTIONS", 10)   # spec: return at most 10

# ---------------------------------------------------------------------------
# Distributed cache + consistent hashing
# ---------------------------------------------------------------------------
N_CACHE_NODES = _int("N_CACHE_NODES", 3)        # number of logical cache nodes
VNODES_PER_NODE = _int("VNODES_PER_NODE", 150)  # virtual nodes for even spread
CACHE_TTL_SECONDS = _float("CACHE_TTL_SECONDS", 30.0)  # per-entry expiry

# ---------------------------------------------------------------------------
# Batch writer
# ---------------------------------------------------------------------------
BATCH_SIZE = _int("BATCH_SIZE", 200)            # flush when buffer reaches this
FLUSH_INTERVAL_SECONDS = _float("FLUSH_INTERVAL_SECONDS", 2.0)  # ...or this often
WAL_ENABLED = os.environ.get("WAL_ENABLED", "1") != "0"        # durability toggle

# ---------------------------------------------------------------------------
# Trending (recency-aware scoring)
# ---------------------------------------------------------------------------
TRENDING_LIMIT = _int("TRENDING_LIMIT", 10)
TRENDING_WINDOW_SECONDS = _float("TRENDING_WINDOW_SECONDS", 3600.0)  # 1h window
TRENDING_BUCKET_SECONDS = _float("TRENDING_BUCKET_SECONDS", 60.0)    # 1-min buckets
# score = ALPHA * log1p(all_time_count) + BETA * recency_score
TRENDING_ALPHA = _float("TRENDING_ALPHA", 1.0)   # weight of historical popularity
TRENDING_BETA = _float("TRENDING_BETA", 3.0)     # weight of recent activity
TRENDING_DECAY_LAMBDA = _float("TRENDING_DECAY_LAMBDA", 0.0015)  # per-second decay
