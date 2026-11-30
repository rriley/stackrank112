import math

import pytest

from stackrank.merge import (
    anchor_conflicts,
    check_decision,
    competition_ranks,
    compute_merge,
    consensus_anchor_order,
    constraint_violations,
    default_layout,
    layout_keys,
    mixed_gaps,
    pair_key,
    placement_flags,
    placement_windows,
    validate_layout,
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


def test_layout_keys():
    order = T("a1 a2")
    assert layout_keys(T("x a1 y=a2 z"), order) == {"x": 0, "y": 3, "z": 4}


def test_default_layout_interleaves_by_relative_position():
    assigned = {"a1": "both", "a2": "both", "x1": "A", "x2": "A", "y1": "B", "y2": "B"}
    a = T("a1 x1 x2 a2")  # x1 at 1/3, x2 at 2/3 of A's list
    b = T("a1 y1 a2 y2")  # y1 at 1/3 -> ties with x1 on score, A goes first; y2 below a2
    order = consensus_anchor_order(a, b, {"a1", "a2"}, {}).order
    ws = placement_windows("A", a, {"x1", "x2"}, order) + placement_windows("B", b, {"y1", "y2"}, order)
    tiers, unplaced = default_layout(a, b, ws, order)
    assert tiers == T("a1 x1 y1 x2 a2 y2") and unplaced == []
    assert [m.pids for m in mixed_gaps(tiers, order, assigned)] == [["x1", "y1", "x2"]]


def test_default_layout_puts_displaced_in_tray():
    assigned = {"a1": "both", "a2": "both", "x": "A", "y": "B"}
    a, b = T("a1 x a2"), T("a2 a1 y")
    res = compute_merge(assigned, a, b, {"a1|a2": "<"})  # admin sides with B: a2 above a1
    assert res.unplaced == ["x"]
    assert res.board == T("a2 a1 y")
    assert res.proposal is None and res.stage == "place"


def test_validate_layout():
    order = T("a1 a2")
    pids = {"a1", "a2", "x"}
    assert validate_layout([["a1"], ["x", "a2"]], [], order, pids) == (T("a1 x=a2"), [])
    assert validate_layout([["a1"], ["a2"]], ["x"], order, pids)[1] == ["x"]
    for tiers, unplaced in (
        ([["a2"], ["a1"], ["x"]], []),  # anchors reordered
        ([["a1", "a2"], ["x"]], []),  # anchors merged into one tier
        ([["a1"], ["a2"]], []),  # x missing
        ([["a1"], ["a2"], ["x"]], ["x"]),  # x twice
        ([["a1"]], ["a2", "x"]),  # anchor in tray
    ):
        with pytest.raises(ValueError):
            validate_layout(tiers, unplaced, order, pids)


def test_placement_flags_range_and_team_order():
    a = T("a1 x1 x2 a2")
    order = T("a1 a2")
    ws = placement_windows("A", a, {"x1", "x2"}, order)
    assert placement_flags(T("a1 x1 x2 a2"), ws, a, [], order) == []
    flags = placement_flags(T("x2 a1 x1 a2"), ws, a, [], order)
    kinds = sorted((f.kind, f.x, f.y) for f in flags)
    assert kinds == [("order", "x1", "x2"), ("range", "x2", None)]


def test_saved_layout_kept_until_basis_changes():
    assigned = {"a1": "both", "a2": "both", "x": "A", "y": "B"}
    a, b = T("a1 x a2"), T("a1 y a2")
    res = compute_merge(assigned, a, b, {})
    custom = {"tiers": T("a1 y x a2"), "unplaced": [], "basis": res.basis}
    res2 = compute_merge(assigned, a, b, {}, custom)
    assert res2.board == T("a1 y x a2") and not res2.layout_reset
    assert res2.proposal == T("a1 y x a2")
    # Team B re-ranks: the saved layout no longer applies and is reset.
    res3 = compute_merge(assigned, a, T("a1 a2 y"), {}, custom)
    assert res3.layout_reset and res3.board == T("a1 x a2 y")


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
