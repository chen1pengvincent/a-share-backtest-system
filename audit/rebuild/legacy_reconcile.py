#!/usr/bin/env python3
"""Two-part reconciliation of the rebuild against the delivered 2012 ledger.

Part A — policy reproduction.  The rebuild is run against a pristine copy of
the delivered engine (`ref/lqw-v1`, extracted from the import commit) with the
delivered exit policy and the delivered tick rounding.  That run must reproduce
the recorded 957-session ledger trade for trade and cent for cent: it proves the
reimplementation carries the delivered semantics, and that any later difference
comes from a declared policy change rather than drift.

Part B — current policy.  With ADR-09 (U-04 conservative quotation, U-05 frozen
close exits) the delivered ledger can no longer match exactly.  Every difference
must still be attributable: a price may move exactly one tick in the conservative
direction, a buy may shrink (cash_policy=shrink_before_publish at a higher
price), and a sell may shrink by the same cascade.  Cash and equity are then
reconciled day by day against the accumulated explained deltas.

Output: evidence/15_legacy_equivalence.json
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal, ROUND_HALF_UP

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
CENT = Decimal("0.01")
TICK = Decimal("0.01")
ORACLE = HERE / "ref" / "legacy_run_a5a9d8a3.json"


def money(value):
    return Decimal(str(value if value is not None else "0")).quantize(CENT, rounding=ROUND_HALF_UP)


def load(tag):
    daily = [json.loads(line) for line in (HERE / "out" / f"daily-{tag}.jsonl").read_text().splitlines()]
    trades = [json.loads(line) for line in (HERE / "out" / f"trades-{tag}.jsonl").read_text().splitlines()]
    summary = json.loads((HERE / "out" / f"summary-{tag}.json").read_text())
    return {row["date"]: row for row in daily}, trades, summary


def cash_flow(fill):
    sign = -1 if fill["side"] == "buy" else 1
    fees = money(fill["fees"]["commission"]) + money(fill["fees"].get("stamp_tax")) + money(fill["fees"].get("transfer_fee"))
    return sign * money(fill["notional"]) - fees


def fee_check(fill):
    n, qty = money(fill["notional"]), Decimal(int(fill["quantity"]))
    if n != (money(fill["fill_price"]) * qty).quantize(CENT, rounding=ROUND_HALF_UP):
        return "notional != price*quantity"
    if money(fill["fees"]["commission"]) != max((n * Decimal("0.0001")).quantize(CENT, rounding=ROUND_HALF_UP), Decimal("5.00")):
        return "commission does not follow notional"
    stamp = (n * Decimal("0.001")).quantize(CENT, rounding=ROUND_HALF_UP) if fill["side"] == "sell" else Decimal("0.00")
    if money(fill["fees"].get("stamp_tax")) != stamp:
        return "stamp does not follow notional"
    transfer = Decimal("0.00")
    if fill["security_id"].startswith("VENDOR_IDENTITY_SSE_"):
        rate = Decimal("0.001") if fill["date"] < "2012-06-01" else Decimal("0.00075")
        transfer = (qty * Decimal("1.00") * rate).quantize(CENT, rounding=ROUND_HALF_UP)
    if money(fill["fees"].get("transfer_fee")) != transfer:
        return "transfer fee does not follow the face-value basis"
    return None


def _closes(dates, securities):
    """Close per (date, security) for the reconciliation window."""
    import numpy as np
    import engine as E

    panel = E.I.load()
    index = {day: ordinal for ordinal, day in enumerate(panel.calendar)}
    wanted_dates = np.array(sorted({index[day] for day in dates if day in index}), dtype=np.int64)
    arrays = panel.arrays
    mask = np.isin(arrays["date"], wanted_dates)
    out = {}
    for row in np.nonzero(mask)[0]:
        sid = panel.securities[int(arrays["sid"][row])]["security_id"]
        if sid not in securities:
            continue
        close = arrays["close"][row]
        if close > 0:
            out[(panel.calendar[int(arrays["date"][row])], sid)] = Decimal(int(close)) / Decimal(10000)
    return out


def main():
    legacy = json.loads(ORACLE.read_text())
    marks = {row["date"]: row["valuation"] for row in legacy if row.get("valuation")}
    known = sorted(date for date, mark in marks.items() if mark.get("equity") is not None)
    first_unknown = min((date for date, mark in marks.items() if mark.get("equity") is None), default=None)
    # ---- Part A: reproduction under the delivered policy -------------------
    daily_v1, trades_v1, summary_v1 = load("legacy-v1")
    window = [date for date in known if date in daily_v1]
    old = {(f["date"], f["security_id"], f["side"]): f
           for row in legacy for f in row["fills"] if row["date"] <= window[-1]}
    new_v1 = {(f["date"], f["security_id"], f["side"]): f for f in trades_v1}
    identical = []
    for identity in set(old) & set(new_v1):
        a, b = old[identity], new_v1[identity]
        same = (int(a["quantity"]) == int(b["quantity"])
                and all(money(a[field]) == money(b[field]) for field in ("fill_price", "notional", "open_price"))
                and all(money(a["fees"].get(name)) == money(b["fees"].get(name))
                        for name in ("commission", "stamp_tax", "transfer_fee")))
        if same:
            identical.append(identity)
    v1_bad_days = [date for date in window
                   if money(marks[date]["equity"]) != money(daily_v1[date].get("equity"))
                   or money(marks[date]["cash"]) != money(daily_v1[date]["cash"])]
    part_a = {
        "run": "tag legacy-v1 (LQW_SOURCE=ref/lqw-v1, exit_policy=legacy, cash=1,000,000)",
        "fills_matched": len(set(old) & set(new_v1)), "fills_identical": len(identical),
        "only_legacy": [list(item) for item in sorted(set(old) - set(new_v1))][:10],
        "only_rebuild": [list(item) for item in sorted(set(new_v1) - set(old))][:10],
        "days_compared": len(window), "days_with_any_difference": len(v1_bad_days),
        "verdict": "PASS" if len(identical) == len(old) and not v1_bad_days and set(old) == set(new_v1) else "FAIL",
    }

    # ---- Part B: current policy reconciliation -----------------------------
    daily_cur, trades_cur, summary_cur = load("legacy-window")
    window_cur = [date for date in known if date in daily_cur]
    new_cur = {(f["date"], f["security_id"], f["side"]): f for f in trades_cur}
    explained, unexplained = [], []
    per_day, moved, shrunk, cascade, fee_ok = {}, 0, 0, 0, 0
    for identity in sorted(set(old) & set(new_cur)):
        a, b = old[identity], new_cur[identity]
        issue = fee_check(b)
        kinds = []
        p0, p1 = money(a["fill_price"]), money(b["fill_price"])
        q0, q1 = Decimal(int(a["quantity"])), Decimal(int(b["quantity"]))
        if issue:
            unexplained.append({"fill": list(identity), "issues": [issue]})
            continue
        fee_ok += 1
        if p1 != p0:
            delta = p1 - p0
            if abs(delta) == TICK and (delta > 0 if a["side"] == "buy" else delta < 0):
                kinds.append("price_tick_conservative")
                moved += 1
            else:
                issue = f"price {p0}->{p1} not one conservative tick"
        if q1 != q0:
            shrink = q0 - q1
            if q1 % 100 == 0 and shrink > 0 and shrink % 100 == 0:
                kinds.append("quantity_cascade")
                if a["side"] == "buy":
                    shrunk += 1
                else:
                    cascade += 1
            else:
                issue = f"quantity {q0}->{q1} unexplained"
        delta_cash = cash_flow(b) - cash_flow(a)
        record = {"fill": list(identity), "price": [str(p0), str(p1)], "quantity": [str(q0), str(q1)],
                  "cash_delta": str(delta_cash), "kinds": kinds}
        if issue:
            unexplained.append({**record, "issues": [issue]})
        else:
            explained.append(record)
            per_day[a["date"]] = per_day.get(a["date"], Decimal("0")) + delta_cash

    closes = _closes(window_cur, {identity[1] for identity in new_cur})
    holdings_old, holdings_new = {}, {}
    by_date = {}
    for identity in new_cur:
        by_date.setdefault(identity[0], []).append(identity)
    running = Decimal("0")
    last_close = {}
    cash_bad, equity_bad = [], []
    for date in window_cur:
        for identity in by_date.get(date, []):
            a, b = old[identity], new_cur[identity]
            sign = 1 if a["side"] == "buy" else -1
            holdings_old[a["security_id"]] = holdings_old.get(a["security_id"], 0) + sign * int(a["quantity"])
            holdings_new[b["security_id"]] = holdings_new.get(b["security_id"], 0) + sign * int(b["quantity"])
        for sid in set(holdings_new) | set(holdings_old):
            price = closes.get((date, sid))
            if price is not None:
                last_close[sid] = price
        running_hold = sum((Decimal(holdings_new.get(sid, 0) - holdings_old.get(sid, 0)) * last_close.get(sid, Decimal("0"))
                            for sid in set(holdings_new) | set(holdings_old)), Decimal("0"))
        running += per_day.get(date, Decimal("0"))
        if money(marks[date]["cash"]) + running != money(daily_cur[date]["cash"]):
            cash_bad.append({"date": date, "legacy_plus_explained": str(money(marks[date]["cash"]) + running),
                             "rebuild": daily_cur[date]["cash"]})
        if money(marks[date]["equity"]) + running + running_hold != money(daily_cur[date].get("equity")):
            equity_bad.append({"date": date,
                               "legacy_plus_explained": str(money(marks[date]["equity"]) + running + running_hold),
                               "rebuild": daily_cur[date].get("equity")})
    part_b = {
        "run": "tag legacy-window (current policy: ADR-09 U-04 + U-05)",
        "fills_matched": len(set(old) & set(new_cur)), "fills_reconciled": len(explained),
        "prices_moved_one_tick": moved, "buys_shrunk": shrunk, "sells_followed_shrink": cascade,
        "ledger_arithmetic_ok": fee_ok, "unexplained": unexplained[:10],
        "days_compared": len(window_cur),
        "cash_reconciled_days": len(window_cur) - len(cash_bad), "cash_unexplained": cash_bad[:6],
        "equity_reconciled_days": len(window_cur) - len(equity_bad), "equity_unexplained": equity_bad[:6],
        "verdict": "PASS" if not unexplained and not cash_bad and not equity_bad else "FAIL",
    }

    result = {
        "oracle": "v04-backtest-session-a5a9d8a3 (longest of 6 delivered runs), recorded before ADR-09",
        "window": {"first": window[0], "last": window[-1], "sessions": len(window),
                   "legacy_first_unknown_equity": first_unknown},
        "delivered_policy_reproduction": part_a,
        "current_policy_reconciliation": part_b,
        "after_window": {"legacy_fills_after_freeze": sum(1 for row in legacy for f in row["fills"]
                                                          if first_unknown and row["date"] > first_unknown),
                         "reason": "legacy valuation unknown from 2012-04-24 (corporate block); the rebuild books "
                                   "corporate actions by specification (ADR-06)"},
        "current_run": {"tag": "legacy-window", "elapsed_seconds": summary_cur.get("elapsed_seconds"),
                        "exit_policy": summary_cur.get("exit_policy")},
        "verdict": "PASS" if part_a["verdict"] == "PASS" and part_b["verdict"] == "PASS" else "FAIL",
    }
    path = ROOT / "evidence" / "15_legacy_equivalence.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({"part_a": {k: part_a[k] for k in ("fills_matched", "fills_identical", "days_with_any_difference", "verdict")},
                      "part_b": {k: part_b[k] for k in ("fills_reconciled", "prices_moved_one_tick", "buys_shrunk",
                                                        "sells_followed_shrink", "cash_reconciled_days",
                                                        "equity_reconciled_days", "verdict")},
                      "verdict": result["verdict"]}, ensure_ascii=False, indent=1))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
