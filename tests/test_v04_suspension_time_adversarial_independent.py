"""Independent boundary attacks for real single-hour suspension originals."""
from copy import deepcopy
from itertools import permutations

import pytest

from lqw.v04_ingestion import _suspension


def row(kind, timing):
    return {"suspend_type": kind, "suspend_timing": timing}


@pytest.mark.parametrize("timing,expected", [
    ("9:29-9:30", (False, False)),
    ("9:30-9:31", (False, True)),
    ("9:31-9:32", (False, False)),
    ("9:31-10:00", (False, False)),
    ("9:30-11:30,13:00-15:00", (True, True)),
    ("9:30-10:00,10:00-11:30,13:00-15:00", (True, True)),
    ("9:30-11:29,13:00-15:00", (False, True)),
    ("9:31-11:30,13:00-15:00", (False, False)),
    ("9:30-11:30,13:01-15:00", (False, True)),
    ("9:30-11:30,13:00-14:59", (False, True)),
    ("0:00-23:59", (True, True)),
    ("09:30 — 10:00；10:00至11:30、13:00~15:00", (True, True)),
])
def test_real_clock_order_and_session_coverage(timing, expected):
    assert _suspension([row("S", timing)]) == expected


@pytest.mark.parametrize("timing,expected", [
    ("9:29", (False, False)), ("9:30", (False, False)),
    ("9:31", (False, True)), ("10:00", (False, True)),
    ("0:00", (False, False)), ("23:59", (False, True)),
])
def test_resumption_minutes_not_lexical_order(timing, expected):
    assert _suspension([row("R", timing)]) == expected


@pytest.mark.parametrize("bad", [
    "24:00", "99:00", "9:60", "9:99", "-1:00", "9:3", "009:30",
    "９:30", "9:３０", "٩:30", "9：30", "9:30x", "9:30:60", " 9:30", "9:30 ",
])
def test_bad_resumption_clocks_are_unknown(bad):
    assert _suspension([row("R", bad)]) == (None, True)


@pytest.mark.parametrize("bad", [
    "24:00-24:01", "9:30-99:00", "9:60-10:00", "9:3-10:00",
    "009:30-10:00", "９:30-10:00", "9:３０-10:00", "9:30-10:0",
    "10:00-9:30", "13:00-9:30", "9:30-9:30", "9:30-10:00,11:10-11:10",
    "9:30-10:00 garbage", "9:30-10:00,13:00-24:00", "9:30-10:00,?",
    "9:30-10:00\x00", "9:30", "9:30-", " ",
])
def test_bad_or_partly_bad_interval_never_becomes_tradeable(bad):
    assert _suspension([row("S", bad)]) == (None, True)


@pytest.mark.parametrize("kind", ["S", "R"])
@pytest.mark.parametrize("bad", [False, True, 0, 1, 0.0, [], {}, ["9:30"]])
def test_falsey_or_container_values_cannot_impersonate_empty_timing(kind, bad):
    actual = [row(kind, bad)]
    before = deepcopy(actual)
    assert _suspension(actual) == (None, True)
    assert actual == before


@pytest.mark.parametrize("empty", [None, ""])
def test_empty_timing_contract_and_mixed_full_stop_are_unchanged(empty):
    assert _suspension([row("S", empty)]) == (True, True)
    assert _suspension([row("R", empty)]) == (False, False)
    assert all(_suspension(x) == (None, True)
               for x in permutations([row("S", empty), row("R", "9:30")]))


def test_format_changes_and_row_order_cannot_change_equivalent_sessions_or_input():
    intervals = ["9:30-10:00", "10:00-11:30", "13:00-15:00"]
    original = [row("S", x) for x in intervals]
    before = deepcopy(original)
    for order in permutations(original):
        assert _suspension(order) == (True, True)
        padded = [row("S", x["suspend_timing"].replace("9:30", "09:30")) for x in order]
        assert _suspension(padded) == (True, True)
    assert original == before


@pytest.mark.parametrize("resume,timing,opening", [
    (True, "9:31-9:41", False),
    (False, "9:35-9:45,9:47-9:57", False),
    (True, "9:30-9:40", True),
    (True, "9:31-9:41,9:42-9:52", False),
    (True, "9:30-9:40,9:40-9:50", True),
    (False, "9:32-9:42,9:44-9:54", False),
    (False, "9:30-9:40,9:41-9:51", True),
    (False, "9:34-9:44", False),
])
def test_shapes_observed_in_fourteen_real_originals(resume, timing, opening):
    records = ([row("R", None)] if resume else []) + [row("S", timing)]
    before = deepcopy(records)
    assert all(_suspension(order) == (False, opening) for order in permutations(records))
    assert records == before
