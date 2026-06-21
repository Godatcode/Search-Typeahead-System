"""
FastAPI application: wires the store, Trie, distributed cache, trending service,
and batch writer together and exposes the HTTP API.

Endpoints
    GET  /suggest?q=<prefix>     up to 10 prefix suggestions, sorted by count
    POST /search                 submit a search; returns {"message":"Searched"}
    GET  /trending?mode=         trending searches (mode=basic|recency)
    GET  /cache/debug?prefix=    which cache node owns a prefix + hit/miss
    GET  /metrics                cache hit rate, db read/write, write-reduction
    GET  /health                 liveness + dataset size

Startup sequence (the data-system design in one place):
    1. open the SQLite primary store (source of truth)
    2. build the in-memory Trie from it (the fast suggestion index)
    3. create the distributed cache (logical nodes + consistent-hashing ring)
    4. start the batch writer and replay any WAL left by a previous crash
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from batch_writer import BatchWriter
from cache import DistributedCache
from config import MAX_SUGGESTIONS
from metrics import metrics
from store import Store
from suggestions import SuggestionService, normalize
from trending import TrendingService
from trie import Trie

# Components are created at startup and shared across requests.
state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    store = Store()
    n_rows = store.count_rows()
    if n_rows == 0:
        print("WARNING: primary store is empty. Run data/load_dataset.py first.")

    trie = Trie(k=MAX_SUGGESTIONS)
    t0 = time.time()
    trie.build(store.load_all())
    print(f"Built Trie with {trie.size:,} queries in {time.time() - t0:.2f}s")

    cache = DistributedCache()
    trending = TrendingService(store)
    batch = BatchWriter(store, trie, cache, trending)
    recovered = batch.recover_from_wal()
    if recovered:
        print(f"Recovered {recovered} search event(s) from WAL")
    batch.start()

    state.update(
        store=store,
        trie=trie,
        cache=cache,
        trending=trending,
        batch=batch,
        suggestions=SuggestionService(trie, cache),
    )
    print(f"Ready. dataset={n_rows:,} cache_nodes={cache.ring.nodes}")
    try:
        yield
    finally:
        batch.stop()
        store.close()


app = FastAPI(title="Search Typeahead System", version="1.0.0", lifespan=lifespan)

# Allow the Vite dev server to call the API directly (it also proxies /api).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class SearchRequest(BaseModel):
    q: str


# ---------------------------------------------------------------------------
# Suggestions
# ---------------------------------------------------------------------------
@app.get("/suggest")
def suggest(q: str = Query(default="", description="prefix to complete")):
    start = time.perf_counter()
    result = state["suggestions"].suggest(q)
    metrics.record_latency_ms((time.perf_counter() - start) * 1000.0)
    return result


# ---------------------------------------------------------------------------
# Search submission (goes through the batch writer, not a synchronous DB write)
# ---------------------------------------------------------------------------
@app.post("/search")
def search(req: SearchRequest):
    query = normalize(req.q)
    if query:
        state["batch"].submit(query)
    # dummy response exactly as the spec requires
    return {"message": "Searched", "query": query}


# ---------------------------------------------------------------------------
# Trending
# ---------------------------------------------------------------------------
@app.get("/trending")
def trending(mode: str = Query(default="recency", pattern="^(basic|recency)$")):
    return state["trending"].trending(mode, time.time())


# ---------------------------------------------------------------------------
# Cache debug + metrics
# ---------------------------------------------------------------------------
@app.get("/cache/debug")
def cache_debug(prefix: str = Query(default="")):
    norm = normalize(prefix)
    info = state["cache"].debug(norm)
    info["normalized_prefix"] = norm
    return info


@app.get("/cache/stats")
def cache_stats():
    return state["cache"].stats()


@app.get("/metrics")
def get_metrics():
    snap = metrics.snapshot()
    snap["dataset_size"] = state["trie"].size
    snap["pending_batch"] = state["batch"].pending()
    snap["active_trending_queries"] = state["trending"].active_query_count()
    snap["cache"].update(state["cache"].stats())
    return snap


@app.get("/health")
def health():
    return {"status": "ok", "dataset_size": state["trie"].size}
