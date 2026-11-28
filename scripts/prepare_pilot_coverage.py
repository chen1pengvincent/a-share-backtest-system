"""Independent raw-date/value checks. Does not import the accounting engine."""
from collections import Counter, defaultdict
from datetime import date, timedelta, datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "evidence/real-pilot-20261011"


def dates(first, last):
    day, end = date.fromisoformat(first), date.fromisoformat(last)
    while day <= end:
        yield day
        day += timedelta(days=1)


def main():
    plan_path = OUTPUT / "research-plan-v1.json"
    assert hashlib.sha256(plan_path.read_bytes()).hexdigest() == "a21b498d730f3cf8644216acb70c24c9ee2ed60d9fa5cafa265fc155a9cdf033"
    tables = defaultdict(list)
    receipts = []
    for path in sorted((OUTPUT / "tushare-journal").glob("attempt-*.json")):
        attempt = json.loads(path.read_text())
        response_path = path.with_name(path.name.replace("attempt-", "outcome-"))
        result = json.loads(response_path.read_text())["result"]
        assert result["accepted"] is True
        tables[attempt["request"]["api"]].extend(result["rows"])
        receipts.append({"request": attempt["ordinal"], "request_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                         "outcome_sha256": hashlib.sha256(response_path.read_bytes()).hexdigest()})
    # Candidate transcription of the archived official holiday notices. This
    # separately computed check is not itself an approved calendar evidence pack.
    holidays = [
        ("2025-01-01", "2025-01-01"), ("2025-01-28", "2025-02-04"),
        ("2025-04-04", "2025-04-06"), ("2025-05-01", "2025-05-05"),
        ("2025-05-31", "2025-06-02"), ("2025-10-01", "2025-10-08")]
    excluded = {day for first, last in holidays for day in dates(first, last)}
    expected = {day.strftime("%Y%m%d") for day in dates("2024-11-01", "2025-12-31")
                if day.weekday() < 5 and day not in excluded}
    comparisons = {}
    for exchange in ("SSE", "SZSE"):
        actual_rows = [row for row in tables["trade_cal"] if row["exchange"] == exchange]
        actual = {row["cal_date"] for row in actual_rows if row["is_open"] == 1}
        comparisons["trade_cal_" + exchange] = {
            "natural_date_rows": len(actual_rows), "open_dates": len(actual),
            "missing": sorted(expected - actual), "extra": sorted(actual - expected),
            "duplicate_natural_dates": [day for day, n in Counter(row["cal_date"] for row in actual_rows).items() if n != 1]}
    for api in ("daily", "adj_factor", "stk_limit", "index_daily"):
        rows = tables[api]; actual = {row["trade_date"] for row in rows}
        comparisons[api] = {"rows": len(rows), "dates": len(actual), "missing": sorted(expected - actual),
                            "extra": sorted(actual - expected),
                            "duplicate_dates": [day for day, n in Counter(row["trade_date"] for row in rows).items() if n != 1]}
    ohlc_conflicts = []
    for row in tables["daily"]:
        o, h, l, c = (Decimal(str(row[key])) for key in ("open", "high", "low", "close"))
        if not (Decimal(0) < l <= min(o, c) <= max(o, c) <= h):
            ohlc_conflicts.append(row)
    dividend_candidates = [row for row in tables["dividend"] if "20241101" <= str(row.get("ex_date") or "") <= "20251231"]
    source_refs = ["public-sources/szse-calendar-2024.html", "public-sources/szse-calendar-2025.html",
                   "public-sources/sse-calendar-2025.html", "public-sources-supplement/sse-calendar-2024.html",
                   "public-sources-supplement/szse-rules-2023-formal.pdf"]
    output = {"schema_version": "lqw-independent-pilot-coverage-v1", "checked_at": datetime.now(timezone.utc).isoformat(),
        "classification": "candidate_source_crosscheck_not_acceptance", "strategy_returns_computed": False,
        "accounting_reconciled": False, "human_review_created": False, "rows_deleted": 0, "intersection_used": False,
        "raw_rows": {key: len(value) for key, value in sorted(tables.items())}, "source_receipts": receipts,
        "calendar_transcription": {"source_refs": source_refs, "holidays": holidays,
            "week_rule_locator": "深交所正式2023规则物理第5页2.3.1",
            "temporary_market_closure_review_complete": False, "human_approved": False},
        "calendar_candidate_dates": sorted(expected), "warmup_dates": sum(day < "20250101" for day in expected),
        "evaluation_dates": sum(day >= "20250101" for day in expected), "comparisons": comparisons,
        "ohlc_conflicts": ohlc_conflicts, "dividend_candidates": dividend_candidates,
        "namechange_rows": tables["namechange"], "empty_suspension_receipts_prove_no_events": False,
        "price_units": {"price": "人民币元", "vendor_volume": "手", "candidate_shares_multiplier": "100",
                        "vendor_amount": "千元", "candidate_currency_multiplier": "1000",
                        "source_ref": "public-sources/tushare-daily-contract.html", "human_approved": False},
        "remaining": ["历史原值和修订版本/公开时点", "逐日身份和开盘可交易状态", "普通客户现金可用时点",
                      "完整规则版本与适用范围", "六类来源事实人工审查"]}
    with (OUTPUT / "independent-raw-coverage.json").open("x") as handle:
        json.dump(output, handle, ensure_ascii=False, indent=2)
    print(json.dumps({"raw_rows": output["raw_rows"], "warmup_dates": output["warmup_dates"],
                      "evaluation_dates": output["evaluation_dates"], "comparisons": comparisons,
                      "ohlc_conflicts": len(ohlc_conflicts), "dividend_candidates": len(dividend_candidates)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
