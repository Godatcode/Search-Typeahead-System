# Design Choices & Trade-offs

This document explains *why* each major decision was made and what the
alternatives were — the questions most likely to come up in the viva.

---

## 1. Primary store: SQLite

**Choice:** a single SQLite file as the durable source of truth for query counts.

**Why:** it is genuinely durable and transactional, needs no server, and is
trivial to run locally (a grading requirement). It comfortably holds the ≥100k
rows and gives us ACID batch UPSERTs.

**Trade-off:** SQLite is single-writer and not horizontally scalable. For this
assignment that's fine because (a) all writes go through one batched writer
(no write contention) and (b) the hot read path never touches SQLite — it's
served by the Trie/cache. In a production system you'd swap SQLite for
Postgres/Cassandra/DynamoDB; the `Store` class is the seam where that happens.

---

## 2. Suggestions: Trie with precomputed top-K per node

**Choice:** an in-memory prefix Trie where every node stores the top-K (=10)
completions of its prefix, ordered by count.

**Why:** typeahead must answer on every keystroke. A lookup is `O(len(prefix))`
— walk to the node, return its precomputed list — and is **independent of dataset
size**, which keeps p95 low and flat (measured ~0.29 ms warm on 150k rows).

**Alternatives considered:**
- *SQL `WHERE query LIKE 'prefix%' ORDER BY count DESC LIMIT 10`*: simplest, but
  every keystroke is a DB query that must sort matches; latency grows with the
  number of matches and the dataset, and it hammers the DB. Rejected for the hot
  path (kept as a conceptual fallback).
- *Trie that collects the subtree and sorts on each query*: O(matches·log) per
  request — too slow for short, popular prefixes (which have huge subtrees).

**Trade-off:** the per-node top-K costs extra memory and a build step at startup
(~2 s for 150k rows), and updates must refresh the top-K along a path. We accept
this because reads vastly outnumber writes and writes are batched, so the refresh
cost is amortized. Memory is bounded (each node holds ≤ K entries).

---

## 3. Cache: in-process logical nodes + consistent hashing

**Choice:** the cache is several `CacheNode` objects (each a dict + per-entry TTL)
inside one process, with a real consistent-hashing ring (virtual nodes) deciding
which node owns each prefix key. It caches the **final suggestion list per prefix
string**.

**Why this models "distributed":** the assignment requires the cache to be
"distributed across multiple logical cache nodes" and that "consistent hashing
must be used to decide which cache node owns a prefix key." Logical in-process
nodes satisfy this while keeping the whole system to a single `uvicorn` command —
no Docker/Redis to install or explain. The ring is the real algorithm, so the
behavior (even key spread, minimal remap on node add/remove) is genuine and
demonstrable (`benchmarks/consistent_hash_demo.py`: 22% remap vs 75% for naive
`hash % N`).

**Why consistent hashing over `hash % N`:** with modulo hashing, changing the
node count remaps ~all keys (cache wipe). The ring localizes churn to ~1/N keys.
Virtual nodes (150/node) smooth the distribution so each node owns a roughly equal
share (measured 32/33/35%).

**Expiry & invalidation:** each entry has a TTL (default 30 s) so stale data can't
live forever (passive). On a batch flush we **actively invalidate** the cache
entries for all prefixes of changed queries, so ranking changes show up promptly.

**Trade-off:** in-process logical nodes don't survive a process restart and don't
add real network capacity — they demonstrate the *algorithm and topology*, not
physical scale-out. The seam to real Redis nodes is the `CacheNode`/ring boundary.

---

## 4. Trending: basic vs recency-aware

**Basic (60% path):** sort by all-time `count`. Historically popular queries
always lead.

**Recency-aware (the +20%):**
```
score(q) = ALPHA · log1p(all_time_count(q)) + BETA · Σ exp(-LAMBDA · age_seconds)
```
the sum running over recent search events of `q` in a sliding window.

The four required explanation points:
1. **How recent searches are tracked** — every `POST /search` is recorded into
   per-minute buckets covering the last `WINDOW` (1 h default). Buckets older than
   the window are evicted → bounded memory. (Durable across restart via the WAL
   feeding the same path on recovery.)
2. **How recent activity affects ranking** — the `BETA·decayed-count` term lifts
   queries with fresh activity above equally-or-more popular but stale ones.
3. **How we avoid permanently over-ranking a short burst** — two mechanisms: the
   window *slides* (old buckets are dropped) and `exp(-LAMBDA·age)` *decays* each
   event's weight toward zero. A one-off spike fades within the window; only
   sustained activity keeps a query trending. Contrast: pure all-time count can
   never decay, so it would over-rank forever.
4. **How the cache is kept consistent** — on flush we invalidate affected prefix
   cache entries; trending is recomputed on read and can itself be cached with a
   short TTL.

**Why `log1p` on the historical term:** without it, a query with 1,000,000
all-time searches would dwarf every recency signal. `log1p` compresses the
historical scale so the two terms are comparable and `BETA` actually matters.

**Trade-off (freshness vs stability vs complexity):** larger `BETA`/`LAMBDA` →
fresher but noisier (jumpy) rankings; smaller → more stable but slower to react.
The sliding window adds memory and bookkeeping vs. a single global counter, but a
single counter can't express recency at all. The constants live in `config.py`.

---

## 5. Batch writes

**Choice:** `POST /search` appends to an in-memory buffer (and a WAL line), then
returns immediately. A background thread flushes every `FLUSH_INTERVAL` (2 s) or
when the buffer reaches `BATCH_SIZE` (200), aggregating repeated queries into one
UPSERT per distinct query per flush.

**Why:** a synchronous DB write per search is the obvious bottleneck. Buffering +
aggregation collapses N searches of the same query into 1 write. Measured
reduction: **~4–5× fewer DB writes** than search events (higher with more
repetition). Counts are eventually consistent, which is perfectly acceptable for
*popularity* data.

**Failure trade-off (the key viva point):** if the process crashes with events
still in the buffer, those increments would normally be lost (counts undercount).
We make this **explicit and recoverable** with a Write-Ahead Log: each event is
appended (and fsync'd) to `data/search_events.wal` *before* the request is acked;
on startup we replay any WAL left from a previous run, then truncate it after a
successful flush. Verified: 7 buffered events survived a simulated crash and were
restored on restart.

The remaining trade-off:
- **WAL on (default):** durable, at the cost of one small sequential append +
  fsync per request — still far cheaper than a synchronous *indexed* DB write.
- **WAL off (`WAL_ENABLED=0`):** maximum throughput, but a crash loses the
  un-flushed buffer.

Either way we accept eventual consistency: a few lost increments slightly
understate popularity but never corrupt the system. Shorter `FLUSH_INTERVAL`
narrows the loss window at the cost of more frequent (smaller) batches.

---

## 6. Frontend

**Choice:** React + Vite, with a `/api` proxy to the backend. The search box is
**debounced (250 ms)** so it doesn't fire a backend call on every keystroke
(spec 4.1), supports full keyboard navigation, and shows loading/error states.

**Trade-off:** debouncing adds up to 250 ms perceived latency on the *first*
character after a pause, in exchange for far fewer backend calls. A trending
panel polls every few seconds to reflect new activity — simple and good enough
for a demo vs. the complexity of websockets/SSE.
