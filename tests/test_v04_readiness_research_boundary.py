from types import SimpleNamespace

import pytest

from scripts.v04_readiness_research import bounded_calendar_days


def data(calendar):
    return SimpleNamespace(calendar=calendar, data={"calendar_coverage": {
        "start_date": "2011-12-01", "end_date": "2012-01-10", "source_refs": ["calendar-original"]}})


def test_holiday_boundaries_keep_research_first_day_and_preceding_history_separate():
    value = data(["2011-12-28", "2011-12-29", "2011-12-30", "2012-01-04", "2012-01-05", "2012-01-06", "2012-01-09"])
    assert bounded_calendar_days(value, {"start_date": "2012-01-01", "end_date": "2012-01-08"}, history_window=4) == ["2012-01-04", "2012-01-05", "2012-01-06"]


@pytest.mark.parametrize("problem", ["missing_calendar_proof", "missing_warmup", "missing_next_execution"])
def test_incomplete_calendar_cannot_be_repaired_by_moving_study_boundary(problem):
    value = data(["2011-12-28", "2011-12-29", "2011-12-30", "2012-01-04", "2012-01-05", "2012-01-06", "2012-01-09"])
    if problem == "missing_calendar_proof":
        value.data["calendar_coverage"]["source_refs"] = []
    elif problem == "missing_warmup":
        value.calendar = value.calendar[2:]
    else:
        value.calendar.pop()
    with pytest.raises(ValueError):
        bounded_calendar_days(value, {"start_date": "2012-01-01", "end_date": "2012-01-08"}, history_window=4)
