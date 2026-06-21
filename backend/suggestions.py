"""
Suggestion service: ties the cache and the Trie together.

Flow for GET /suggest?q=<prefix>:

    1. normalize the prefix (trim + lowercase) so "IP", " ip " and "ip" all hit
       the same cache key and the same trie path (spec: handle mixed-case input).
    2. look in the distributed cache first (consistent-hashing -> owner node).
       HIT  -> return the cached list.
    3. MISS -> compute the top-K from the Trie (the in-memory index built from
       the SQLite primary store), store it in the cache with a TTL, return it.

Edge cases handled gracefully (spec 4.1):
    * empty / missing prefix  -> empty suggestion list (no error)
    * prefix with no matches   -> empty suggestion list
"""
from __future__ import annotations

from cache import DistributedCache
from config import MAX_SUGGESTIONS
from trie import Trie


def normalize(prefix: str | None) -> str:
    return (prefix or "").strip().lower()


class SuggestionService:
    def __init__(self, trie: Trie, cache: DistributedCache, limit: int = MAX_SUGGESTIONS):
        self.trie = trie
        self.cache = cache
        self.limit = limit

    def suggest(self, raw_prefix: str | None) -> dict:
        prefix = normalize(raw_prefix)
        if not prefix:
            # empty/missing input -> graceful empty result, no cache, no trie walk
            return {"prefix": prefix, "source": "empty", "suggestions": []}

        hit, cached = self.cache.get(prefix)
        if hit:
            return {"prefix": prefix, "source": "cache", "suggestions": cached}

        suggestions = self.trie.top_k(prefix, self.limit)
        self.cache.set(prefix, suggestions)   # store result for this prefix (TTL)
        return {"prefix": prefix, "source": "trie", "suggestions": suggestions}
