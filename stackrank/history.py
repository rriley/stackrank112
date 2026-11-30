"""Describing a change between two snapshots of a team's ranking (pure functions)."""

from __future__ import annotations


def _lcs(a: list[str], b: list[str]) -> set[str]:
    """Items on a longest common subsequence of a and b (items are unique)."""
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            dp[i][j] = dp[i + 1][j + 1] + 1 if a[i] == b[j] else max(dp[i + 1][j], dp[i][j + 1])
    keep: set[str] = set()
    i = j = 0
    while i < n and j < m:
        if a[i] == b[j]:
            keep.add(a[i])
            i += 1
            j += 1
        elif dp[i + 1][j] >= dp[i][j + 1]:
            i += 1
        else:
            j += 1
    return keep


def _positions(tiers: list[list[str]]) -> dict[str, tuple[int, int]]:
    """pid -> (competition rank, size of its tier)."""
    out: dict[str, tuple[int, int]] = {}
    seen = 0
    for t in tiers:
        for p in t:
            out[p] = (seen + 1, len(t))
        seen += len(t)
    return out


def _name(pid: str, titles: dict[str, str]) -> str:
    t = titles.get(pid, pid)
    return f"“{t[:57] + '…' if len(t) > 60 else t}”"


def describe_tiers_change(old: list[list[str]], new: list[list[str]], titles: dict[str, str]) -> str:
    """A short human summary of how a ranking changed, e.g. 'Moved “X” to #4 (tied)'."""
    old_flat = [p for t in old for p in t]
    new_flat = [p for t in new for p in t]
    old_set, new_set = set(old_flat), set(new_flat)
    pos = _positions(new)

    def where(pid: str) -> str:
        rank, size = pos[pid]
        return f"#{rank}" + (" (tied)" if size > 1 else "")

    added = [p for p in new_flat if p not in old_set]
    removed = [p for p in old_flat if p not in new_set]
    keep = _lcs([p for p in old_flat if p in new_set], [p for p in new_flat if p in old_set])
    moved = [p for p in new_flat if p in old_set and p not in keep]

    parts: list[str] = []
    if len(added) == 1:
        parts.append(f"Ranked {_name(added[0], titles)} at {where(added[0])}")
    elif added:
        parts.append(f"Ranked {len(added)} projects")
    if len(moved) == 1:
        parts.append(f"Moved {_name(moved[0], titles)} to {where(moved[0])}")
    elif moved:
        tier = next((t for t in new if moved[0] in t), [])
        if set(tier) == set(moved):
            parts.append(f"Moved the {len(moved)} tied projects to {where(moved[0]).split()[0]}")
        else:
            parts.append(f"Moved {len(moved)} projects")
    if len(removed) == 1:
        parts.append(f"Unranked {_name(removed[0], titles)}")
    elif removed:
        parts.append(f"Unranked {len(removed)} projects")
    if parts:
        return "; ".join(parts)

    old_mates = {p: frozenset(t) for t in old for p in t}
    changed = [p for t in new for p in t if old_mates.get(p) != frozenset(t)]
    if changed:
        return f"Changed ties around #{min(pos[p][0] for p in changed)}"
    return "Saved (no change)"
