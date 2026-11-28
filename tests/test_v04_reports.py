"""Independent arithmetic for versioned reporting, continuous months and indexes."""
from copy import deepcopy
from decimal import Decimal
import math

import pytest

from lqw.store import digest
from lqw.v04_reports import METRIC_DEFINITION_VERSION, METRIC_DEFINITIONS, metrics


DATES = ["2026-01-30", "2026-01-31", "2026-02-02", "2026-02-03"]
BASE_DATE = "2026-01-29"


def curve(values=("100", "110", "115.5", "121")):
    return [{"date": day, "equity": value} for day, value in zip(DATES, values)]


def report(curves=None, fills=None, **kwargs):
    curves = curve() if curves is None else curves
    base = {"max_drawdown": "0", "total_fees": "0", "ending_equity": curves[-1]["equity"] if curves and all(r["equity"] is not None for r in curves) else None}
    base.update(kwargs.pop("base", {}))
    return metrics(curves, fills or [], "100", base, **kwargs)


def benchmark(kind="price_index", version="price-v1", values=("100", "101", "102", "103", "104")):
    return {"kind": kind, "version": version, "source_refs": ["saved-index-original"],
        "rows": [{"date": day, "close": value} for day, value in zip([BASE_DATE, *DATES], values)]}


def sale(identity, security, pnl, day=DATES[-1], cost="100"):
    return {"order_id": identity, "lot_id": "lot-" + identity, "side": "sell", "security_id": security,
        "quantity": 100, "date": day, "buy_date": DATES[0], "notional": str(Decimal(cost) + Decimal(pnl) + 5),
        "fees": {"commission": "5"}, "cost_basis_released": cost, "realized_price_pnl": pnl}


def test_metric_definitions_are_versioned_content_addressed_and_returned_independently():
    actual = report()
    assert actual["metric_definition_version"] == METRIC_DEFINITION_VERSION
    assert actual["metric_definitions_sha256"] == digest(METRIC_DEFINITIONS)
    assert "sample_std" in actual["metric_definitions"]["sharpe"]["formula"]
    actual["metric_definitions"]["sharpe"]["formula"] = "changed by caller"
    assert report()["metric_definitions_sha256"] == digest(METRIC_DEFINITIONS)
    assert "sample_std" in report()["metric_definitions"]["sharpe"]["formula"]


def test_monthly_segments_continue_same_account_and_compound_to_full_return():
    actual = report(); parts = actual["monthly_account"]["segments"]
    assert actual["monthly_account"]["account_restarted"] is False and len(parts) == 2
    assert parts[0]["beginning_equity"] == "100" and parts[0]["ending_equity"] == "110"
    assert parts[1]["beginning_equity"] == "110" and parts[1]["ending_equity"] == "121"
    assert Decimal(parts[0]["net_return"]) == Decimal("0.1") and Decimal(parts[1]["net_return"]) == Decimal("0.1")
    assert parts[1]["baseline_date"] == "2026-01-31" and parts[1]["baseline_kind"] == "previous_observed_close"
    compounded = math.prod(1 + float(part["net_return"]) for part in parts) - 1
    assert compounded == pytest.approx(.21)
    assert all(part["scope"] == "observed_dates_in_month" and part["account_restarted"] is False for part in parts)


def test_monthly_drawdown_includes_carried_beginning_equity():
    actual = report(curve(("100", "110", "88", "99")))
    february = actual["monthly_account"]["segments"][1]
    assert Decimal(february["net_return"]) == Decimal("-0.1")
    assert Decimal(february["max_drawdown"]) == Decimal("0.2")


def test_missing_daily_mark_preserves_endpoint_return_but_not_drawdown_or_concentration():
    actual = report(curve(("100", "110", None, "121")))
    february = actual["monthly_account"]["segments"][1]
    assert actual["monthly_account"]["status"] == "partial" and february["status"] == "partial"
    assert Decimal(february["net_return"]) == Decimal("0.1")  # Only endpoints are needed for cumulative return.
    assert february["max_drawdown"] is None
    assert actual["return_concentration"]["account_daily_profit"]["status"] == "unknown"


def test_unknown_month_end_does_not_restart_next_month_from_initial_cash():
    actual = report(curve(("100", None, "115.5", "121")))
    february = actual["monthly_account"]["segments"][1]
    assert february["beginning_equity"] is None and february["net_return"] is None


def test_account_profit_concentration_uses_positive_profit_not_net_denominator():
    actual = report(curve(("150", "100", "125", "20")))
    concentration = actual["return_concentration"]["account_daily_profit"]
    assert concentration["positive_pnl_total"] == "75" and concentration["loss_pnl_total"] == "155"
    assert concentration["net_pnl_total"] == "-80"
    assert concentration["top_1_share"] == pytest.approx(2/3) and concentration["top_5_share"] == 1
    assert concentration["herfindahl"] == pytest.approx(5/9)


def test_realized_security_concentration_uses_actual_released_cost_and_nets_each_security():
    fills = [sale("a1", "A", "150"), sale("a2", "A", "-50"), sale("b", "B", "50"), sale("c", "C", "-200", cost="300")]
    actual = report(fills=fills)
    concentration = actual["return_concentration"]["realized_security_profit"]
    assert concentration["positive_pnl_total"] == "150" and concentration["net_pnl_total"] == "-50"
    assert concentration["top_1_share"] == pytest.approx(2/3)
    assert concentration["contributions"][0] == {"key": "A", "pnl": "100", "positive_profit_share": str(Decimal(100)/150)}
    assert "excluding_distributions" in concentration["basis"]


def test_missing_sale_cost_cannot_be_reconstructed_from_original_buy():
    fill = sale("bad", "A", "10"); del fill["cost_basis_released"]
    actual = report(fills=[fill])
    assert actual["realized_win_rate"] is None
    assert actual["return_concentration"]["realized_security_profit"]["status"] == "unknown"
    assert actual["monthly_account"]["segments"][1]["realized_price_pnl"] is None


def test_all_losses_have_undefined_concentration_shares_not_zero_profit_claims():
    actual = report(curve(("90", "80", "70", "60")))
    concentration = actual["return_concentration"]["account_daily_profit"]
    assert concentration["status"] == "undefined" and concentration["reason"] == "no_positive_pnl"
    assert concentration["top_1_share"] is None and concentration["positive_pnl_total"] == "0"


def test_price_and_total_return_versions_remain_separate_and_share_same_account_periods():
    price = benchmark(); total = benchmark("total_return", "total-v1", ("100", "101", "102", "103", "106"))
    actual = report(benchmarks={"CSI300": [price, total], "CSI_ALL": benchmark(version="all-price")}, benchmark_base_date=BASE_DATE)
    assert actual["benchmark_status"]["CSI300"]["status"] == "known"
    reports = actual["benchmark_comparisons"]
    assert len(reports) == 3 and {row["kind"] for row in reports[:2]} == {"price_index", "total_return"}
    assert Decimal(reports[0]["net_return"]) == Decimal("0.04") and Decimal(reports[1]["net_return"]) == Decimal("0.06")
    assert Decimal(reports[0]["excess_return"]) == Decimal("0.17") and Decimal(reports[1]["excess_return"]) == Decimal("0.15")
    assert Decimal(reports[0]["daily"][0]["return"]) == Decimal("0.01")
    assert all(row["period_count"] == 4 and row["baseline_date"] == BASE_DATE for row in reports)
    assert reports[0]["content_sha256"] != reports[1]["content_sha256"]


def test_benchmark_without_explicit_preceding_session_is_not_rebased_to_first_close():
    actual = report(benchmarks={"CSI300": benchmark()})
    comparison = actual["benchmark_comparisons"][0]
    assert comparison["reason"] == "preceding_session_baseline_not_declared"
    assert comparison["net_return"] is None and comparison["daily"] == []


@pytest.mark.parametrize("missing", [BASE_DATE, DATES[1]])
def test_benchmark_missing_any_aligned_day_does_not_forward_fill(missing):
    value = benchmark(); value["rows"] = [row for row in value["rows"] if row["date"] != missing]
    actual = report(benchmarks={"CSI300": value}, benchmark_base_date=BASE_DATE)
    result = actual["benchmark_comparisons"][0]
    assert result["reason"] == "benchmark_same_period_prices_missing" and result["missing_dates"] == [missing]
    assert result["net_return"] is None


@pytest.mark.parametrize("change", [
    lambda value: value.pop("kind"),
    lambda value: value.update(kind={"guess": "price_index"}),
    lambda value: value.update(source_refs=[]),
    lambda value: value["rows"][0].update(close="0"),
    lambda value: value["rows"].append(deepcopy(value["rows"][0])),
])
def test_incomplete_benchmark_version_is_unknown_with_reason(change):
    value = benchmark(); change(value)
    result = report(benchmarks={"CSI300": value}, benchmark_base_date=BASE_DATE)["benchmark_comparisons"][0]
    assert result["status"] == "unknown" and result["reason"] and result["net_return"] is None


def test_missing_indexes_are_distinct_missing_not_zero_returns():
    actual = report()
    assert actual["benchmark_status"]["CSI300"]["status"] == "missing"
    assert actual["benchmark_status"]["CSI_ALL"]["status"] == "missing"
    assert actual["benchmark_comparisons"] == []


def test_incomplete_account_curve_cannot_claim_excess_despite_known_benchmark():
    actual = report(curve(("100", "110", None, "121")), benchmarks={"CSI300": benchmark()}, benchmark_base_date=BASE_DATE)
    result = actual["benchmark_comparisons"][0]
    assert result["status"] == "known" and result["comparison_status"] == "unknown_account_curve"
    assert Decimal(result["net_return"]) == Decimal(".04") and result["excess_return"] is None


def test_empty_or_out_of_order_account_dates_are_not_silently_sorted():
    assert report(curves=[])["monthly_account"]["reason"] == "account_curve_missing"
    reordered = curve(); reordered[1], reordered[2] = reordered[2], reordered[1]
    assert report(curves=reordered)["monthly_account"]["reason"] == "account_dates_not_unique_in_order"


def test_one_observed_close_keeps_legacy_annualization_undefined_but_monthly_and_index_returns_known():
    actual = report(curve(("110",)), benchmarks={"CSI300": benchmark()}, benchmark_base_date=BASE_DATE)
    assert actual["annualized_return"] is None
    assert Decimal(actual["monthly_account"]["segments"][0]["net_return"]) == Decimal(".1")
    assert actual["benchmark_comparisons"][0]["comparison_status"] == "known"
    assert Decimal(actual["benchmark_comparisons"][0]["excess_return"]) == Decimal(".09")


def delay_inputs():
    plans=[{"plan_id":"p1","execute_date":"2026-10-23","orders":[{"order_id":"b","security_id":"A","side":"buy","reason":"entry","quantity":100},{"order_id":"s","security_id":"B","side":"sell","reason":"bound_exit","quantity":100}]}]
    fills=[{"order_id":"b","security_id":"A","side":"buy","date":"2026-10-23"},{"order_id":"s","security_id":"B","side":"sell","date":"2026-10-27"}]
    calendar=["2026-10-22","2026-10-23","2026-10-26","2026-10-27"]
    results=[{"event_id":"e1","execute_date":"2026-10-23","outcomes":[{"order_id":"s","status":"rejected","reason":"opening_suspended"}]},{"event_id":"e2","execute_date":"2026-10-26","outcomes":[{"order_id":"s","status":"rejected","reason":"limit_down"}]}]
    return plans,fills,calendar,results


def test_execution_delay_counts_trading_sessions_and_exact_attempts():
    from lqw.v04_reports import execution_delay_report
    plans,fills,calendar,results=delay_inputs()
    report=execution_delay_report(plans,fills,calendar,execution_results=results+[results[0]])
    assert report["status"]=="known"
    assert [row["waiting_sessions"] for row in report["fill_details"]]==[0,2]
    assert report["by_side"]["sell"]["average_waiting_sessions"]==2
    assert report["observed_failed_attempt_reason_counts"]=={"opening_suspended":1,"limit_down":1}
    assert report["profit_effect"] is None


@pytest.mark.parametrize("problem",["calendar","order","identity","early","conflict"])
def test_unknown_execution_delay_is_not_zero(problem):
    from lqw.v04_reports import execution_delay_report
    plans,fills,calendar,results=delay_inputs()
    if problem=="calendar": calendar.remove("2026-10-23")
    elif problem=="order": plans=[]
    elif problem=="identity": fills[1]["security_id"]="wrong"
    elif problem=="early": fills[1]["date"]="2026-10-22"
    else:
        changed=deepcopy(plans[0]); changed["orders"][1]["reason"]="another"; plans.append(changed)
    report=execution_delay_report(plans,fills,calendar)
    assert report["status"]=="partial_unknown" and report["fill_details"][1]["waiting_sessions"] is None
    assert report["by_side"]["sell"]["average_waiting_sessions"] is None


def test_pending_execution_wait_is_distinct_from_completed_fill():
    from lqw.v04_reports import execution_delay_report
    plans,fills,calendar,results=delay_inputs()
    report=execution_delay_report(plans,fills[:1],calendar,pending_orders=[plans[0]["orders"][1]],as_of="2026-10-26")
    assert report["by_side"]["sell"]["fill_portion_count"]==0
    assert report["pending_details"][0]["status"]=="still_pending" and report["pending_details"][0]["waiting_sessions"]==1


def test_service_replay_of_saved_steps_keeps_execution_delay_counts_exact(tmp_path):
    from lqw import v04_service as service
    from lqw.store import Store
    store=Store(tmp_path)
    data=service.Dataset(service.demo_dataset())
    strategy=service.save_strategy(store,service.templates()["momentum"])["definition"]
    study=service.templates()["study_template"]
    study.update(start_date=data.calendar[21],end_date=data.calendar[25])
    first=service.backtest(store,data,strategy,study,account_id="report-replay",initial_cash="10000")
    second=service.backtest(store,data,strategy,study,account_id="report-replay",initial_cash="10000")
    assert first["fills"] and second["fills"] == first["fills"]
    assert second["metrics"]["execution_delays"] == first["metrics"]["execution_delays"]
    assert sum(group["fill_portion_count"] for group in second["metrics"]["execution_delays"]["by_side"].values()) == len(first["fills"])
    assert second["metrics"]["execution_delays"]["status"] == "known"
