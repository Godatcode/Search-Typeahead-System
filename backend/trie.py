"""
Prefix Trie with a precomputed top-K list at every node.

This is the data structure that makes typeahead fast. The naive approach -- scan
all queries that start with the prefix and sort by count on every keystroke -- is
O(N log N) per request. Instead we store, at each trie node, the top-K
completions of the prefix represented by that node. A lookup is then just:

    walk down `len(prefix)` nodes  ->  return that node's precomputed top-K

i.e. O(len(prefix)) and independent of dataset size. That is what keeps p95
latency low and stable as the dataset grows.

Top-K maintenance
-----------------
* build():  one bottom-up pass (post-order DFS). Each node's top-K is the merge
            of its children's top-K lists plus its own terminal entry, truncated
            to K. Each node therefore holds at most K entries -> bounded memory.
* update(): when the batch writer changes a single query's count, we only walk
            that one root->leaf path and recompute top-K for the nodes on it,
            bottom-up. Siblings are untouched, so this is cheap per flush.

Entries are kept as (count, query) and ordered by count desc, then query asc for
deterministic tie-breaking (important for a reproducible, explainable demo).
"""
from __future__ import annotations

import threading

from config import MAX_SUGGESTIONS


class _Node:
    __slots__ = ("children", "term_count", "term_query", "top")

    def __init__(self) -> None:
        self.children: dict[str, _Node] = {}
        self.term_count: int = 0           # >0 if a full query ends here
        self.term_query: str | None = None
        self.top: list[tuple[int, str]] = []   # precomputed top-K for this prefix


def _merge_topk(lists: list[list[tuple[int, str]]], k: int) -> list[tuple[int, str]]:
    """Merge several already-sorted top-K lists into one truncated top-K."""
    seen: dict[str, int] = {}
    for lst in lists:
        for count, query in lst:
            # a query can only terminate at one node, so no real dup across
            # children; this guard is just defensive.
            if query not in seen or count > seen[query]:
                seen[query] = count
    merged = [(c, q) for q, c in seen.items()]
    merged.sort(key=lambda t: (-t[0], t[1]))
    return merged[:k]


class Trie:
    def __init__(self, k: int = MAX_SUGGESTIONS):
        self.k = k
        self._root = _Node()
        self._lock = threading.RLock()
        self._size = 0

    # -- build --------------------------------------------------------------
    def build(self, rows: list[tuple[str, int]]) -> None:
        """(Re)build the whole trie from (query, count) rows."""
        with self._lock:
            self._root = _Node()
            self._size = 0
            for query, count in rows:
                self._insert_terminal(query, count)
            self._compute_topk(self._root)

    def _insert_terminal(self, query: str, count: int) -> None:
        node = self._root
        for ch in query:
            nxt = node.children.get(ch)
            if nxt is None:
                nxt = _Node()
                node.children[ch] = nxt
            node = nxt
        if node.term_query is None:
            self._size += 1
        node.term_count = count
        node.term_query = query

    def _compute_topk(self, node: _Node) -> list[tuple[int, str]]:
        """Post-order DFS: set node.top from children + own terminal entry."""
        lists: list[list[tuple[int, str]]] = []
        if node.term_query is not None and node.term_count > 0:
            lists.append([(node.term_count, node.term_query)])
        for child in node.children.values():
            lists.append(self._compute_topk(child))
        node.top = _merge_topk(lists, self.k)
        return node.top

    # -- incremental update (from batch flush) ------------------------------
    def update(self, query: str, new_count: int) -> None:
        """
        Set `query`'s count to `new_count` (inserting it if new) and refresh the
        top-K of every node on its path, bottom-up.
        """
        if not query:
            return
        with self._lock:
            path = [self._root]
            node = self._root
            for ch in query:
                nxt = node.children.get(ch)
                if nxt is None:
                    nxt = _Node()
                    node.children[ch] = nxt
                node = nxt
                path.append(node)
            if node.term_query is None:
                self._size += 1
            node.term_count = new_count
            node.term_query = query
            # recompute top-K from the terminal up to the root
            for n in reversed(path):
                lists: list[list[tuple[int, str]]] = []
                if n.term_query is not None and n.term_count > 0:
                    lists.append([(n.term_count, n.term_query)])
                for child in n.children.values():
                    lists.append(child.top)
                n.top = _merge_topk(lists, self.k)

    # -- lookup -------------------------------------------------------------
    def top_k(self, prefix: str, limit: int | None = None) -> list[dict]:
        """Return up to `limit` suggestions for `prefix`, sorted by count desc."""
        limit = self.k if limit is None else limit
        with self._lock:
            node = self._root
            for ch in prefix:
                node = node.children.get(ch)
                if node is None:
                    return []          # no query starts with this prefix
            return [{"query": q, "count": c} for c, q in node.top[:limit]]

    @property
    def size(self) -> int:
        return self._size
