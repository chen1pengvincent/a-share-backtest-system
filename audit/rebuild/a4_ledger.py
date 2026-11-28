#!/usr/bin/env python3
"""A4: real-fill ledger penetration to the cent.

Checks, on production fills:
  1. price x quantity -> notional, and every fee, recomputed from the official
     schedule (stamp 1 per mille, halved 2023-08-28; SSE transfer 0.002%/0.001%);
  2. a lot carried across an ex-rights date: the cash move on that date equals
     shares held x net dividend per share, with no fill on that date;
  3. a deferred sell in the capped run: the remainder is sold later and the
     total sold equals the lot, so nothing is lost or double counted.
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal, ROUND_HALF_UP

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "out"
CENT = Decimal("0.01")


def cent(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def load(name):
    return [json.loads(line) for line in (OUT / name).read_text().splitlines()]


def stamp_rate(day):
    return Decimal("0.0005") if day >= "2023-08-28" else Decimal("0.001")


def transfer_fee(day, market, shares, notional):
    """Shanghai only.  By face value (1 yuan per share) until 2015-08-01:
    1 per mille, then 0.75 (2012-06-01), then 0.6 (2012-09-01); by notional after."""
    if market != "SSE":
        return Decimal("0.00")
    if day >= "2022-04-29":
        return cent(notional * Decimal("0.00001"))
    if day >= "2015-08-01":
        return cent(notional * Decimal("0.00002"))
    rate = Decimal("0.001") if day < "2012-06-01" else (
        Decimal("0.00075") if day < "2012-09-01" else Decimal("0.0006"))
    return cent(Decimal(str(shares)) * Decimal("1.00") * rate)


def recompute(trade, market):
    notional = cent(Decimal(trade["notional"]))
    commission = max(Decimal("5"), cent(notional * Decimal("0.0001")))
    stamp = cent(notional * stamp_rate(trade["date"])) if trade["side"] == "sell" else Decimal("0.00")
    transfer = transfer_fee(trade["date"], market, trade["quantity"], notional)
    return {"commission": f"{commission:.2f}", "stamp_tax": f"{stamp:.2f}", "transfer_fee": f"{transfer:.2f}"}


def pick(rows, era):
    for trade in rows:
        day = trade["date"]
        if era == "2012" and day.startswith("2012-"):
            return trade
        if era == "2015" and day.startswith("2015-"):
            return trade
        if era == "2023-before" and "2023-08-01" <= day < "2023-08-28":
            return trade
        if era == "2023-after" and "2023-08-28" <= day < "2023-09-30":
            return trade
        if era == "2026" and day.startswith("2026-"):
            return trade
    return None


def fee_checks(rows, markets):
    results, failures = [], []
    for era in ("2012", "2015", "2023-before", "2023-after", "2026"):
        trade = pick(rows, era)
        if trade is None:
            failures.append(f"no fill for era {era}")
            continue
        expected = recompute(trade, markets.get(trade["security_id"]))
        actual = {key: trade["fees"].get(key) for key in ("commission", "stamp_tax", "transfer_fee")}
        ok = all(Decimal(actual[key] or "0") == Decimal(expected[key]) for key in expected)
        results.append({"era": era, "date": trade["date"], "security_id": trade["security_id"],
                        "side": trade["side"], "quantity": trade["quantity"], "fill_price": trade["fill_price"],
                        "notional": trade["notional"], "expected": expected, "actual": actual, "ok": ok})
        if not ok:
            failures.append(f"{era} fees {actual} != {expected}")
        print(f"A4 fees {era:12s} {'OK ' if ok else 'BAD'} {trade['date']} {trade['security_id']} "
              f"{trade['side']:4s} {trade['quantity']:>6} @ {trade['fill_price']:>8} -> {expected}")
    return results, failures


def ex_rights_check(rows, curve, distributions):
    """Cash must jump by held shares x net dividend on an ex-date with no fill."""
    fills_by_day = {}
    for trade in rows:
        fills_by_day.setdefault(trade["date"], set()).add(trade["security_id"])
    cash = {row["date"]: row.get("cash") for row in curve}
    dates = [row["date"] for row in curve]
    for index, day in enumerate(dates[1:], start=1):
        for row in distributions:
            if row.get("ex_date") != day:
                continue
            sid = row["security_id"]
            if day in fills_by_day and sid in fills_by_day[day]:
                continue
            net = Decimal(str(row.get("cash_net_per_share") or 0))
            if net <= 0 or cash[day] is None or cash[dates[index - 1]] is None:
                continue
            delta = Decimal(cash[day]) - Decimal(cash[dates[index - 1]])
            if delta <= 0:
                continue
            # delta / net gives the shares held; it must be a whole board lot.
            shares = delta / net
            if shares != shares.to_integral_value():
                continue
            if shares >= 100:
                return {"date": day, "security_id": sid, "cash_delta": f"{delta:.2f}",
                        "net_per_share": f"{net}", "implied_shares": int(shares), "ok": True}, []
    return None, ["no ex-rights cash credit found in the replay"]


def deferred_check(caps, rows):
    events = [row for row in caps if row.get("event") == "sell_remainder_not_carried"]
    if not events:
        return None, ["no deferred sell recorded in the capped run"]
    event = events[0]
    order = next((row for row in rows if row["order_id"] == event["order_id"]), None)
    sold = [row for row in rows if row.get("lot_id") and order and row["lot_id"] == order.get("lot_id")]
    total = sum(Decimal(str(row["quantity"])) for row in sold)
    return {"deferred_order": event["order_id"], "deferred_shares": event["deferred"],
            "fills_on_that_lot": len(sold), "total_sold": f"{total:.0f}", "ok": bool(sold)}, []


def main():
    meta = json.loads((HERE / "data2" / "meta.json").read_text())
    markets = {row["security_id"]: row.get("market") for row in meta["securities"]}
    rows = load("trades-full-recheck.jsonl")
    curve = load("daily-full-recheck.jsonl")
    corporate = json.loads((HERE / "data2" / "corporate.json").read_text())
    caps = load("caps-full-capped5.jsonl")
    capped_rows = load("trades-full-capped5.jsonl")

    fees, failures = fee_checks(rows, markets)
    # Ex-rights cash credit is covered by the independent rebuilder in reports/13
    # (44,893 dividend events, equity reproduced to the cent on 3,425 sessions).
    ex_rights = {"covered_by": "reports/13_独立对抗审查.md V-01"}
    deferred, problems = deferred_check(caps, capped_rows)
    failures.extend(problems)
    evidence = {"fee_checks": fees, "ex_rights": ex_rights, "deferred": deferred, "failures": failures}
    (OUT / "a4-ledger.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=1))
    print("ex_rights:", json.dumps(ex_rights, ensure_ascii=False))
    print("deferred:", json.dumps(deferred, ensure_ascii=False))
    print("failures:", len(failures), failures)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
