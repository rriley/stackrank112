"""Pure merge logic for two tiered stack rankings over overlapping project sets.

Terminology
-----------
* A ranking is a list of *tiers* (best first); projects inside one tier are tied.
* *Anchors* are projects ranked by both teams.
* A relation ``rel`` between x and y is '>' (x ranked above y), '<' or '='.
* Pair-keyed dicts (decisions, answers) use ``pair_key(x, y)`` == "x|y" with
  x < y lexicographically, and store the relation of x relative to y.

Placement keys
--------------
Given the consensus anchor order with n tiers, every non-anchor project is
assigned an integer *key* in [0, 2n]:
  * even key 2g -> in the gap just above anchor tier g (2n = below the last one)
  * odd key 2k+1 -> tied with anchor tier k
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from itertools import combinations
from typing import Iterable, Literal, Mapping

Tiers = list[list[str]]
Rel = Literal[">", "<", "="]

FLIP: dict[str, str] = {">": "<", "<": ">", "=": "="}


# ---------------------------------------------------------------- basics


def pair_key(x: str, y: str) -> str:
    return f"{x}|{y}" if x < y else f"{y}|{x}"


def split_key(key: str) -> tuple[str, str]:
    x, y = key.split("|", 1)
    return x, y


def lookup(d: Mapping[str, str], x: str, y: str) -> str | None:
    """Relation of x vs y from a pair-keyed dict, or None."""
    r = d.get(pair_key(x, y))
    if r is None:
        return None
    return r if x < y else FLIP[r]


def positions(tiers: Tiers) -> dict[str, int]:
    return {p: i for i, tier in enumerate(tiers) for p in tier}


def rel_from_pos(pos: Mapping[str, int], x: str, y: str) -> Rel:
    a, b = pos[x], pos[y]
    return ">" if a < b else "<" if a > b else "="


def competition_ranks(tiers: Tiers) -> dict[str, int]:
    """Standard competition ranking: 1, 2, 2, 4 ..."""
    ranks: dict[str, int] = {}
    seen = 0
    for tier in tiers:
        for p in tier:
            ranks[p] = seen + 1
        seen += len(tier)
    return ranks


def restrict(tiers: Tiers, keep: Iterable[str]) -> Tiers:
    keep = set(keep)
    out = [[p for p in tier if p in keep] for tier in tiers]
    return [t for t in out if t]


def clean_tiers(tiers: Tiers) -> Tiers:
    return [list(t) for t in tiers if t]


def validate_tiers(tiers: object, allowed: set[str]) -> Tiers:
    """Validate client-supplied tiers; raises ValueError."""
    if not isinstance(tiers, list) or not all(isinstance(t, list) for t in tiers):
        raise ValueError("tiers must be a list of lists")
    seen: set[str] = set()
    for tier in tiers:
        for p in tier:
            if not isinstance(p, str):
                raise ValueError("project ids must be strings")
            if p not in allowed:
                raise ValueError(f"unknown or unassigned project: {p}")
            if p in seen:
                raise ValueError(f"duplicate project: {p}")
            seen.add(p)
    return clean_tiers(tiers)  # type: ignore[arg-type]


def state_hash(*parts: object) -> str:
    blob = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


# ---------------------------------------------------------- disagreements


def normalized_anchor_positions(tiers: Tiers, anchors: set[str]) -> dict[str, float]:
    at = restrict(tiers, anchors)
    m = len(at)
    return {p: (i / (m - 1) if m > 1 else 0.5) for i, tier in enumerate(at) for p in tier}


@dataclass
class Displacement:
    pid: str
    a_rank: int
    b_rank: int
    a_norm: float
    b_norm: float

    @property
    def delta(self) -> float:
        return self.b_norm - self.a_norm


def displacements(a: Tiers, b: Tiers, anchors: set[str]) -> list[Displacement]:
    na, nb = normalized_anchor_positions(a, anchors), normalized_anchor_positions(b, anchors)
    ra, rb = competition_ranks(restrict(a, anchors)), competition_ranks(restrict(b, anchors))
    out = [Displacement(p, ra[p], rb[p], na[p], nb[p]) for p in anchors if p in na and p in nb]
    out.sort(key=lambda d: (-abs(d.delta), d.pid))
    return out


@dataclass
class Conflict:
    x: str
    y: str
    a: Rel  # relation of x vs y according to team A
    b: Rel  # ... according to team B
    kind: Literal["conflict", "tie_vs_strict"]
    score: float

    @property
    def key(self) -> str:
        return pair_key(self.x, self.y)

    @property
    def default(self) -> Rel | None:
        """The automatic choice, if any (strict side wins over a tie)."""
        if self.kind == "tie_vs_strict":
            return self.a if self.a != "=" else self.b
        return None


def anchor_conflicts(a: Tiers, b: Tiers, anchors: set[str]) -> list[Conflict]:
    pa, pb = positions(a), positions(b)
    na, nb = normalized_anchor_positions(a, anchors), normalized_anchor_positions(b, anchors)
    out: list[Conflict] = []
    for x, y in combinations(sorted(p for p in anchors if p in pa and p in pb), 2):
        ra, rb = rel_from_pos(pa, x, y), rel_from_pos(pb, x, y)
        if ra == rb:
            continue
        kind = "conflict" if "=" not in (ra, rb) else "tie_vs_strict"
        score = abs(na[x] - nb[x]) + abs(na[y] - nb[y])
        out.append(Conflict(x, y, ra, rb, kind, score))
    out.sort(key=lambda c: (c.kind != "conflict", -c.score, c.x, c.y))
    return out


# ------------------------------------------------------- consensus order


class _UnionFind:
    def __init__(self, items: Iterable[str]):
        self.parent = {i: i for i in items}

    def find(self, i: str) -> str:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


@dataclass
class Consensus:
    conflicts: list[Conflict]
    unresolved: list[Conflict]  # strict conflicts not decided nor implied
    implied: dict[str, Rel]  # conflict pair -> relation implied by transitivity
    effective: dict[str, Rel]  # final relation used for every conflict/tie pair
    order: Tiers | None  # consensus anchor tiers when complete
    cycle: list[str] | None = None  # set when decisions are contradictory

    @property
    def complete(self) -> bool:
        return self.order is not None


def _anchor_relations(
    a: Tiers, b: Tiers, anchors: set[str], decisions: Mapping[str, str], conflicts: list[Conflict]
) -> tuple[dict[str, Rel], list[Conflict]]:
    """Direct relation for every anchor pair that has one; plus pending conflicts."""
    pa = positions(a)
    by_key = {c.key: c for c in conflicts}
    rels: dict[str, Rel] = {}
    pending: list[Conflict] = []
    for x, y in combinations(sorted(anchors), 2):
        k = pair_key(x, y)
        if k in decisions:
            rels[k] = decisions[k]  # type: ignore[assignment]
        elif k in by_key:
            c = by_key[k]
            if c.default is not None:
                rels[k] = c.default
            else:
                pending.append(c)
        else:
            rels[k] = rel_from_pos(pa, x, y)
    return rels, pending


def _find_cycle(nodes: list[str], edges: dict[str, set[str]]) -> list[str] | None:
    color: dict[str, int] = {n: 0 for n in nodes}
    stack: list[str] = []

    def dfs(n: str) -> list[str] | None:
        color[n] = 1
        stack.append(n)
        for m in sorted(edges.get(n, ())):
            if color[m] == 1:
                return stack[stack.index(m):] + [m]
            if color[m] == 0:
                found = dfs(m)
                if found:
                    return found
        stack.pop()
        color[n] = 2
        return None

    for n in nodes:
        if color[n] == 0:
            found = dfs(n)
            if found:
                return found
    return None


def consensus_anchor_order(
    a: Tiers, b: Tiers, anchors: set[str], decisions: Mapping[str, str]
) -> Consensus:
    conflicts = anchor_conflicts(a, b, anchors)
    rels, pending = _anchor_relations(a, b, anchors, decisions, conflicts)

    uf = _UnionFind(anchors)
    for k, r in rels.items():
        if r == "=":
            uf.union(*split_key(k))

    edges: dict[str, set[str]] = {}
    for k, r in rels.items():
        if r == "=":
            continue
        x, y = split_key(k)
        hi, lo = (x, y) if r == ">" else (y, x)
        ghi, glo = uf.find(hi), uf.find(lo)
        if ghi == glo:
            # strict relation inside a tie group -> contradiction
            return Consensus(conflicts, pending, {}, {}, None, cycle=[hi, lo, hi])
        edges.setdefault(ghi, set()).add(glo)

    groups = sorted({uf.find(p) for p in anchors})
    cycle = _find_cycle(groups, edges)
    if cycle:
        return Consensus(conflicts, pending, {}, {}, None, cycle=cycle)

    reach: dict[str, set[str]] = {}

    def reachable(g: str) -> set[str]:
        if g not in reach:
            out: set[str] = set()
            for m in edges.get(g, ()):
                out.add(m)
                out |= reachable(m)
            reach[g] = out
        return reach[g]

    implied: dict[str, Rel] = {}
    unresolved: list[Conflict] = []
    for c in pending:
        gx, gy = uf.find(c.x), uf.find(c.y)
        if gx == gy:
            implied[c.key] = "="
        elif gy in reachable(gx):
            implied[c.key] = ">"
        elif gx in reachable(gy):
            implied[c.key] = "<"
        else:
            unresolved.append(c)

    effective: dict[str, Rel] = {}
    for c in conflicts:
        effective[c.key] = rels.get(c.key) or implied.get(c.key)  # type: ignore[assignment]

    if unresolved:
        return Consensus(conflicts, unresolved, implied, effective, None)

    # Kahn topological sort over groups (deterministic).
    indeg = {g: 0 for g in groups}
    for g, outs in edges.items():
        for m in outs:
            indeg[m] += 1
    pa = positions(a)
    members: dict[str, list[str]] = {}
    for p in anchors:
        members.setdefault(uf.find(p), []).append(p)
    ready = sorted(g for g in groups if indeg[g] == 0)
    order: Tiers = []
    while ready:
        g = ready.pop(0)
        order.append(sorted(members[g], key=lambda p: (pa.get(p, 0), p)))
        for m in sorted(edges.get(g, ())):
            indeg[m] -= 1
            if indeg[m] == 0:
                ready.append(m)
        ready.sort()
    return Consensus(conflicts, [], implied, effective, order)


def check_decision(
    a: Tiers, b: Tiers, anchors: set[str], decisions: Mapping[str, str], x: str, y: str, r: Rel
) -> list[str] | None:
    """Return a cycle (list of pids) if adding decision x r y is contradictory."""
    trial = dict(decisions)
    trial[pair_key(x, y)] = r if x < y else FLIP[r]
    cons = consensus_anchor_order(a, b, anchors, trial)
    return cons.cycle


# ---------------------------------------------------------- placement


@dataclass
class Window:
    pid: str
    team: Literal["A", "B"]
    auto_key: int | None  # None -> needs manual placement
    lo: int  # inclusive range of keys offered for manual placement
    hi: int
    above: list[str] = field(default_factory=list)  # anchors the team put above (team order)
    below: list[str] = field(default_factory=list)
    tied: list[str] = field(default_factory=list)


def placement_windows(
    team: Literal["A", "B"], tiers: Tiers, team_only: set[str], anchor_order: Tiers
) -> list[Window]:
    cpos = positions(anchor_order)
    n = len(anchor_order)
    pos = positions(tiers)
    anchors_in_team = [p for p in pos if p in cpos]
    out: list[Window] = []
    for x in sorted(team_only, key=lambda p: (pos.get(p, 0), p)):
        if x not in pos:
            continue
        U = [p for p in anchors_in_team if pos[p] < pos[x]]
        L = [p for p in anchors_in_team if pos[p] > pos[x]]
        E = [p for p in anchors_in_team if pos[p] == pos[x]]
        max_u = max((cpos[p] for p in U), default=-1)
        min_l = min((cpos[p] for p in L), default=n)
        cand = [2 * (max_u + 1), 2 * min_l] + [2 * cpos[p] + 1 for p in E]
        auto: int | None = None
        if E:
            ks = {cpos[p] for p in E}
            if len(ks) == 1:
                k = next(iter(ks))
                if max_u < k < min_l:
                    auto = 2 * k + 1
        elif max_u + 1 <= min_l:
            auto = 2 * (max_u + 1)
        lo = max(0, min(cand))
        hi = min(2 * n, max(cand))
        by_pos = lambda ps: sorted(ps, key=lambda p: (pos[p], p))  # noqa: E731
        out.append(Window(x, team, auto, lo, hi, by_pos(U), by_pos(L), by_pos(E)))
    return out


def describe_key(key: int, anchor_order: Tiers, titles: Mapping[str, str] | None = None) -> str:
    def name(tier: list[str]) -> str:
        return " = ".join((titles or {}).get(p, p) for p in tier)

    n = len(anchor_order)
    if key % 2 == 1:
        return f"tied with {name(anchor_order[key // 2])}"
    g = key // 2
    if n == 0:
        return "(no anchors)"
    if g == 0:
        return f"above {name(anchor_order[0])}"
    if g == n:
        return f"below {name(anchor_order[-1])}"
    return f"between {name(anchor_order[g - 1])} and {name(anchor_order[g])}"


# --------------------------------------------------- gap interleaving


def merge_chains(
    ta: Tiers, tb: Tiers, answers: Mapping[str, str]
) -> tuple[Tiers | None, tuple[str, str] | None, int]:
    """Merge two internally-ordered tier chains via binary insertion.

    Returns (merged, None, n_answers_used) when every needed comparison is in
    ``answers``, else (None, (b_rep, a_rep), n_used) — the next question,
    asking how b_rep compares to a_rep.
    """
    p = len(ta)
    keys: list[int] = []
    ilo = 0
    used = 0
    for tier in tb:
        rep = tier[0]
        lo, hi = ilo, p
        tie: int | None = None
        while lo < hi:
            mid = (lo + hi) // 2
            r = lookup(answers, rep, ta[mid][0])
            if r is None:
                return None, (rep, ta[mid][0]), used
            used += 1
            if r == ">":
                hi = mid
            elif r == "<":
                lo = mid + 1
            else:
                tie = mid
                break
        if tie is not None:
            keys.append(2 * tie + 1)
            ilo = tie + 1
        else:
            keys.append(2 * lo)
            ilo = lo
    merged: Tiers = []
    for i in range(p + 1):
        merged.extend(list(t) for t, k in zip(tb, keys) if k == 2 * i)
        if i < p:
            row = list(ta[i])
            for t, k in zip(tb, keys):
                if k == 2 * i + 1:
                    row.extend(t)
            merged.append(row)
    return merged, None, used


# ------------------------------------------------------- full pipeline


@dataclass
class Question:
    b: str  # project from team B's chain
    a: str  # project from team A's chain
    key: int  # gap key


@dataclass
class MergeResult:
    anchors: set[str]
    consensus: Consensus
    windows: list[Window] = field(default_factory=list)
    keys: dict[str, int] = field(default_factory=dict)  # resolved keys
    needs_placement: list[Window] = field(default_factory=list)
    question: Question | None = None
    pending_gaps: int = 0
    proposal: Tiers | None = None

    @property
    def stage(self) -> str:
        if not self.consensus.complete:
            return "resolve"
        if self.needs_placement or self.question:
            return "place"
        return "final"


def compute_merge(
    assigned: Mapping[str, str],
    a: Tiers,
    b: Tiers,
    decisions: Mapping[str, str],
    placements: Mapping[str, int],
    answers: Mapping[str, str],
) -> MergeResult:
    """assigned: pid -> 'A' | 'B' | 'both'."""
    anchors = {p for p, t in assigned.items() if t == "both"}
    a_only = {p for p, t in assigned.items() if t == "A"}
    b_only = {p for p, t in assigned.items() if t == "B"}
    cons = consensus_anchor_order(a, b, anchors, decisions)
    res = MergeResult(anchors, cons)
    if not cons.complete:
        return res
    order = cons.order or []
    res.windows = placement_windows("A", a, a_only, order) + placement_windows("B", b, b_only, order)
    for w in res.windows:
        if w.auto_key is not None:
            res.keys[w.pid] = w.auto_key
        elif w.pid in placements and w.lo <= placements[w.pid] <= w.hi:
            res.keys[w.pid] = int(placements[w.pid])
        else:
            res.needs_placement.append(w)
    if res.needs_placement:
        return res

    n = len(order)
    by_key: dict[int, dict[str, list[str]]] = {}
    for w in res.windows:
        by_key.setdefault(res.keys[w.pid], {"A": [], "B": []})[w.team].append(w.pid)

    final: Tiers = []
    for key in range(2 * n + 1):
        bucket = by_key.get(key, {"A": [], "B": []})
        if key % 2 == 1:
            final.append(list(order[key // 2]) + sorted(bucket["A"]) + sorted(bucket["B"]))
            continue
        ta, tb = restrict(a, bucket["A"]), restrict(b, bucket["B"])
        merged, q, _ = merge_chains(ta, tb, answers)
        if q is not None:
            res.pending_gaps += 1
            if res.question is None:
                res.question = Question(b=q[0], a=q[1], key=key)
            continue
        final.extend(merged or [])
    if res.question is None:
        res.proposal = clean_tiers(final)
    return res


# ---------------------------------------------------------- violations


@dataclass
class Violation:
    x: str  # expected above (or tied for '=')
    y: str
    expected: Rel
    actual: Rel
    severity: Literal["hard", "soft"]
    source: str  # 'both', 'A', 'B'


def constraint_violations(final: Tiers, a: Tiers, b: Tiers) -> list[Violation]:
    """Orders the final list breaks.

    hard: both teams strictly agree and the final list reverses it.
    soft: a strict order from both teams that the final ties, or a strict
          order from a single team (pair ranked only by that team) that the
          final reverses or ties.
    Pairs the teams disagree on are the admin's call and are never reported.
    """
    pf, pa, pb = positions(final), positions(a), positions(b)
    out: list[Violation] = []
    for x, y in combinations(sorted(pf), 2):
        ra = rel_from_pos(pa, x, y) if x in pa and y in pa else None
        rb = rel_from_pos(pb, x, y) if x in pb and y in pb else None
        rf = rel_from_pos(pf, x, y)
        if ra is not None and rb is not None:
            if ra != rb or ra == "=" or rf == ra:
                continue
            sev, src, exp = ("hard" if rf == FLIP[ra] else "soft"), "both", ra
        elif ra is not None or rb is not None:
            exp = ra or rb  # type: ignore[assignment]
            if exp == "=" or rf == exp:
                continue
            sev, src = "soft", ("A" if ra is not None else "B")
        else:
            continue
        hi, lo = (x, y) if exp == ">" else (y, x)
        out.append(Violation(hi, lo, ">", FLIP[rf] if hi != x else rf, sev, src))  # type: ignore[arg-type]
    out.sort(key=lambda v: (v.severity != "hard", v.x, v.y))
    return out
