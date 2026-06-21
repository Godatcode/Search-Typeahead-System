# Architecture

## 1. Overview

The system is a backend-focused search typeahead. The design goal is **low-latency
reads** (suggestions on every keystroke) and **reduced write pressure** (popularity
updates on every search), backed by a durable source of truth.

```
                         ┌──────────────────────────────────────────────┐
   Browser (React SPA)   │                 FastAPI backend               │
 ┌───────────────────┐   │                                              │
 │ SearchBox         │   │   GET /suggest?q=<prefix>                    │
 │  (debounce 250ms) ─┼──▶│        │                                     │
 │ Dropdown          │◀──┼── top10 │  SuggestionService                  │
 │ Trending panel    │   │         ▼                                     │
 │ Metrics strip     │   │   1) DistributedCache.get(prefix)            │
 │ Submit / Enter  ──┼──▶│        consistent-hash ring → owner node     │
 └───────────────────┘   │        HIT → return cached list             │
        │  POST /search   │        MISS ▼                                │
        │                 │   2) Trie.top_k(prefix)  (O(len prefix))    │
        │                 │        → cache.set(prefix, list, TTL)       │
        │                 │                                              │
        │                 │   POST /search → BatchWriter.submit()       │
        │                 │        append to in-mem buffer + WAL line   │
        │                 │        return {"message":"Searched"} now    │
        │                 │                                              │
        │                 │   GET /trending?mode=basic|recency          │
        │                 │   GET /cache/debug?prefix=  GET /metrics     │
        │                 └───────────────┬──────────────────────────────┘
        │                                 │
        │            ┌────────────────────┼─────────────────────────────┐
        │            ▼                    ▼                              ▼
        │     ┌────────────┐      ┌───────────────┐            ┌─────────────────┐
        │     │ Trie       │      │ DistributedCache (N logical nodes)         │
        │     │ top-K per  │      │  ring: consistent hashing + virtual nodes  │
        │     │ node       │      │  each node: dict + per-entry TTL           │
        │     └─────┬──────┘      └───────────────┘            
        │           │ rebuilt from / refreshed by
        │           ▼
        │     ┌──────────────────────────────────────────────────────────┐
        └────▶│ BatchWriter  buffer → aggregate → 1 UPSERT/query per flush │
              │  (flush every FLUSH_INTERVAL or at BATCH_SIZE) + WAL replay │
              └─────────────────────────────┬──────────────────────────────┘
                                            ▼
                          ┌────────────────────────────────────┐
                          │ SQLite primary store (source of truth)│
                          │ queries(query PK, count, last_searched)│
                          └────────────────────────────────────┘
```

## 2. Components (files)

| File | Responsibility |
|---|---|
| `backend/store.py` | SQLite primary store — the durable source of truth for query counts. Bulk load, batched UPSERT, top-N / count reads. |
| `backend/trie.py` | Prefix Trie with a **precomputed top-K list at every node** → O(len(prefix)) suggestions. Built from the store; updated incrementally on each flush. |
| `backend/consistent_hash.py` | `HashRing` with **virtual nodes**; maps a prefix key → owning cache node; supports add/remove with minimal remap. |
| `backend/cache.py` | `DistributedCache` = N `CacheNode`s (each a dict + per-entry TTL) routed by the ring. Caches the final suggestion list per prefix. Supports TTL expiry + explicit invalidation. |
| `backend/suggestions.py` | `SuggestionService` — the cache→Trie flow + input normalization + graceful edge cases. |
| `backend/trending.py` | `TrendingService` — basic (count) and recency-aware (time-decay over a sliding window) rankings. |
| `backend/batch_writer.py` | `BatchWriter` — buffer, aggregation, periodic/size-based flush, WAL durability + crash recovery, cache/Trie invalidation. |
| `backend/metrics.py` | Counters for cache hit rate, DB reads/writes, write-reduction ratio, suggest latency (p50/p95/p99). |
| `backend/app.py` | FastAPI wiring + all endpoints + startup/shutdown lifecycle. |
| `frontend/src/*` | React UI: debounced search box, dropdown w/ keyboard nav, trending panel w/ basic↔recency toggle, live metrics strip. |

## 3. Request flows

### GET /suggest (read path — must be fast)
1. Normalize prefix (trim + lowercase).
2. Empty prefix → return `[]` immediately (no work).
3. `DistributedCache.get(prefix)`: the consistent-hashing ring picks the owner
   node; if present & unexpired → **HIT**, return the cached list.
4. **MISS** → `Trie.top_k(prefix)` walks `len(prefix)` nodes and returns that
   node's precomputed top-K. Store the result in the owner cache node with a TTL.

This is the "cache before falling back to the primary data store" flow. The Trie
is itself an in-memory projection of the primary store, so SQLite is never on the
per-keystroke path.

### POST /search (write path — must not stall)
1. Normalize the query.
2. `BatchWriter.submit()`: append to the in-memory buffer **and** append a line to
   the WAL (fsync), then return `{"message":"Searched"}` immediately.
3. Asynchronously, the batch writer flushes (every `FLUSH_INTERVAL` or when the
   buffer hits `BATCH_SIZE`): aggregate repeated queries → one UPSERT per distinct
   query in a single transaction → refresh the Trie for changed queries → feed
   recent counts to trending → invalidate affected prefix cache entries → truncate
   the WAL.

## 4. Data model

`queries(query TEXT PRIMARY KEY, count INTEGER, last_searched REAL)`

- `query` is normalized (lowercased, whitespace-collapsed) so lookups and writes
  agree on casing.
- `count` is all-time popularity (used directly by basic trending and by the Trie
  ordering).
- `last_searched` records recency at the store level; fine-grained recency for
  trending is kept in the in-memory sliding window (see DESIGN_TRADEOFFS).

## 5. Why these choices (summary)

- **Trie with per-node top-K** for O(len(prefix)) suggestions independent of
  dataset size → low, stable p95.
- **Separate cache layer keyed by prefix string**, distributed across logical
  nodes via **consistent hashing** → matches the spec and gives realistic
  distributed-cache behavior (even spread, minimal remap on node change) without
  external infrastructure.
- **Batch writer + WAL** → turns one-DB-write-per-search into one-write-per-
  distinct-query-per-flush, with a documented, recoverable failure mode.
- **Recency-aware trending via time-decay over a sliding window** → fresh activity
  ranks up but briefly-popular bursts decay away (no permanent over-ranking).

Full rationale and alternatives considered: [DESIGN_TRADEOFFS.md](DESIGN_TRADEOFFS.md).
