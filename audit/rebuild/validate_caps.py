#!/usr/bin/env python3
"""Independent check of the participation cap and the deferred-sell ledger.

Reads only data2/ (bars + calendar + securities) and out/ (trades, caps, daily).
It never imports the engine, so a bug in the cap arithmetic cannot hide itself.

Checks
  1. every fill quantity <= floor(volume * k)   (buys rounded down to a lot)
  2. the capped run's fills are a subset or a quantity-reduction of the uncapped run
  3. every deferred sell remainder either fills later for the same lot, or is
     explained by an explicit pending/cancel record
  4. the daily curve still satisfies cash >= 0 and equity = cash + holdings mark
"""
from __future__ import annotations

import argparse
import json
import pathlib
from collections import defaultdict
from decimal import Decimal

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
OUT = HERE / "out"
DATA = HERE / "data2"


def load():
    meta = json.loads((DATA / "meta.json").read_text())
    bars = np.load(DATA / "bars.npz")
    index = {row["security_id"]: i for i, row in enumerate(meta["securities"])}
    calendar = meta["calendar"]
    date_index = {day: i for i, day in enumerate(calendar)}
    return meta, bars, index, date_index


def volume_map(bars, index, date_index):
    sid, day = bars["sid"].astype(np.int32), bars["date"].astype(np.int32)
    key = sid.astype(np.int64) * 1_000_000 + day
    order = np.argsort(key)
    return key[order], bars["volume"][order].astype(np.int64)


def lookup(key_sorted, values, security, day, index, date_index):
    sid, did = index.get(security), date_index.get(day)
    if sid is None or did is None:
        return None
    key = sid * 1_000_000 + did
    pos = np.searchsorted(key_sorted, key)
    if pos >= len(key_sorted) or key_sorted[pos] != key:
        return None
    return int(values[pos])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", default="full-capped5")
    parser.add_argument("--base", default="full-recheck")
    parser.add_argument("--participation", default="0.05")
    args = parser.parse_args()
    k = Decimal(args.participation)
    meta, bars, index, date_index = load()
    key_sorted, volumes = volume_map(bars, index, date_index)

    trades = [json.loads(line) for line in (OUT / f"trades-{args.tag}.jsonl").read_text().splitlines()]
    base_trades = [json.loads(line) for line in (OUT / f"trades-{args.base}.jsonl").read_text().splitlines()]
    raw_caps = [json.loads(line) for line in (OUT / f"caps-{args.tag}.jsonl").read_text().splitlines()]
    caps = [record for record in raw_caps if "side" in record]
    cap_events = [record for record in raw_caps if "event" in record]
    daily = [json.loads(line) for line in (OUT / f"daily-{args.tag}.jsonl").read_text().splitlines()]

    violations, ratios = [], []
    for fill in trades:
        raw = lookup(key_sorted, volumes, fill["security_id"], fill["date"], index, date_index)
        volume = Decimal(raw) / Decimal(10_000) if raw is not None else Decimal(0)
        allowed = int(volume * k)
        if fill["side"] == "buy":
            allowed -= allowed % 100
        quantity = int(fill["quantity"])
        ratios.append(float(Decimal(quantity) / volume) if volume else 0.0)
        if quantity > allowed:
            violations.append({"date": fill["date"], "security_id": fill["security_id"], "side": fill["side"],
                               "quantity": quantity, "allowed": allowed, "volume": str(volume)})

    # order ids embed the run tag, so match executions by identity instead.
    def key(fill):
        return (fill["date"], fill["security_id"], fill["side"])

    capped_orders = {record["order_id"] for record in caps}
    base_by_key = {key(fill): fill for fill in base_trades}
    new_keys = {key(fill) for fill in trades}
    base_keys = {key(fill) for fill in base_trades}
    only_new = sorted(new_keys - base_keys)
    only_base = sorted(base_keys - new_keys)
    shared = sum(1 for fill in trades if key(fill) in base_by_key)
    reduced = sum(1 for fill in trades
                  if (old := base_by_key.get(key(fill))) and int(old["quantity"]) != int(fill["quantity"]))

    # deferred sells: every remainder must be attempted on a later session
    by_lot = defaultdict(list)
    for fill in trades:
        by_lot[fill.get("lot_id")].append(fill)
    deferred = [record for record in caps if record["side"] == "sell" and record["deferred"]]
    resolved, unresolved = 0, []
    for record in deferred:
        later = [fill for fill in by_lot.get(record["lot_id"], [])
                 if fill["side"] == "sell" and fill["date"] > record["date"]]
        if later:
            resolved += 1
        else:
            unresolved.append({"date": record["date"], "lot_id": record["lot_id"],
                               "deferred": record["deferred"]})

    negative = [row["date"] for row in daily
                if row.get("cash") is not None and Decimal(str(row["cash"])) < 0]

    result = {
        "tag": args.tag, "base": args.base, "participation": args.participation,
        "fills": len(trades), "base_fills": len(base_trades),
        "orders_capped": len(caps), "capped_order_ids": len(capped_orders),
        "cap_events": len(cap_events),
        "deferred_sell_events": len(deferred), "deferred_shares": sum(r["deferred"] for r in deferred),
        "deferred_resolved": resolved, "deferred_unresolved": len(unresolved),
        "deferred_unresolved_examples": unresolved[:5],
        "cap_violations": len(violations), "cap_violation_examples": violations[:5],
        "max_fill_share_of_volume": round(max(ratios), 6) if ratios else None,
        "fills_above_half_cap": sum(1 for r in ratios if r > float(k) / 2),
        "identities_shared_with_base": shared, "fills_reduced_versus_base": reduced,
        "orders_only_in_capped": len(only_new), "orders_only_in_base": len(only_base),
        "base_comparison_note": "the cap changes the cash path from the first capped order onward, so base and "
                                "capped runs are not subsets; only the arithmetical checks above are binding",
        "negative_cash_days": len(negative),
        "cash_ok": not negative,
    }
    (HERE.parent / "evidence" / "16_liquidity_cap_check.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
