"""Deterministic test shard assignment with stable hashing and empty-shard rebalancing.

Sharding partitions collected test scopes across independent CI jobs or hosts before execution
(distinct from pytest-xdist worker parallelism within a single shard).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence


def parse_shard(spec: str) -> tuple[int, int]:
    """Parse ``<index>/<total>`` (1-based) into ``(index, total)``."""
    parts = spec.strip().split("/")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise ValueError(f"invalid shard specification {spec!r}; expected '<index>/<total>' (e.g. '1/3')")
    index, total = int(parts[0]), int(parts[1])
    if total < 1 or index < 1 or index > total:
        raise ValueError(f"invalid shard range {spec!r}; require 1 <= index <= total")
    return index, total


def raw_hash_shard(scope_key: str, total: int) -> int:
    """Return the 0-based shard index for ``scope_key`` using stable SHA-256 hashing."""
    digest = hashlib.sha256(scope_key.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % total


def assign_shards(
    scopes: Sequence[str],
    total: int,
    durations: Mapping[str, float] | None = None,
) -> list[list[str]]:
    """Assign unique ``scopes`` deterministically across ``total`` shards.

    When ``durations`` is supplied (non-empty), assigns scopes via greedy Longest Processing Time (LPT)
    bin-packing. Otherwise uses stable SHA-256 modulo hashing followed by deterministic rebalancing
    whenever ``len(unique_scopes) >= total`` and hash skew leaves one or more shards empty.
    """
    if total < 1:
        raise ValueError(f"total shards must be >= 1, got {total}")

    unique_scopes = sorted(set(scopes))
    buckets: list[list[str]] = [[] for _ in range(total)]
    if not unique_scopes:
        return buckets

    if durations:
        known = [float(v) for v in durations.values() if v >= 0]
        default_duration = (sum(known) / len(known)) if known else 1.0
        ordered = sorted(unique_scopes, key=lambda s: (-float(durations.get(s, default_duration)), s))
        loads = [0.0] * total
        for scope in ordered:
            target = min(range(total), key=lambda i: (loads[i], i))
            buckets[target].append(scope)
            loads[target] += float(durations.get(scope, default_duration))
        for bucket in buckets:
            bucket.sort()
        return buckets

    for scope in unique_scopes:
        buckets[raw_hash_shard(scope, total)].append(scope)

    for bucket in buckets:
        bucket.sort()

    if len(unique_scopes) >= total:
        while any(not bucket for bucket in buckets):
            target = next(i for i, bucket in enumerate(buckets) if not bucket)
            donor = max(range(total), key=lambda i: (len(buckets[i]), i))
            moved = buckets[donor].pop()
            buckets[target].append(moved)
            buckets[target].sort()

    return buckets


def select_shard_scopes(
    scopes: Sequence[str],
    index: int,
    total: int,
    durations: Mapping[str, float] | None = None,
) -> set[str]:
    """Return the set of ``scopes`` assigned to 1-based shard ``index`` of ``total``."""
    if total < 1 or index < 1 or index > total:
        raise ValueError(f"invalid shard {index}/{total}; require 1 <= index <= total")
    return set(assign_shards(scopes, total, durations)[index - 1])
