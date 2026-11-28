from itertools import permutations

import pytest

from lqw.v04_ingestion import _suspension


@pytest.mark.parametrize("resume", [None, "09:30", "10:30"])
def test_full_stop_and_resumption_are_unknown_in_every_row_order(resume):
    rows = [{"suspend_type": "S", "suspend_timing": None}, {"suspend_type": "R", "suspend_timing": resume}]
    assert all(_suspension(order) == (None, True) for order in permutations(rows))


@pytest.mark.parametrize("bad", [{"suspend_type": "?"}, {"suspend_type": "S", "suspend_timing": "09:70-11:30"},
    {"suspend_type": "R", "suspend_timing": "25:30"}])
def test_prior_full_stop_cannot_hide_invalid_later_record(bad):
    rows = [{"suspend_type": "S", "suspend_timing": None}, bad]
    assert all(_suspension(order) == (None, True) for order in permutations(rows))


def test_explicit_intervals_cover_both_sessions_without_guessing_from_prices():
    records = [{"suspend_type": "S", "suspend_timing": value} for value in ["09:30-10:30", "10:30-11:30", "13:00-15:00"]]
    assert all(_suspension(order) == (True, True) for order in permutations(records))
    assert _suspension(records[:1]) == (False, True)
    assert _suspension([{"suspend_type": "S", "suspend_timing": "10:30-11:30"}]) == (False, False)
