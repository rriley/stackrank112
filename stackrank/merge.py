"""Pure merge logic for two tiered stack rankings over overlapping project sets.

Terminology
-----------
* A ranking is a list of *tiers* (best first); projects inside one tier are tied.
* *Anchors* are projects ranked by both teams.
* A relation ``rel`` between x and y is '>' (x ranked above y), '<' or '='.
* Pair-keyed dicts (decisions) use ``pair_key(x, y)`` == "x|y" with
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


# ------------------------------------------------------- board layout
#
# Step 3 is a drag-and-drop board: all projects as tiers, with the shared
# (anchor) projects locked in the consensus order. Single-team projects start in
# the gap their team implied; displaced ones start in an "unplaced" tray.


def layout_keys(tiers: Tiers, anchor_order: Tiers) -> dict[str, int]:
    """Placement key of every non-anchor project on a board (see module doc)."""
    cpos = positions(anchor_order)
    keys: dict[str, int] = {}
    g = 0  # anchor tiers passed so far
    for tier in tiers:
        anc = [p for p in tier if p in cpos]
        if anc:
            k = cpos[anc[0]]
            for p in tier:
                if p not in cpos:
                    keys[p] = 2 * k + 1
            g = k + 1
        else:
            for p in tier:
                keys[p] = 2 * g
    return keys


def _norm_positions(tiers: Tiers) -> dict[str, float]:
    """Relative position in a team's full list: 0 = top, 1 = bottom."""
    ranks = competition_ranks(tiers)
    n = sum(len(t) for t in tiers)
    return {p: (r - 1) / (n - 1) if n > 1 else 0.0 for p, r in ranks.items()}


def default_layout(a: Tiers, b: Tiers, windows: list[Window], anchor_order: Tiers) -> tuple[Tiers, list[str]]:
    """Starting board: each single-team project in its implied gap.

    Where both teams have projects in the same gap, the two chains are merged
    by relative position in each team's own list (a first guess for the admin
    to check). Displaced projects go to the unplaced tray.
    """
    na, nb = _norm_positions(a), _norm_positions(b)
    by_key: dict[int, dict[str, list[str]]] = {}
    unplaced: list[str] = []
    for w in windows:
        if w.auto_key is None:
            unplaced.append(w.pid)
        else:
            by_key.setdefault(w.auto_key, {"A": [], "B": []})[w.team].append(w.pid)

    tiers: Tiers = []
    for key in range(2 * len(anchor_order) + 1):
        bucket = by_key.get(key, {"A": [], "B": []})
        if key % 2 == 1:
            tiers.append(list(anchor_order[key // 2]) + bucket["A"] + bucket["B"])
            continue
        chains = []
        for team, src, norm in (("A", a, na), ("B", b, nb)):
            for i, tier in enumerate(restrict(src, bucket[team])):
                score = sum(norm[p] for p in tier) / len(tier)
                chains.append((score, team, i, tier))
        chains.sort(key=lambda c: (c[0], c[1], c[2]))
        tiers.extend(list(c[3]) for c in chains)
    return clean_tiers(tiers), unplaced


def validate_layout(
    tiers: object, unplaced: object, anchor_order: Tiers, all_pids: set[str]
) -> tuple[Tiers, list[str]]:
    """Check a client-supplied board; raises ValueError."""
    if not isinstance(unplaced, list) or not all(isinstance(p, str) for p in unplaced):
        raise ValueError("unplaced must be a list of project ids")
    clean = validate_tiers(tiers, all_pids)
    placed = {p for t in clean for p in t}
    if placed & set(unplaced) or len(set(unplaced)) != len(unplaced):
        raise ValueError("a project appears more than once")
    if placed | set(unplaced) != all_pids:
        raise ValueError("every project must be on the board or in the tray exactly once")
    anchors = {p for t in anchor_order for p in t}
    if anchors & set(unplaced):
        raise ValueError("shared projects can't be unplaced")
    got = [sorted(t) for t in restrict(clean, anchors)]
    if got != [sorted(t) for t in anchor_order]:
        raise ValueError("shared projects must stay in the order from step 2")
    return clean, list(unplaced)


@dataclass
class Flag:
    kind: Literal["range", "order"]
    team: Literal["A", "B"]
    x: str  # the flagged project ('order': ranked above y by its team)
    y: str | None = None
    above: str | None = None  # 'range': nearest anchor the team put above x
    below: str | None = None
    tied: str | None = None


def placement_flags(tiers: Tiers, windows: list[Window], a: Tiers, b: Tiers, anchor_order: Tiers) -> list[Flag]:
    """Single-team projects placed outside the range their team implied, and
    pairs of single-team projects whose own team's order is reversed or tied."""
    keys = layout_keys(tiers, anchor_order)
    flags: list[Flag] = []
    for w in windows:
        if w.pid not in keys:
            continue
        k = keys[w.pid]
        ok = (k == w.auto_key) if w.auto_key is not None else (w.lo <= k <= w.hi)
        if not ok:
            flags.append(Flag("range", w.team, w.pid, above=w.above[-1] if w.above else None,
                              below=w.below[0] if w.below else None, tied=w.tied[0] if w.tied else None))
    pos = positions(tiers)
    for team, src in (("A", a), ("B", b)):
        tp = positions(src)
        mine = sorted(w.pid for w in windows if w.team == team and w.pid in pos)
        for x, y in combinations(mine, 2):
            r = rel_from_pos(tp, x, y)
            if r == "=" or rel_from_pos(pos, x, y) == r:
                continue
            hi, lo = (x, y) if r == ">" else (y, x)
            flags.append(Flag("order", team, hi, y=lo))  # type: ignore[arg-type]
    return flags


@dataclass
class MixedGap:
    key: int
    above: list[str]  # anchor tier just above the gap ([] at the top)
    below: list[str]  # anchor tier just below ([] at the bottom)
    pids: list[str]


def mixed_gaps(tiers: Tiers, anchor_order: Tiers, assigned: Mapping[str, str]) -> list[MixedGap]:
    """Gaps holding projects from both teams: their relative order is a guess."""
    keys = layout_keys(tiers, anchor_order)
    by_key: dict[int, list[str]] = {}
    for tier in tiers:
        for p in tier:
            if p in keys and keys[p] % 2 == 0:
                by_key.setdefault(keys[p], []).append(p)
    out = []
    n = len(anchor_order)
    for k, pids in sorted(by_key.items()):
        if {assigned[p] for p in pids} >= {"A", "B"}:
            g = k // 2
            out.append(MixedGap(k, list(anchor_order[g - 1]) if g > 0 else [],
                                list(anchor_order[g]) if g < n else [], pids))
    return out


# ------------------------------------------------------- full pipeline


@dataclass
class MergeResult:
    anchors: set[str]
    consensus: Consensus
    windows: list[Window] = field(default_factory=list)
    basis: str = ""  # hash of the inputs a saved layout depends on
    board: Tiers = field(default_factory=list)
    unplaced: list[str] = field(default_factory=list)
    layout_reset: bool = False  # a saved layout was discarded (inputs changed)
    flags: list[Flag] = field(default_factory=list)
    mixed: list[MixedGap] = field(default_factory=list)
    proposal: Tiers | None = None

    @property
    def stage(self) -> str:
        if not self.consensus.complete:
            return "resolve"
        if self.unplaced:
            return "place"
        return "final"


def compute_merge(
    assigned: Mapping[str, str],
    a: Tiers,
    b: Tiers,
    decisions: Mapping[str, str],
    layout: Mapping[str, object] | None = None,
) -> MergeResult:
    """assigned: pid -> 'A' | 'B' | 'both'.
    layout: saved board {'tiers', 'unplaced', 'basis'} or None."""
    anchors = {p for p, t in assigned.items() if t == "both"}
    a_only = {p for p, t in assigned.items() if t == "A"}
    b_only = {p for p, t in assigned.items() if t == "B"}
    cons = consensus_anchor_order(a, b, anchors, decisions)
    res = MergeResult(anchors, cons)
    if not cons.complete:
        return res
    order = cons.order or []
    res.windows = placement_windows("A", a, a_only, order) + placement_windows("B", b, b_only, order)
    res.basis = state_hash(dict(assigned), a, b, order)

    board: tuple[Tiers, list[str]] | None = None
    if layout is not None:
        if layout.get("basis") == res.basis:
            try:
                board = validate_layout(layout.get("tiers"), layout.get("unplaced"), order, set(assigned))
            except ValueError:
                board = None
        res.layout_reset = board is None
    if board is None:
        board = default_layout(a, b, res.windows, order)
    res.board, res.unplaced = board
    res.flags = placement_flags(res.board, res.windows, a, b, order)
    res.mixed = mixed_gaps(res.board, order, assigned)
    if not res.unplaced:
        res.proposal = clean_tiers(res.board)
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
