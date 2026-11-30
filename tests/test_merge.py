import math

import pytest

from stackrank.merge import (
    anchor_conflicts,
    check_decision,
    competition_ranks,
    compute_merge,
    consensus_anchor_order,
    constraint_violations,
    merge_chains,
    pair_key,
    placement_windows,
    validate_tiers,
)


def T(s: str):
    """'a b=c d' -> [['a'], ['b', 'c'], ['d']]"""
    return [tier.split("=") for tier in s.split()]


ANCH = {"a1", "a2", "a3", "a4"}


def test_competition_ranks():
    assert competition_ranks(T("x y=z w")) == {"x": 1, "y": 2, "z": 2, "w": 4}


def test_validate_tiers_rejects_dupes_and_unknown():
    with pytest.raises(ValueError):
        validate_tiers([["a"], ["a"]], {"a"})
    with pytest.raises(ValueError):
        validate_tiers([["zz"]], {"a"})
    assert validate_tiers([["a"], [], ["b"]], {"a", "b"}) == [["a"], ["b"]]


def test_identical_rankings_have_no_conflicts():
    a = T("a1 a2 a3 a4")
    cons = consensus_anchor_order(a, a, ANCH, {})
    assert cons.conflicts == []
    assert cons.order == T("a1 a2 a3 a4")


def test_single_swap_requires_decision():
    a, b = T("a1 a2 a3 a4"), T("a1 a3 a2 a4")
    cons = consensus_anchor_order(a, b, ANCH, {})
    assert [c.key for c in cons.unresolved] == ["a2|a3"]
    assert not cons.complete
    cons = consensus_anchor_order(a, b, ANCH, {"a2|a3": "<"})
    assert cons.order == T("a1 a3 a2 a4")
    cons = consensus_anchor_order(a, b, ANCH, {"a2|a3": "="})
    assert cons.order == T("a1 a2=a3 a4")


def test_transitivity_resolves_remaining_conflicts():
    # A: a1>a2>a3, B: a3>a2>a1 -> three conflicts; deciding two implies the third
    anchors = {"a1", "a2", "a3"}
    a, b = T("a1 a2 a3"), T("a3 a2 a1")
    cons = consensus_anchor_order(a, b, anchors, {})
    assert len(cons.unresolved) == 3
    cons = consensus_anchor_order(a, b, anchors, {"a1|a2": ">", "a2|a3": ">"})
    assert cons.unresolved == []
    assert cons.implied == {"a1|a3": ">"}
    assert cons.order == T("a1 a2 a3")


def test_cycle_from_decisions_is_rejected():
    anchors = {"a1", "a2", "a3"}
    a, b = T("a1 a2 a3"), T("a3 a2 a1")
    decisions = {"a1|a2": ">", "a2|a3": ">"}
    # a3 above a1 would close the loop a1>a2>a3>a1
    cycle = check_decision(a, b, anchors, decisions, "a3", "a1", ">")
    assert cycle is not None and set(cycle) == anchors
    # A consistent extra decision is accepted.
    assert check_decision(a, b, anchors, decisions, "a1", "a3", ">") is None


def test_tie_vs_strict_defaults_to_strict_and_can_be_overridden():
    a, b = T("a1=a2 a3 a4"), T("a1 a2 a3 a4")
    confs = anchor_conflicts(a, b, ANCH)
    assert [(c.key, c.kind, c.default) for c in confs] == [("a1|a2", "tie_vs_strict", ">")]
    cons = consensus_anchor_order(a, b, ANCH, {})
    assert cons.order == T("a1 a2 a3 a4")
    cons = consensus_anchor_order(a, b, ANCH, {"a1|a2": "="})
    assert cons.order == T("a1=a2 a3 a4")


def test_strict_decision_inside_tie_group_is_cycle():
    anchors = {"a1", "a2", "a3"}
    a, b = T("a1 a2 a3"), T("a3 a2 a1")
    # a1 = a3 and a1 > a2, so a2 > a3 would put a strict edge inside a tie group.
    decisions = {"a1|a3": "=", "a1|a2": ">"}
    assert check_decision(a, b, anchors, decisions, "a2", "a3", ">") is not None
    assert check_decision(a, b, anchors, decisions, "a2", "a3", "<") is None


def test_placement_window_normal_and_flipped():
    order = T("a1 a2 a3")
    # Team A put x between a1 and a2, y between a2 and a3
    a = T("a1 x a2 y a3")
    ws = {w.pid: w for w in placement_windows("A", a, {"x", "y"}, order)}
    assert ws["x"].auto_key == 2  # gap above anchor tier 1 (a2)
    assert ws["y"].auto_key == 4
    # Consensus flipped a1/a2: x's window (below a1, above a2) is empty.
    flipped = T("a2 a1 a3")
    ws = {w.pid: w for w in placement_windows("A", a, {"x", "y"}, flipped)}
    assert ws["x"].auto_key is None
    assert (ws["x"].lo, ws["x"].hi) == (0, 4)
    assert ws["y"].auto_key == 4  # below both a1,a2 and above a3: still fine


def test_placement_tied_with_anchor():
    order = T("a1 a2")
    a = T("a1 x=a2")
    (w,) = placement_windows("A", a, {"x"}, order)
    assert w.auto_key == 3


def test_merge_chains_binary_insertion_bounds_questions():
    ta = [[f"a{i}"] for i in range(8)]
    tb = [["b0"], ["b1"]]
    truth = {"b0": 2.5, "b1": 6.5}  # b0 between a2/a3, b1 between a6/a7

    answers: dict[str, str] = {}
    asked = 0
    while True:
        merged, q, _ = merge_chains(ta, tb, answers)
        if q is None:
            break
        bq, aq = q
        asked += 1
        bv, av = truth[bq], int(aq[1:])
        r = ">" if bv < av else "<"
        answers[pair_key(bq, aq)] = r if bq < aq else {"<": ">", ">": "<"}[r]
    assert asked <= len(tb) * math.ceil(math.log2(len(ta) + 1))
    flat = [t[0] for t in merged]
    assert flat == ["a0", "a1", "a2", "b0", "a3", "a4", "a5", "a6", "b1", "a7"]


def test_merge_chains_tie_answer():
    ta, tb = [["a0"], ["a1"]], [["b0"], ["b1"]]
    # binary search for b0 asks a1 first (mid of [0,2)); answer: tied with a1
    merged, q, _ = merge_chains(ta, tb, {})
    assert q == ("b0", "a1")
    answers = {pair_key("b0", "a1"): "="}
    merged, q, _ = merge_chains(ta, tb, answers)
    assert q is None  # b1 is below b0 = a1, so it must go to the end: no question
    assert merged == [["a0"], ["a1", "b0"], ["b1"]]


def _resolve_all(assigned, a, b, decide, answer, place=lambda w: w.lo):
    decisions, placements, answers = {}, {}, {}
    for _ in range(200):
        res = compute_merge(assigned, a, b, decisions, placements, answers)
        if res.consensus.unresolved:
            c = res.consensus.unresolved[0]
            decisions[c.key] = decide(c)
        elif res.needs_placement:
            w = res.needs_placement[0]
            placements[w.pid] = place(w)
        elif res.question:
            q = res.question
            r = answer(q.b, q.a)
            answers[pair_key(q.b, q.a)] = r if q.b < q.a else {"<": ">", ">": "<", "=": "="}[r]
        else:
            return res
    raise AssertionError("did not converge")


def test_full_pipeline_interleaves_both_teams():
    assigned = {"a1": "both", "a2": "both", "x1": "A", "x2": "A", "y1": "B", "y2": "B"}
    a = T("x1 a1 x2 a2")
    b = T("a1 y1 y2 a2")
    truth = {"x1": 0, "a1": 1, "y1": 2, "x2": 3, "y2": 4, "a2": 5}
    res = _resolve_all(
        assigned, a, b,
        decide=lambda c: ">",
        answer=lambda p, q: ">" if truth[p] < truth[q] else "<",
    )
    assert res.proposal == T("x1 a1 y1 x2 y2 a2")
    assert constraint_violations(res.proposal, a, b) == []


def test_full_pipeline_with_conflict_and_displaced_project():
    assigned = {"a1": "both", "a2": "both", "x": "A", "y": "B"}
    a = T("a1 x a2 y")
    b = T("a2 a1 y")
    # Admin sides with B: a2 above a1 -> x (A: below a1, above a2) is displaced.
    res = _resolve_all(
        assigned, a, b,
        decide=lambda c: "<",  # a1 < a2
        answer=lambda p, q: ">",
        place=lambda w: w.lo + 1,  # tie with a2 tier
    )
    assert res.proposal is not None
    flat = [p for t in res.proposal for p in t]
    assert set(flat) == set(assigned)
    assert res.proposal[0] == ["a2", "x"]


def test_violations_hard_and_soft():
    a = T("a1 a2 x")
    b = T("a1 a2")
    final = T("a2 a1 x")  # reverses agreed a1>a2
    vs = constraint_violations(final, a, b)
    hard = [(v.x, v.y) for v in vs if v.severity == "hard"]
    assert hard == [("a1", "a2")]
    final = T("x a1 a2")  # reverses team-A-only orders a1>x, a2>x
    vs = constraint_violations(final, a, b)
    assert {(v.x, v.y, v.source) for v in vs} == {("a1", "x", "A"), ("a2", "x", "A")}
    assert all(v.severity == "soft" for v in vs)
