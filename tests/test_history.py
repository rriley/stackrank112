from stackrank.history import describe_tiers_change

T = {"a": "Alpha", "b": "Bravo", "c": "Charlie", "d": "Delta"}


def test_ranked_moved_unranked():
    assert describe_tiers_change([], [["a"]], T) == "Ranked “Alpha” at #1"
    assert describe_tiers_change([["a"]], [["a"], ["b"], ["c"]], T) == "Ranked 2 projects"
    assert describe_tiers_change([["a"], ["b"], ["c"]], [["c"], ["a"], ["b"]], T) == "Moved “Charlie” to #1"
    assert describe_tiers_change([["a"], ["b"]], [["a"]], T) == "Unranked “Bravo”"
    assert describe_tiers_change([["a"], ["b"], ["c"]], [["c"], ["a", "d"], ["b"]], T) == (
        "Ranked “Delta” at #2 (tied); Moved “Charlie” to #1"
    )


def test_ties_and_row_moves():
    assert describe_tiers_change([["a"], ["b"], ["c"]], [["a", "b"], ["c"]], T) == "Changed ties around #1"
    assert describe_tiers_change([["a"], ["b"], ["e"], ["c", "d"]], [["c", "d"], ["a"], ["b"], ["e"]], T) == (
        "Moved the 2 tied projects to #1"
    )
    assert describe_tiers_change([["a"]], [["a"]], T) == "Saved (no change)"
