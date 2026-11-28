"""A1 on the full run: the invariant suite, not just the synthetic windows.

`a2_mutations.invariants()` already guards the six synthetic scenarios and two
short windows.  This script applies the same family of checks to the whole
2012-01-04..2026-09-30 run (3,581 sessions, 8,774 fills), which is where a
one-in-a-thousand bookkeeping slip would actually hide:

  cash      cash never negative
  identity  equity == cash + holdings_value + receivables, to the cent
  t+1       every sold lot was bought on an earlier session
  suspend   no fill on a bar flagged suspended
  limit-up  no buy whose fill day opened at the limit up price
  limit-dn  no sell whose fill day opened at the limit down price
  lots      daily position count <= strategy max_positions
  buys/day  entries per session <= max_buy_securities
  board-lot buys are whole lots

Output: evidence/a1_full_run.json
"""
from __future__ import annotations

import json
import os
import pathlib
from collections import Counter, defaultdict
from decimal import Decimal

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = HERE / "data2"
TAG = os.environ.get("A1_TAG", "full-capped5")
EVIDENCE = ROOT / "evidence" / os.environ.get("A1_OUT", "a1_full_run.json")


def load_panel():
    bars = np.load(DATA / "bars.npz")
    meta = json.loads((DATA / "meta.json").read_text())
    sid = np.asarray(bars["sid"], dtype=np.int64)
    day = np.asarray(bars["date"], dtype=np.int64)
    order = np.lexsort((day, sid))
    sid, day = sid[order], day[order]
    arrays = {name: np.asarray(bars[name])[order] for name in
              ("open", "close", "limit_up", "limit_down", "suspended")}
    return meta, sid, day, arrays


def row_for(meta_index, sid, day, ordinal, day_ordinal):
    """binary search inside the security's contiguous block"""
    lo, hi = meta_index[ordinal]
    pos = np.searchsorted(day[lo:hi], day_ordinal)
    if pos >= hi - lo or day[lo + pos] != day_ordinal:
        return None
    return lo + pos


def main():
    meta, sid, day, arrays = load_panel()
    calendar = meta["calendar"]
    day_index = {value: i for i, value in enumerate(calendar)}
    ordinal_of = {security["security_id"]: i for i, security in enumerate(meta["securities"])}

    # contiguous block per security in the lexsorted arrays
    block = {}
    boundaries = np.flatnonzero(np.diff(sid)) + 1
    starts = np.concatenate([[0], boundaries])
    ends = np.concatenate([boundaries, [len(sid)]])
    for start, end in zip(starts, ends):
        block[int(sid[start])] = (int(start), int(end))

    daily = [json.loads(line) for line in (HERE / "out" / f"daily-{TAG}.jsonl").open()]
    trades = [json.loads(line) for line in (HERE / "out" / f"trades-{TAG}.jsonl").open()]

    failures = defaultdict(list)

    # cash / identity / position limits -------------------------------------------------
    for row in daily:
        cash = Decimal(row["cash"])
        if cash < 0:
            failures["cash"].append({"date": row["date"], "cash": str(cash)})
        if row["equity"] is not None:
            total = (Decimal(row["cash"]) + Decimal(row["holdings_value"])
                     + Decimal(row["receivables"]))
            if total != Decimal(row["equity"]):
                failures["identity"].append({"date": row["date"], "expected": str(total),
                                             "recorded": str(row["equity"])})

    positions = [len(row["position_weights"] or {}) for row in daily]
    for row, count in zip(daily, positions):
        if count > 10:
            failures["positions"].append({"date": row["date"], "positions": count})

    per_day = Counter(fill["date"] for fill in trades if fill["side"] == "buy")
    for day_value, count in per_day.items():
        if count > 5:
            failures["buys_per_day"].append({"date": day_value, "buys": count})

    # per-fill checks -------------------------------------------------------------------
    summary = json.loads((HERE / "out" / f"summary-{TAG}.json").read_text())
    bonus_pool = defaultdict(list)  # security -> [[ex_date, shares left]]
    for event in summary.get("corporate_events", []):
        for bonus in event.get("bonus") or []:
            bonus_pool[bonus["security_id"]].append([event["date"], int(bonus["shares"])])
    corporate_lots = 0

    buy_date_of_lot = {}
    for fill in trades:
        if fill["side"] == "buy":
            buy_date_of_lot[fill["lot_id"]] = fill["date"]
    for fill in trades:
        ordinal = ordinal_of.get(fill["security_id"])
        if ordinal is None:
            failures["unknown_security"].append(fill["order_id"])
            continue
        if fill["server_day"] if "server_day" in fill else False:
            pass
        pos = row_for(block, sid, day, ordinal, day_index[fill["date"]])
        if pos is None:
            failures["missing_bar"].append({"date": fill["date"], "security_id": fill["security_id"]})
            continue
        if int(arrays["suspended"][pos]) == 1:
            failures["suspend"].append({"date": fill["date"], "security_id": fill["security_id"],
                                        "side": fill["side"]})
        opening = Decimal(int(arrays["open"][pos])).scaleb(-4)
        limit_up = int(arrays["limit_up"][pos])
        limit_down = int(arrays["limit_down"][pos])
        if fill["side"] == "buy":
            if limit_up > 0 and opening == Decimal(limit_up).scaleb(-4):
                failures["limit_up_buy"].append({"date": fill["date"], "security_id": fill["security_id"]})
            rule = fill.get("execution_rule") or {}
            minimum = int(rule.get("buy_min") or 100)
            step = int(rule.get("buy_step") or 100)
            quantity = int(fill["quantity"])
            if quantity < minimum or (quantity - minimum) % step:
                failures["board_lot"].append({"date": fill["date"], "quantity": quantity,
                                              "buy_min": minimum, "buy_step": step})
        else:
            if limit_down > 0 and opening == Decimal(limit_down).scaleb(-4):
                failures["limit_down_sell"].append({"date": fill["date"], "security_id": fill["security_id"]})
            bought = buy_date_of_lot.get(fill["lot_id"])
            if bought is None:
                # bonus shares arrive as their own lot; its clock starts on the ex-date
                remaining, earliest = int(fill["quantity"]), None
                for entry in bonus_pool.get(fill["security_id"], []):
                    if entry[0] >= fill["date"] or entry[1] <= 0:
                        continue
                    take = min(remaining, entry[1])
                    if take:
                        entry[1] -= take
                        earliest = earliest or entry[0]
                        remaining -= take
                    if remaining == 0:
                        break
                if remaining:
                    failures["sell_without_lot"].append(fill["order_id"])
                    continue
                bought = earliest
                corporate_lots += 1
            if day_index[bought] >= day_index[fill["date"]]:
                failures["t_plus_one"].append({"lot_id": fill["lot_id"], "bought": bought,
                                               "sold": fill["date"]})

    checks = ["cash", "identity", "t_plus_one", "suspend", "limit_up_buy", "limit_down_sell",
              "positions", "buys_per_day", "board_lot", "unknown_security", "missing_bar",
              "sell_without_lot"]
    report = {
        "definitions": {
            "board_lot": "quantity >= rule.buy_min and (quantity - buy_min) % buy_step == 0 "
                         "(SSE/SZSE main board buy_min=100, buy_step=100; STAR 688xxx buy_min=200, buy_step=1)",
            "positions": "distinct securities in position_weights <= strategy max_positions (10)",
            "t_plus_one": "sell session index > lot start session; a bonus lot starts on its ex-date",
            "corporate_lots": "sell lots absent from the buy tape are matched against the bonus pool of "
                              "the same security, consumed earliest-first",
            "limit_up_buy": "fill day opened exactly at limit_up (a buy there is impossible)",
            "limit_down_sell": "fill day opened exactly at limit_down",
        },
        "tag": TAG,
        "sessions": len(daily),
        "fills": len(trades),
        "unique_lots_bought": len(buy_date_of_lot),
        "corporate_lots_sold": corporate_lots,
        "checks": {name: {"violations": len(failures[name]), "examples": failures[name][:5]}
                   for name in checks},
        "pass": all(not failures[name] for name in checks),
    }
    EVIDENCE.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps({name: len(failures[name]) for name in checks}, ensure_ascii=False))
    print("pass:", report["pass"])


if __name__ == "__main__":
    main()
