"""The missing-session gate must cover the same effective bars as indicators."""
from datetime import date, timedelta
import json
from pathlib import Path
import sys

import numpy as np
import pytest

REBUILD = Path(__file__).resolve().parents[1] / "rebuild"
sys.path.insert(0, str(REBUILD))
import indicators as I
import signals


def panel_with_pauses(total=100, *, gap=None, paused=range(20, 30)):
    calendar = [(date(2024, 1, 1) + timedelta(days=index)).isoformat() for index in range(total)]
    dates = np.array([index for index in range(total) if index != gap], dtype=np.int32)
    count = len(dates)
    arrays = {"sid": np.zeros(count, dtype=np.int32), "date": dates,
              "suspended": np.array([int(index in paused) for index in dates], dtype=np.int8),
              "st": np.zeros(count, dtype=np.int8), "delisting": np.zeros(count, dtype=np.int8),
              "circ_mv": np.full(count, 1e10), "circ_mv_unit": np.full(count, 2, dtype=np.int8)}
    securities = [{"security_id": "synthetic", "code": "600000.SH", "market": "SSE",
                   "list_date": calendar[0], "membership_status": "known"}]
    day_ptr = np.searchsorted(dates, np.arange(total + 1)).astype(np.int32)
    return I.Panel({}, calendar, securities, arrays, day_ptr, np.arange(count))


def test_window_counts_effective_bars_before_mapping_back_to_dates():
    panel = panel_with_pauses(7, gap=2, paused={3, 4})
    actual = signals._window_start(panel, window=3)
    # Hand enumerated windows: day5=[0,1,5], day6=[1,5,6].
    assert actual[panel.day_slice(5)[0]] == 0
    assert actual[panel.day_slice(6)[0]] == 1


@pytest.mark.parametrize("gap, expected_start, expected_hole, expected_hit", [
    (15, 9, True, False),    # Missing day is inside the last 80 effective bars.
    (5, 10, False, True),   # Missing day has already left the effective window.
    (None, 10, False, True),  # Known paused bars alone are not missing sessions.
])
def test_full_80_bar_funnel_checks_the_correct_missing_day_interval(gap, expected_start, expected_hole, expected_hit):
    panel = panel_with_pauses(gap=gap)
    strategy = json.loads((REBUILD / "strategy.json").read_text())
    table = {"status": np.full(panel.rows, I.STATUS_KNOWN),
             "bbi": np.full(panel.rows, 11.0), "ma60": np.full(panel.rows, 10.0),
             "j": np.full(panel.rows, -20.0), "valid_bars": np.full(panel.rows, 80)}
    funnel = signals.Funnel(panel, table, strategy)
    day = len(panel.calendar) - 1
    row = panel.day_slice(day)[0]
    actual = funnel.scan(day)
    assert funnel.window_start[row] == expected_start
    assert actual[6].tolist() == [expected_hole]
    assert actual[5].tolist() == [expected_hit]
