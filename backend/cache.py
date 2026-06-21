"""
Distributed suggestion cache.

This models a distributed cache made of several *logical* cache nodes living in
one process (so the whole system runs with a single `uvicorn` command, no Docker
or Redis required) while still exercising real distributed-cache mechanics:

  * N independent CacheNode objects, each with its own key->value store.
  * A consistent-hashing ring (consistent_hash.HashRing) decides which node owns
    a given prefix key. (spec: "consistent hashing must be used to decide which
    cache node owns a prefix key".)
  * Per-entry TTL gives expiry; explicit invalidate()/invalidate_prefixes()
    gives active invalidation when rankings change. (spec: "support expiry or
    invalidation so stale data does not remain forever".)

Each cached value is the final suggestion list for a prefix string, so the
suggestion flow is: cache -> (miss) -> Trie/primary store. (spec: "the suggestion
flow should use a cache before falling back to the primary data store" and "the
cache should store suggestion results for prefixes".)
"""
from __future__ import annotations

import threading
import time

from config import CACHE_TTL_SECONDS, N_CACHE_NODES
from consistent_hash import HashRing
from metrics import metrics


class CacheNode:
    """One logical cache node: an in-memory dict with per-entry expiry."""

    def __init__(self, node_id: str, ttl: float):
        self.node_id = node_id
        self.ttl = ttl
        self._data: dict[str, tuple[float, object]] = {}   # key -> (expires_at, value)
        self._lock = threading.Lock()

    def get(self, key: str) -> tuple[bool, object]:
        """Return (hit, value). A hit only counts if the entry hasn't expired."""
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return False, None
            expires_at, value = entry
            if time.time() >= expires_at:
                del self._data[key]            # lazy expiry
                return False, None
            return True, value

    def set(self, key: str, value: object) -> None:
        with self._lock:
            self._data[key] = (time.time() + self.ttl, value)

    def delete(self, key: str) -> bool:
        with self._lock:
            return self._data.pop(key, None) is not None

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._data.keys())

    def size(self) -> int:
        with self._lock:
            return len(self._data)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


class DistributedCache:
    def __init__(self, n_nodes: int = N_CACHE_NODES, ttl: float = CACHE_TTL_SECONDS):
        self.ttl = ttl
        self.nodes: dict[str, CacheNode] = {}
        node_ids = [f"cache-node-{i}" for i in range(n_nodes)]
        for nid in node_ids:
            self.nodes[nid] = CacheNode(nid, ttl)
        self.ring = HashRing(node_ids)

    # -- routing ------------------------------------------------------------
    def _owner(self, key: str) -> CacheNode:
        nid = self.ring.get_node(key)
        return self.nodes[nid]

    def owner_id(self, key: str) -> str | None:
        return self.ring.get_node(key)

    # -- core get/set (records cache metrics) -------------------------------
    def get(self, key: str) -> tuple[bool, object]:
        hit, value = self._owner(key).get(key)
        if hit:
            metrics.record_cache_hit()
        else:
            metrics.record_cache_miss()
        return hit, value

    def set(self, key: str, value: object) -> None:
        self._owner(key).set(key, value)

    # -- invalidation -------------------------------------------------------
    def invalidate(self, key: str) -> bool:
        return self._owner(key).delete(key)

    def invalidate_prefixes(self, prefixes: set[str]) -> int:
        """
        Invalidate cache entries for the given prefixes across whichever nodes
        own them. Called after a batch flush changes counts so suggestions never
        serve stale rankings.
        """
        removed = 0
        for p in prefixes:
            if self._owner(p).delete(p):
                removed += 1
        return removed

    def clear(self) -> None:
        for node in self.nodes.values():
            node.clear()

    # -- introspection (for GET /cache/debug & metrics) ---------------------
    def debug(self, key: str) -> dict:
        owner_id = self.owner_id(key)
        node = self.nodes[owner_id] if owner_id else None
        hit = False
        if node is not None:
            present, _ = node.get(key)     # note: counts toward node, not metrics
            hit = present
        return {
            "prefix": key,
            "owner_node": owner_id,
            "ring_position": self.ring.ring_position(key),
            "status": "HIT" if hit else "MISS",
            "all_nodes": self.ring.nodes,
        }

    def stats(self) -> dict:
        return {
            "n_nodes": len(self.nodes),
            "ttl_seconds": self.ttl,
            "vnodes_per_node": self.ring.vnodes,
            "entries_per_node": {nid: n.size() for nid, n in self.nodes.items()},
        }
