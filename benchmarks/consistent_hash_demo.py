"""
Reproducible demonstration of consistent-hashing behavior (for the report/viva).

Shows two things the assignment asks us to evidence:
  1. Keys are distributed roughly evenly across the cache nodes (virtual nodes).
  2. Adding or removing a node only re-homes ~1/N of the keys -- NOT all of them
     (which is what a naive hash % N would do).

Run:
    python benchmarks/consistent_hash_demo.py
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from consistent_hash import HashRing  # noqa: E402


def naive_mod_remap(keys, n_before, n_after) -> float:
    """For contrast: fraction of keys that move under hash % N when N changes."""
    moved = 0
    for k in keys:
        h = hash(k)
        if (h % n_before) != (h % n_after):
            moved += 1
    return moved / len(keys)


def main() -> None:
    rng = random.Random(123)
    keys = ["".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(4))
            for _ in range(20000)]

    nodes = ["cache-node-0", "cache-node-1", "cache-node-2"]
    ring = HashRing(nodes)

    print("=== Distribution across 3 nodes (consistent hashing, 150 vnodes) ===")
    dist = ring.distribution(keys)
    for n in sorted(dist):
        print(f"  {n}: {dist[n]:>6} keys  ({dist[n] / len(keys) * 100:.1f}%)")

    before = {k: ring.get_node(k) for k in keys}
    ring.add_node("cache-node-3")
    after = {k: ring.get_node(k) for k in keys}
    moved = sum(1 for k in keys if before[k] != after[k]) / len(keys)

    print("\n=== Adding a 4th node ===")
    print(f"  consistent hashing remapped: {moved * 100:.1f}% of keys "
          f"(ideal ~{100 / 4:.0f}%)")
    print(f"  naive hash % N would remap:  "
          f"{naive_mod_remap(keys, 3, 4) * 100:.1f}% of keys")

    ring.remove_node("cache-node-3")
    after2 = {k: ring.get_node(k) for k in keys}
    moved2 = sum(1 for k in keys if after[k] != after2[k]) / len(keys)
    print("\n=== Removing the 4th node again ===")
    print(f"  consistent hashing remapped: {moved2 * 100:.1f}% of keys")
    print("\nTakeaway: a hash ring localizes churn to ~1/N of keys, so adding or "
          "removing a cache node does NOT wipe the whole cache.")


if __name__ == "__main__":
    main()
