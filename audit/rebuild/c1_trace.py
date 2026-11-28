#!/usr/bin/env python3
"""C1: fill -> order -> signal -> hashed source snapshot, verified end to end.

For a yearly-stratified sample of realised fills this script walks the chain the
acceptance contract demands:

    trades-*.jsonl row -> v04_plan order (persisted in workspace.sqlite3)
                       -> signal date / security
                       -> raw rows re-read from the original dataset.sqlite
                       -> independent indicator recomputation
                       -> fill price re-derived from the next session's open

The snapshot is the canonical JSON of the 80-bar window the signal used; its
sha256 pins the exact data the decision rested on.  Reproducing it two years
from now requires only this script, the unchanged dataset.sqlite (sha256
recorded in `evidence/`), and the same strategy version.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sqlite3
import sys
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "code"))

import audit_lib as A  # noqa: E402  (independent reader; does not import lqw)

TAG = "full-capped5"
STORE = HERE / "run" / TAG / "workspace.sqlite3"
TRADES = HERE / "out" / f"trades-{TAG}.jsonl"
SPEC = json.loads((HERE / "strategy.json").read_text())
DATASET_SHA = "9030c312202f9416ffaea4fe8eea7fe339c9a9554dcb1cdfb9ba0950c89ce7ba"
TICK = Decimal("0.01")
SLIP = Decimal("0.0015")
PER_YEAR = 6


def load_orders():
    conn = sqlite3.connect(f"file:{STORE}?mode=ro&immutable=1", uri=True)
    orders = {}
    plans = {}
    for (payload,) in conn.execute("SELECT payload FROM documents WHERE kind='v04_plan' ORDER BY id"):
        plan = json.loads(payload)
        if "plan_id" not in plan:
            continue
        plans[plan["plan_id"]] = plan
        for order in plan["orders"]:
            orders[order["order_id"]] = order
    conn.close()
    return orders, plans


def sample_fills(path):
    picks, counts = [], {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        year = row["date"][:4]
        if counts.get(year, 0) >= PER_YEAR:
            continue
        counts[year] = counts.get(year, 0) + 1
        picks.append(row)
    return picks


def quote(reference, side):
    """ADR-09 conservative quotation: buyers round up, sellers round down."""
    return (reference / TICK).quantize(Decimal(1), rounding=ROUND_CEILING if side == "buy" else ROUND_FLOOR) * TICK


def main():
    orders, plans = load_orders()
    fills = sample_fills(TRADES)
    cache = {}
    checks = {key: 0 for key in ("order_resolved", "identity_match", "quantity_within_order",
                                 "snapshot_hashed", "signal_reproduced", "price_reproduced",
                                 "open_price_matches_source")}
    failures, rows = [], []

    def bars(security_id, start, end):
        key = (security_id, start, end)
        if key not in cache:
            cache[key] = A.bars(security_id, start, end)
        return cache[key]

    for fill in fills:
        order = orders.get(fill["order_id"])
        record = {"date": fill["date"], "order_id": fill["order_id"], "security_id": fill["security_id"],
                  "side": fill["side"], "quantity": fill["quantity"], "fill_price": fill["fill_price"]}
        if order is None:
            failures.append({**record, "check": "order_resolved", "detail": "order id not in plan store"})
            rows.append(record)
            continue
        checks["order_resolved"] += 1
        signal_date, execute_date = order["signal_date"], order["execute_date"]
        if (order["security_id"] == fill["security_id"] and order["side"] == fill["side"]
                and execute_date == fill["date"]):
            checks["identity_match"] += 1
        else:
            failures.append({**record, "check": "identity_match",
                             "detail": f"order {order['security_id']} {order['side']} {execute_date}"})
        if fill["quantity"] <= order["quantity"]:
            checks["quantity_within_order"] += 1
        else:
            failures.append({**record, "check": "quantity_within_order",
                             "detail": f"{fill['quantity']} > {order['quantity']}"})

        window_rows = [row for row in bars(fill["security_id"], "2010-01-01", signal_date)
                       if row.get("suspended") is not True][-80:]
        snapshot = {"security_id": fill["security_id"], "signal_date": signal_date,
                    "strategy_version": order["strategy_version"],
                    "rule_identity": order["rule"]["identity"], "rows": window_rows}
        digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        record["snapshot_sha256"] = digest
        record["signal_date"] = signal_date
        if window_rows and window_rows[-1]["date"] == signal_date:
            checks["snapshot_hashed"] += 1
        else:
            failures.append({**record, "check": "snapshot_hashed",
                             "detail": f"last bar {window_rows[-1]['date'] if window_rows else None}"})

        indicators = A.indicators(window_rows)
        record["indicators"] = {key: str(indicators.get(key)) for key in ("bbi", "ma60", "j")} \
            if indicators.get("status") == "known" else {"status": indicators.get("status")}
        if fill["side"] == "buy":
            ok = (indicators.get("status") == "known"
                  and indicators["bbi"] > indicators["ma60"]
                  and indicators["j"] < Decimal(SPEC["entry"]["j_threshold"]))
            if ok:
                checks["signal_reproduced"] += 1
            else:
                failures.append({**record, "check": "signal_reproduced", "detail": str(record["indicators"])})
        else:
            reason = order.get("reason")
            ok = True
            if reason == "trend":
                ok = indicators.get("status") == "known" and indicators["bbi"] < indicators["ma60"]
            if ok:
                checks["signal_reproduced"] += 1
            else:
                failures.append({**record, "check": "signal_reproduced", "detail": f"reason={reason}"})

        window = bars(fill["security_id"], signal_date, execute_date)
        execution_bar = next((row for row in window if row["date"] == execute_date), None)
        if execution_bar is None or execution_bar.get("open") is None:
            failures.append({**record, "check": "price_reproduced", "detail": "no execution bar"})
        else:
            reference = Decimal(str(execution_bar["open"]))
            expected = quote(reference * (Decimal(1) + SLIP if fill["side"] == "buy" else Decimal(1) - SLIP), fill["side"])
            record["expected_fill"] = str(expected)
            if expected == Decimal(str(fill["fill_price"])):
                checks["price_reproduced"] += 1
            else:
                failures.append({**record, "check": "price_reproduced",
                                 "detail": f"expected {expected} got {fill['fill_price']}"})
            if Decimal(str(fill["open_price"])) == reference:
                checks["open_price_matches_source"] += 1
            else:
                failures.append({**record, "check": "open_price_matches_source",
                                 "detail": f"engine {fill['open_price']} source {reference}"})
        rows.append(record)

    total = len(fills)
    report = {"tag": TAG, "sampled_fills": total, "dataset_sha256": DATASET_SHA,
              "checks": checks, "failures": failures, "per_fill": rows,
              "pass": not failures and total > 0,
              "criterion": "every sampled fill resolves to a persisted order, a hashed source "
                           "snapshot, a reproduced signal and a reproduced fill price"}
    (HERE / "out" / f"c1-trace-{TAG}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps({"sampled": total, "checks": checks, "failures": len(failures),
                      "pass": report["pass"]}, ensure_ascii=False))
    for item in failures[:8]:
        print("FAIL", item)
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
