"""
Consistent hashing ring (with virtual nodes).

The assignment requires the cache to be "distributed across multiple logical
cache nodes" and that "consistent hashing must be used to decide which cache node
owns a prefix key".

Why consistent hashing (vs. `hash(key) % N`)?
    With modulo hashing, changing the number of nodes from N to N+1 remaps almost
    every key (the modulus changes), so a node added/removed would blow away the
    whole cache. With a hash ring, each node owns an arc of the ring; adding or
    removing a node only re-homes the keys in the affected arc -- on average just
    ~1/N of all keys. We demonstrate this empirically in tests/benchmarks.

Why virtual nodes?
    A handful of physical nodes placed once on the ring spread the keyspace
    unevenly. Placing each physical node at many positions (VNODES_PER_NODE)
    smooths the distribution so every node owns a roughly equal share.

Lookup: hash the key to a point on the ring, then walk clockwise to the first
virtual node; its owning physical node owns the key. Implemented with a sorted
ring + bisect for O(log V) routing.
"""
from __future__ import annotations

import bisect
import hashlib

from config import VNODES_PER_NODE


def _hash(key: str) -> int:
    """Stable 128-bit hash as an int (md5 is fine -- this is not security)."""
    return int(hashlib.md5(key.encode("utf-8")).hexdigest(), 16)


class HashRing:
    def __init__(self, nodes: list[str] | None = None, vnodes: int = VNODES_PER_NODE):
        self.vnodes = vnodes
        self._ring: dict[int, str] = {}      # ring position -> physical node id
        self._sorted_positions: list[int] = []
        self._nodes: set[str] = set()
        for node in nodes or []:
            self.add_node(node)

    def _vnode_key(self, node: str, i: int) -> str:
        return f"{node}#vn{i}"

    def add_node(self, node: str) -> None:
        if node in self._nodes:
            return
        self._nodes.add(node)
        for i in range(self.vnodes):
            pos = _hash(self._vnode_key(node, i))
            self._ring[pos] = node
            bisect.insort(self._sorted_positions, pos)

    def remove_node(self, node: str) -> None:
        if node not in self._nodes:
            return
        self._nodes.discard(node)
        for i in range(self.vnodes):
            pos = _hash(self._vnode_key(node, i))
            if pos in self._ring:
                del self._ring[pos]
                idx = bisect.bisect_left(self._sorted_positions, pos)
                if idx < len(self._sorted_positions) and self._sorted_positions[idx] == pos:
                    self._sorted_positions.pop(idx)

    def get_node(self, key: str) -> str | None:
        """Return the physical node id that owns `key`."""
        if not self._sorted_positions:
            return None
        pos = _hash(key)
        idx = bisect.bisect(self._sorted_positions, pos)
        if idx == len(self._sorted_positions):   # wrap around the ring
            idx = 0
        return self._ring[self._sorted_positions[idx]]

    def ring_position(self, key: str) -> int:
        """Expose the raw ring position of a key (used by /cache/debug)."""
        return _hash(key)

    @property
    def nodes(self) -> list[str]:
        return sorted(self._nodes)

    def distribution(self, keys: list[str]) -> dict[str, int]:
        """How many of `keys` land on each node -- handy for the perf report."""
        dist = {n: 0 for n in self._nodes}
        for k in keys:
            owner = self.get_node(k)
            if owner is not None:
                dist[owner] += 1
        return dist
