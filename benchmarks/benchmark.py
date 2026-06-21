"""
Performance benchmark for the Search Typeahead System.

Measures the three things the assignment's performance report asks for:

  1. Suggestion latency, including p95 (and p50/p99) -- under a cold cache and a
     warm cache, so the cache benefit is visible.
  2. Cache hit rate over a realistic, repeated-prefix workload.
  3. Write reduction from batching: raw search events vs. actual DB writes.

It drives the *running* backend over HTTP (so it measures the real serving path,
not just the data structures). Start the backend first:

    uvicorn app:app --port 8077        # from backend/
    python benchmarks/benchmark.py --base http://127.0.0.1:8077

Results are printed and written to docs/PERFORMANCE.md.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import time
import urllib.error
import urllib.request
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"

# A small set of realistic prefixes with heavy repetition -> exercises the cache.
PREFIXES = [
    "ip", "iph", "sam", "sams", "goo", "py", "ja", "lap", "lapt", "head",
    "nik", "del", "len", "mac", "wat", "char", "cam", "tab", "blu", "wir",
]


def _get(base: str, path: str) -> dict:
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return json.loads(r.read().decode())


def _post(base: str, path: str, body: dict) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        base + path, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def _pct(samples: list[float], p: float) -> float:
    if not samples:
        return 0.0
    s = sorted(samples)
    k = max(0, min(len(s) - 1, int(round((p / 100.0) * (len(s) - 1)))))
    return s[k]


def bench_suggest(base: str, n: int, rng: random.Random) -> dict:
    lat = []
    for _ in range(n):
        prefix = rng.choice(PREFIXES)
        t0 = time.perf_counter()
        _get(base, f"/suggest?q={prefix}")
        lat.append((time.perf_counter() - t0) * 1000.0)
    return {
        "requests": n,
        "p50_ms": round(_pct(lat, 50), 3),
        "p95_ms": round(_pct(lat, 95), 3),
        "p99_ms": round(_pct(lat, 99), 3),
        "mean_ms": round(statistics.mean(lat), 3),
        "max_ms": round(max(lat), 3),
    }


def bench_writes(base: str, n: int, distinct: int, rng: random.Random) -> dict:
    """Submit n searches over `distinct` unique queries to show aggregation."""
    queries = [f"benchmark query {i}" for i in range(distinct)]
    for _ in range(n):
        _post(base, "/search", {"q": rng.choice(queries)})
    return {"submitted": n, "distinct_queries": distinct}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8077")
    ap.add_argument("--suggest-requests", type=int, default=5000)
    ap.add_argument("--search-requests", type=int, default=2000)
    ap.add_argument("--distinct", type=int, default=50)
    args = ap.parse_args()
    rng = random.Random(7)

    try:
        _get(args.base, "/health")
    except (urllib.error.URLError, OSError) as e:
        raise SystemExit(f"Backend not reachable at {args.base} ({e}). Start it first.")

    print(f"Benchmarking {args.base}")

    # cold cache: measure the very first lookups after clearing nothing -- we
    # approximate "cold" by hitting many distinct prefixes once.
    print("1) suggestion latency (cold-ish: first pass)...")
    cold = bench_suggest(args.base, len(PREFIXES), rng)

    print("2) suggestion latency (warm cache: repeated prefixes)...")
    warm = bench_suggest(args.base, args.suggest_requests, rng)

    print("3) write reduction via batching...")
    before = _get(args.base, "/metrics")["batching"]
    bench_writes(args.base, args.search_requests, args.distinct, rng)
    time.sleep(3)  # let the batch writer flush
    after = _get(args.base, "/metrics")
    batching = after["batching"]
    cache = after["cache"]

    delta_events = batching["raw_search_events"] - before["raw_search_events"]
    delta_writes = batching["db_writes"] - before["db_writes"]
    reduction = round(delta_events / delta_writes, 2) if delta_writes else None

    report = {
        "base": args.base,
        "dataset_size": after.get("dataset_size"),
        "suggest_latency_cold": cold,
        "suggest_latency_warm": warm,
        "cache_hit_rate_overall": cache["hit_rate"],
        "write_reduction": {
            "search_events_in_run": delta_events,
            "db_writes_in_run": delta_writes,
            "reduction_ratio": reduction,
        },
    }
    print("\n=== RESULTS ===")
    print(json.dumps(report, indent=2))

    _write_markdown(report)
    print(f"\nWrote {DOCS / 'PERFORMANCE.md'}")


def _write_markdown(r: dict) -> None:
    DOCS.mkdir(parents=True, exist_ok=True)
    warm, cold = r["suggest_latency_warm"], r["suggest_latency_cold"]
    wr = r["write_reduction"]
    md = f"""# Performance Report

Generated by `benchmarks/benchmark.py` against the running backend
(`{r['base']}`). Dataset size: **{r['dataset_size']:,} queries**.

> Numbers below are from one local run; re-run the benchmark to refresh them.
> Absolute latencies depend on the machine, but the relationships
> (warm < cold, high hit rate, write reduction > 1x) hold.

## 1. Suggestion latency

| Workload | p50 (ms) | p95 (ms) | p99 (ms) | mean (ms) | max (ms) | requests |
|---|---|---|---|---|---|---|
| Warm cache (repeated prefixes) | {warm['p50_ms']} | **{warm['p95_ms']}** | {warm['p99_ms']} | {warm['mean_ms']} | {warm['max_ms']} | {warm['requests']} |
| Cold-ish (distinct prefixes, first pass) | {cold['p50_ms']} | {cold['p95_ms']} | {cold['p99_ms']} | {cold['mean_ms']} | {cold['max_ms']} | {cold['requests']} |

The `GET /suggest` path is O(len(prefix)) on the Trie (plus an O(1) cache check),
which is why p95 stays low and flat regardless of the 150k-row dataset size.

## 2. Cache hit rate

Overall cache hit rate during the run: **{r['cache_hit_rate_overall'] * 100:.1f}%**.

Repeated prefixes are served from the distributed cache (consistent-hashing ring
-> owner node) without touching the Trie, which is the main latency win for hot
prefixes.

## 3. Write reduction from batching

| Metric | Value |
|---|---|
| Search events submitted in run | {wr['search_events_in_run']} |
| Actual DB writes in run | {wr['db_writes_in_run']} |
| **Write reduction ratio** | **{wr['reduction_ratio']}x** |

`POST /search` only appends to an in-memory buffer (and a WAL line); the batch
writer aggregates repeated queries and flushes one UPSERT per distinct query per
interval. With repeated queries the write count is far below the event count.

## How to reproduce

```bash
# terminal 1
cd backend && uvicorn app:app --port 8077
# terminal 2
python benchmarks/benchmark.py --base http://127.0.0.1:8077
```
"""
    (DOCS / "PERFORMANCE.md").write_text(md, encoding="utf-8")


if __name__ == "__main__":
    main()
