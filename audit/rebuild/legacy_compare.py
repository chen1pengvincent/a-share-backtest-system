#!/usr/bin/env python3
"""Day-by-day comparison of the rebuilt engine against the delivered engine.

The delivered engine's own ledger is the oracle: for the longest session
(957 sessions from 2012-01-04) it recorded every fill, cash balance and equity
mark.  Running the rebuild with the *legacy* parameters (cash 1,000,000, KDJ
window_restart_50 is not needed because the signal is identical) must reproduce
that ledger trade for trade, cent for cent, until the legacy run froze.

The legacy run becomes unexplainable on 2012-04-24: its valuation turns
`unknown` and stays unknown for 863 of 957 sessions because corporate action
processing blocked the account.  That is a defect of the delivered engine, not
of the rebuild, so the comparison window stops at the last fully known session.
Everything after that date is compared only as a count of legacy fills.

Output: evidence/15_legacy_equivalence.json
"""
from __future__ import annotations

import json
import pathlib
import sys
from decimal import Decimal

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

LEGACY = HERE / "ref" / "legacy_run_a5a9d8a3.json"
TAG = "legacy-window"


def money(value):
    return None if value is None else Decimal(str(value)).quantize(Decimal("0.01"))


def main():
    legacy = json.loads(LEGACY.read_text())
    daily = [json.loads(line) for line in (HERE / "out" / f"daily-{TAG}.jsonl").read_text().splitlines()]
    trades = [json.loads(line) for line in (HERE / "out" / f"trades-{TAG}.jsonl").read_text().splitlines()]
    summary = json.loads((HERE / "out" / f"summary-{TAG}.json").read_text())

    legacy_marks = {row["date"]: row["valuation"] for row in legacy if row.get("valuation")}
    known_dates = [date for date, mark in legacy_marks.items() if mark.get("equity") is not None]
    first_unknown = min((date for date, mark in legacy_marks.items() if mark.get("equity") is None), default=None)
    window = [date for date in sorted(known_dates)]
    mine = {row["date"]: row for row in daily}
    compared = [date for date in window if date in mine]

    equity_diff = []
    cash_diff = []
    for date in compared:
        old, new = legacy_marks[date], mine[date]
        if money(old.get("equity")) != money(new.get("equity")):
            equity_diff.append({"date": date, "legacy": str(old.get("equity")), "rebuild": new.get("equity")})
        if money(old.get("cash")) != money(new.get("cash")):
            cash_diff.append({"date": date, "legacy": str(old.get("cash")), "rebuild": new.get("cash")})

    legacy_fills = [fill for row in legacy for fill in row["fills"]
                    if row["date"] <= compared[-1]]
    key = lambda fill: (fill["date"], fill["security_id"], fill["side"])
    old_fills = {key(fill): fill for fill in legacy_fills}
    new_fills = {key(fill): fill for fill in trades}
    only_old = sorted(set(old_fills) - set(new_fills))
    only_new = sorted(set(new_fills) - set(old_fills))
    field_diff = []
    for identity in sorted(set(old_fills) & set(new_fills)):
        old, new = old_fills[identity], new_fills[identity]
        for field in ("quantity", "fill_price", "notional", "open_price"):
            old_value, new_value = old.get(field), new.get(field)
            if field != "quantity":
                old_value, new_value = money(old_value), money(new_value)
            if str(old_value) != str(new_value):
                field_diff.append({"fill": identity, "field": field,
                                   "legacy": old.get(field), "rebuild": new.get(field)})
        old_fees, new_fees = old.get("fees", {}), new.get("fees", {})
        for name in ("commission", "stamp_tax", "transfer_fee"):
            if money(old_fees.get(name)) != money(new_fees.get(name)):
                field_diff.append({"fill": identity, "field": "fees." + name,
                                   "legacy": old_fees.get(name), "rebuild": new_fees.get(name)})

    after = [fill for row in legacy for fill in row["fills"] if first_unknown and row["date"] > first_unknown]
    result = {
        "generated_at": summary.get("generated_at"),
        "legacy_session": "v04-backtest-session-a5a9d8a3 (longest of 6 recorded runs)",
        "parameters": {"initial_cash": "1000000", "kdj_mode": summary.get("kdj_mode"),
                       "spec": "delivered BBI strategy, strict B, 15bps slippage, 5bps? see strategy.json"},
        "window": {"first": compared[0], "last": compared[-1], "sessions": len(compared),
                   "legacy_first_unknown_equity": first_unknown},
        "fills": {"legacy_in_window": len(old_fills), "rebuild_in_window": len(new_fills),
                  "matched": len(set(old_fills) & set(new_fills)),
                  "only_legacy": [list(item) for item in only_old][:20],
                  "only_rebuild": [list(item) for item in only_new][:20],
                  "field_differences": len(field_diff), "field_difference_examples": field_diff[:10]},
        "equity": {"days_compared": len(compared), "differences": len(equity_diff),
                   "examples": equity_diff[:10]},
        "cash": {"days_compared": len(compared), "differences": len(cash_diff),
                 "examples": cash_diff[:10]},
        "after_window": {"legacy_fills_after_freeze": len(after),
                         "reason_not_compared": "legacy valuation unknown from 2012-04-24 (corporate block); "
                                                "the rebuild deliberately books corporate actions instead "
                                                "and therefore diverges by specification (ADR-06)"},
        "rebuild_elapsed_seconds": summary.get("elapsed_seconds"),
    }
    path = ROOT / "evidence" / "15_legacy_equivalence.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({key: result[key] for key in ("window", "fills", "equity", "cash", "after_window")},
                     ensure_ascii=False, indent=1))
    print("wrote", path)


if __name__ == "__main__":
    main()
