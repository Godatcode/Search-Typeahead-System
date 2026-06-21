# Viva / Mock-Interview Guide

The assignment (section 11) says you must be able to explain **every** major
design choice and the core implementation. This guide gives you, per component:
what it does, where it lives, the one-line "why", and the likely questions with
crisp answers. Read it top to bottom once, then you can defend any part.

> Golden thread to memorize: **"Reads are served from an in-memory Trie fronted
> by a consistent-hashing distributed cache; writes are buffered and batched into
> SQLite with a WAL for durability; trending blends all-time count with a
> time-decayed recency score."**

---

## 0. 30-second system summary

A user types → the React box debounces and calls `GET /suggest` → the backend
checks the distributed cache (consistent hashing picks the node); on a miss it
asks the Trie (which has a precomputed top-10 at every node) and caches the
result. Submitting a search calls `POST /search`, which just buffers the event
(plus a WAL line) and returns "Searched"; a background batch writer aggregates
and writes counts to SQLite periodically, then refreshes the Trie/cache. Trending
has a basic (count) and a recency-aware mode.

---

## 1. Data modeling  ·  `backend/store.py`

**What:** SQLite table `queries(query PRIMARY KEY, count, last_searched)` — the
durable source of truth.

**Why:** durable + transactional + zero-setup. The fast structures (Trie, cache)
are *derived* from it and can be rebuilt at any time.

**Q&A**
- *Why SQLite and not Redis/Postgres?* Easiest to run/explain; durable; enough for
  100k+ rows. Hot reads don't hit it, writes are batched, so its single-writer
  limit doesn't bite. The `Store` class is the swap point for a bigger DB.
- *How is a query stored uniquely?* Normalized (lowercased, whitespace-collapsed)
  and used as the primary key, so increments and lookups agree on casing.
- *What's `ON CONFLICT ... DO UPDATE`?* SQLite UPSERT — insert if new, else add to
  the existing count. Used in `apply_increments()`.

---

## 2. Suggestions data structure  ·  `backend/trie.py`

**What:** a prefix Trie; each node caches the **top-K (10) completions** of its
prefix, sorted by count.

**Why:** lookup is `O(len(prefix))` and independent of dataset size → low, stable
p95.

**Q&A**
- *How does a lookup work?* Walk one node per character of the prefix; return that
  node's precomputed `top` list. No scanning, no sorting at query time.
- *How is the top-K built?* `build()` does one bottom-up (post-order) pass: each
  node's top-K = merge of its children's top-K lists + its own terminal entry,
  truncated to K. Each node therefore holds ≤ K entries (bounded memory).
- *How do updates work without rebuilding?* `update(query, new_count)` walks just
  that one root→leaf path and recomputes top-K for nodes on it, bottom-up.
  Siblings are untouched → cheap per flush.
- *Complexity?* Lookup O(P) where P=prefix length. Update O(P · K · avg_children).
  Build O(total_chars).
- *Why not SQL `LIKE 'pre%'`?* It must sort all matches every keystroke and grows
  with the dataset; the Trie doesn't. (Good thing to say: "I considered it; it's
  simpler but worse on the hot path, so I used it only as a mental fallback.")

---

## 3. Caching + consistent hashing  ·  `backend/cache.py`, `backend/consistent_hash.py`

**What:** `DistributedCache` = N logical `CacheNode`s (dict + per-entry TTL). A
`HashRing` (consistent hashing with virtual nodes) decides which node owns a
prefix key. The cached value is the final suggestion list for that prefix.

**Why:** matches the spec ("distributed across multiple logical cache nodes",
"consistent hashing must decide which node owns a prefix key"), serves hot
prefixes without touching the Trie, and demonstrates real distributed-cache
behavior with no external infra.

**Q&A**
- *Walk me through consistent hashing.* Each node is placed at many positions
  ("virtual nodes") on a hash ring (`md5(node#vn_i)`). To find a key's owner, hash
  the key to a ring position and walk clockwise to the first virtual node; its
  physical node owns the key. Implemented with a sorted position list + `bisect`
  (O(log V) routing).
- *Why consistent hashing vs `hash % N`?* With `% N`, changing N remaps almost all
  keys (cache wipe). The ring only re-homes ~1/N keys. **Proof:** run
  `benchmarks/consistent_hash_demo.py` → 22% remap on the ring vs 75% for `% N`.
- *Why virtual nodes?* A few physical points spread the keyspace unevenly; many
  virtual points smooth it. Measured spread across 3 nodes: ~32/33/35%.
- *Expiry vs invalidation?* TTL (default 30s) = passive expiry so nothing is stale
  forever. On a batch flush we also actively `invalidate_prefixes()` for changed
  queries so new rankings appear immediately.
- *Show me which node owns "ip".* `GET /cache/debug?prefix=ip` → owner node, ring
  position, HIT/MISS.
- *Single process — is it really distributed?* It's logically distributed: the
  topology and algorithm are real; only the physical placement is in-process. The
  `CacheNode`/ring boundary is exactly where real Redis nodes would plug in.

---

## 4. The suggestion flow  ·  `backend/suggestions.py`

**What:** cache → (miss) → Trie, plus normalization and edge cases.

**Q&A**
- *What happens on empty/missing input?* Return `[]` immediately, no cache/Trie
  work. Mixed case? Normalized to lowercase so `IP`==`ip`. No matches? The Trie
  returns `[]` gracefully.
- *Order of operations?* Normalize → cache.get → on hit return → on miss
  trie.top_k → cache.set(TTL) → return. `source` in the response tells you which.

---

## 5. Search submission + batch writes  ·  `backend/batch_writer.py`, `app.py`

**What:** `POST /search` buffers the event (+ WAL) and returns `{"message":
"Searched"}`; a background thread flushes aggregated counts to SQLite.

**Why:** avoid one synchronous DB write per search; collapse repeats into one
write per distinct query per flush.

**Q&A**
- *Walk the write path.* `submit()` → append to buffer + append/fsync a WAL line →
  return now. Flusher wakes on interval **or** when buffer ≥ BATCH_SIZE →
  aggregate `{query: delta}` → one transaction of UPSERTs → refresh Trie for
  changed queries → feed trending → invalidate affected cache prefixes → truncate
  WAL.
- *Where's the write reduction?* Aggregation: 200 searches of "iphone" = 1 row
  written. `GET /metrics` reports `raw_search_events / db_writes` (measured ~4–5×).
- *What if it crashes before flush? (the key question)* In-memory buffer would be
  lost → counts undercount. We prevent the loss with a **WAL**: every event is
  fsync'd to `search_events.wal` *before* we ack; on startup `recover_from_wal()`
  replays it, then we truncate after a clean flush. **Verified:** 7 buffered events
  survived a simulated crash.
- *Trade-off?* WAL on = durable but one sequential append+fsync per request (still
  cheaper than a synchronous indexed DB write). WAL off (`WAL_ENABLED=0`) = faster
  but a crash loses the buffer. Either way popularity counts are eventually
  consistent — losing a few never corrupts the system.
- *Thread safety?* Buffer guarded by a lock; the flusher swaps the buffer out under
  the lock then works on the copy. SQLite access is serialized by the store's lock.

---

## 6. Trending  ·  `backend/trending.py`

**What:** `mode=basic` (all-time count) and `mode=recency` (time-decayed blend).

Formula: `score = ALPHA·log1p(count) + BETA·Σ exp(-LAMBDA·age)` over recent events.

**Q&A** (these are literally the 4 points the spec demands)
1. *How are recent searches tracked?* Per-minute buckets over a 1h sliding window;
   old buckets evicted (bounded memory).
2. *How does recent activity affect ranking?* The BETA term adds decayed recent
   counts, lifting fresh queries.
3. *How do you avoid permanently over-ranking a brief spike?* The window slides
   and `exp(-LAMBDA·age)` decays old events to ~0 — a burst fades; only sustained
   activity stays. (All-time count alone could never decay.)
4. *How is the cache kept consistent when rankings change?* Flush invalidates
   affected prefixes; trending recomputed on read (cacheable with short TTL).
- *Why `log1p` on count?* So a 1M-count query doesn't drown recency; puts both
  terms on comparable scales.
- *Demo the difference:* submit "iphone 15" a few times → in `recency` it jumps to
  #1 (count 5) above million-count queries; in `basic` it's nowhere. (Seen live:
  recency score 16.1 vs 13.6 for the all-time leader.)

---

## 7. Frontend  ·  `frontend/src/*`

**Q&A**
- *Why debounce?* Avoid a backend call per keystroke (spec 4.1); 250ms after the
  user pauses. Also aborts the previous in-flight request.
- *Keyboard support?* ↑/↓ move the highlight, Enter submits the highlighted (or
  typed) query, Esc closes — in `SearchBox.jsx onKeyDown`.
- *Loading/error states?* `loading` shows "Loading…", failures show an error line.
- *How does it reach the backend?* `/api/*` calls proxied by Vite to port 8077
  (`vite.config.js`) — no hardcoded host, no CORS.

---

## 8. Metrics & performance  ·  `backend/metrics.py`, `benchmarks/`

**Q&A**
- *What do you measure?* Cache hit rate, DB reads/writes, write-reduction ratio,
  and suggest latency p50/p95/p99 (`GET /metrics`).
- *Headline numbers?* p95 suggest ≈ 0.29 ms warm, cache hit rate ≈ 99.5%, write
  reduction ≈ 4–5× (see `docs/PERFORMANCE.md`, regenerate with the benchmark).
- *How is p95 computed?* Sort the latency samples, take the 95th-percentile index.

---

## 9. Likely "gotcha" questions

- *Is the cache write-through or cache-aside?* Cache-aside (lazy): the app reads
  the cache, on miss computes and populates it. Invalidation on writes keeps it
  fresh.
- *What if two requests miss the same prefix at once?* Both compute from the Trie
  and set the cache — idempotent (same value), so it's safe; worst case a tiny
  duplicate computation (a "cache stampede" you could fix with a per-key lock).
- *Why is the Trie thread-safe?* An `RLock` guards build/update/lookup; lookups
  return copies of small lists.
- *Where would this break at real scale?* Single SQLite writer and in-process
  cache/Trie. Fixes: shard the Trie/cache across machines (the ring already gives
  you the sharding key), move to a real distributed cache + DB. The code's class
  boundaries are the seams for that.
- *What's eventual consistency here and is it OK?* Counts lag by up to one flush
  interval; suggestions/trending lag by TTL/invalidation. Fine for popularity —
  it's not money.
