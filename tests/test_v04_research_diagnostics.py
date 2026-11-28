from datetime import date, timedelta

import pytest

from lqw.store import Store
from lqw.v04_research import date_block_uncertainty, diagnostics
from lqw.v04_service import research_attempts


def days(count):
    return [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(count)]


def test_constant_daily_ic_has_exact_interval_and_stock_count_is_not_date_count():
    calendar = days(30)
    rows = [{"date": day, "security_id": str(sid), "factor_status": "known", "factor_value": str(sid),
        "label_status": "mature", "label_value": str(sid)} for day in calendar for sid in range(5)]
    one = diagnostics(rows, date_order=calendar, label_horizon=1)
    expanded = rows + [{**row, "security_id": row["security_id"] + "extra"} for row in rows]
    two = diagnostics(expanded, date_order=calendar, label_horizon=1)
    for result in (one, two):
        assert result["date_dependence"]["valid_dates"] == 30
        assert result["date_dependence"]["status"] == "estimated"
        assert result["date_dependence"]["interval"] == pytest.approx({"lower": 1.0, "upper": 1.0})
        assert result["independent_sample_count"] is None
        assert result["date_dependence"]["independent_samples_claimed"] is False
    assert one["date_dependence"]["selected_dates"] == two["date_dependence"]["selected_dates"]
    assert one["date_dependence"]["block_length_sessions"] == two["date_dependence"]["block_length_sessions"]


def test_gaps_break_segments_and_interval_does_not_claim_all_date_mean():
    calendar = days(61)
    daily = [{"date": day, "rank_ic": None if i == 30 else (1.0 if i < 30 else -1.0)} for i, day in enumerate(calendar)]
    result = date_block_uncertainty(daily, date_order=calendar, label_horizon=1)
    assert result["segment_lengths"] == [30, 30]
    assert result["selected_dates"] == calendar[:30]  # fixed earliest tie policy
    assert result["mean_on_selected_dates"] == 1
    assert result["interval"] == {"lower": 1.0, "upper": 1.0}
    assert result["target"] == "mean_daily_rank_ic_on_longest_contiguous_valid_segment"
    assert result["excluded_dates"] == calendar[30:]


def test_overlap_sets_block_floor_and_short_sample_has_no_interval():
    calendar = days(40)
    daily = [{"date": day, "rank_ic": (-1.0 if i % 2 else 1.0)} for i, day in enumerate(calendar)]
    result = date_block_uncertainty(daily, date_order=calendar, label_horizon=12)
    assert result["block_length_sessions"] == 12
    assert result["minimum_dates"] == 60
    assert result["interval"] is None and result["status"] == "insufficient_dates"
    assert date_block_uncertainty(daily, label_horizon=1)["status"] == "missing_dependence_inputs"


def test_date_bootstrap_is_reproducible_for_nonconstant_series():
    calendar = days(50)
    daily = [{"date": day, "rank_ic": (i % 7 - 3) / 4} for i, day in enumerate(calendar)]
    one = date_block_uncertainty(daily, date_order=calendar, label_horizon=3)
    two = date_block_uncertainty(daily, date_order=calendar, label_horizon=3)
    assert one == two and one["status"] == "estimated"
    assert -0.75 <= one["interval"]["lower"] < one["interval"]["upper"] <= 0.75


def test_attempt_counts_include_failures_cancellations_and_exclude_only_valid_retries(tmp_path):
    store = Store(tmp_path)
    payload = {"type": "factor", "factor": {"kind": "field", "field": "close"}, "study": {"question": "question"}}
    first = store.enqueue("v04_research", payload)
    store.update_task(first["id"], status="failed")
    retry = store.enqueue("v04_research", {**payload, "root_task_id": first["id"], "technical_retry_of": first["id"]})
    other = store.enqueue("v04_research", {**payload, "factor": {"kind": "field", "field": "open"}})
    store.update_task(other["id"], status="cancelled")
    fake = store.enqueue("v04_research", {**payload, "root_task_id": first["id"], "technical_retry_of": first["id"], "initial_cash": "99"})
    store.enqueue("v04_research", {**payload, "replay_of": "saved-run", "offline_only": True})
    result = research_attempts(store, current_task_id=retry["id"])
    assert result["technical_task_count"] == 5
    assert result["logical_run_count"] == 4
    assert result["search_attempt_count"] == result["same_question_attempt_count"] == 3
    assert result["technical_retry_count"] == 1
    assert result["offline_reproduction_count"] == 1
    assert result["invalid_retry_links"] == [fake["id"]]
    assert {task["status"] for row in result["attempts"] for task in row["technical_runs"]} >= {"failed", "cancelled"}


def test_attempt_counts_do_not_use_recent_500_task_ui_window(tmp_path):
    store = Store(tmp_path)
    for index in range(505):
        store.enqueue("v04_research", {"type": "factor", "study": {"question": f"q{index}"}})
    assert len(store.tasks()) == 500
    result = research_attempts(store)
    assert result["search_attempt_count"] == result["technical_task_count"] == 505
