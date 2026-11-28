#!/usr/bin/env python3
"""Signal-funnel equivalence: vectorised scan vs the reference evaluator.

The reference path is the code the delivered engine actually ran:
`lqw.v04_strategy.evaluate_strategy` on a real `Dataset` built from the same
rows, for one whole session. It returns per-security `universe_results`
(eligible / excluded / unknown with reasons), the hit list and its order.

What is compared, per session:

* every security's universe status (eligible / excluded / unknown)
* every security's hit flag (BBI > MA60 and J < -13)
* the ordered candidate list (market cap desc, security id asc)

Output: evidence/14_signal_equivalence.json
"""
from __future__ import annotations

import json
import pathlib
import sys
import time
from decimal import Decimal

import numpy as np

import os
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SOURCE = pathlib.Path(os.environ.get("ASHARE_SOURCE_ROOT", str(ROOT.parent)))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SOURCE))

import indicators as I  # noqa: E402
import signals as S  # noqa: E402
from lqw.v04_inputs import Dataset  # noqa: E402
from lqw.v04_strategy import evaluate_strategy, normalize_strategy  # noqa: E402

SCALE = 10_000
STRING_UNITS = ["wan_yuan", "yi_yuan", "yuan", None]


def _dec(value):
    """Fixed point -> decimal string; missing prices stay None, never a fake zero."""
    return None if int(value) <= 0 else str(Decimal(int(value)).scaleb(-4))


def build_dataset(panel, day_ordinal, strategy):
    """A real Dataset holding exactly the rows the reference context needs."""
    day = panel.calendar[day_ordinal]
    rows = panel.day_slice(day_ordinal)
    ordinals = panel.arrays["sid"][rows].astype(np.int32)
    window = 80 if strategy["kind"] == "bbi_pullback" else strategy["entry"]["window"] + 1
    bars = []
    sid_of_row, date_of_row = panel.arrays["sid"], panel.arrays["date"]
    starts = np.searchsorted(sid_of_row, np.arange(len(panel.securities) + 1))
    present = set(int(o) for o in ordinals)
    for ordinal in present:
        lo, hi = starts[ordinal], starts[ordinal + 1]
        index = np.nonzero(panel.arrays["suspended"][lo:hi] != 1)[0]
        if not len(index):
            # IPO/relisting day with no earlier effective bar: keep that one row
            # so the reference sees the same `current` the funnel sees.
            offset = np.searchsorted(date_of_row[lo:hi], day_ordinal)
            if offset < hi - lo and date_of_row[lo + offset] == day_ordinal:
                row_id = lo + offset
                bars.append(_bar(panel, ordinal, row_id))
            continue
        upto = np.searchsorted(index, np.searchsorted(date_of_row[lo:hi], day_ordinal))
        index = index[:upto]
        if not len(index):
            continue
        first = max(0, len(index) - window)
        begin = index[first]
        for offset in range(begin, hi - lo):
            row_id = lo + offset
            if date_of_row[row_id] > day_ordinal:
                break
            bars.append({
                "security_id": panel.securities[ordinal]["security_id"],
                "date": panel.calendar[int(date_of_row[row_id])],
                "open": _dec(panel.arrays["open"][row_id]), "high": _dec(panel.arrays["high"][row_id]),
                "low": _dec(panel.arrays["low"][row_id]), "close": _dec(panel.arrays["close"][row_id]),
                "volume": "0", "amount": "0",
                "adj_factor": repr(float(panel.arrays["adj_factor"][row_id])),
                "circ_mv": None if np.isnan(panel.arrays["circ_mv"][row_id]) else repr(float(panel.arrays["circ_mv"][row_id])),
                "circ_mv_unit": STRING_UNITS[panel.arrays["circ_mv_unit"][row_id]],
                "suspended": None if panel.arrays["suspended"][row_id] == -1 else bool(panel.arrays["suspended"][row_id]),
                "st": None if panel.arrays["st"][row_id] == -1 else bool(panel.arrays["st"][row_id]),
                "delisting": None if panel.arrays["delisting"][row_id] == -1 else bool(panel.arrays["delisting"][row_id]),
                "revision": "original",
            })
    securities = []
    for ordinal in present:
        row = panel.securities[ordinal]
        securities.append({key: row.get(key) for key in
                           ("security_id", "market", "board", "list_date", "delist_date", "membership_status")}
                          | {"membership_intervals": row.get("membership_intervals") or []})
    return Dataset({"evidence_kind": "latest_series", "calendar": panel.calendar,
                    "securities": securities, "bars": bars}), day


def _bar(panel, ordinal, row_id):
    return {
        "security_id": panel.securities[ordinal]["security_id"],
        "date": panel.calendar[int(panel.arrays["date"][row_id])],
        "open": _dec(panel.arrays["open"][row_id]), "high": _dec(panel.arrays["high"][row_id]),
        "low": _dec(panel.arrays["low"][row_id]), "close": _dec(panel.arrays["close"][row_id]),
        "volume": "0", "amount": "0",
        "adj_factor": repr(float(panel.arrays["adj_factor"][row_id])),
        "circ_mv": None if np.isnan(panel.arrays["circ_mv"][row_id]) else repr(float(panel.arrays["circ_mv"][row_id])),
        "circ_mv_unit": STRING_UNITS[panel.arrays["circ_mv_unit"][row_id]],
        "suspended": None if panel.arrays["suspended"][row_id] == -1 else bool(panel.arrays["suspended"][row_id]),
        "st": None if panel.arrays["st"][row_id] == -1 else bool(panel.arrays["st"][row_id]),
        "delisting": None if panel.arrays["delisting"][row_id] == -1 else bool(panel.arrays["delisting"][row_id]),
        "revision": "original",
    }


def compare(panel, funnel, strategy, day_ordinal, spec):
    dataset, day = build_dataset(panel, day_ordinal, strategy)
    context = dataset.context(day, history_window=80 if strategy["kind"] == "bbi_pullback" else 80)
    reference = evaluate_strategy(spec, context)
    ref_status = {row["security_id"]: row["status"] for row in reference["universe_results"]}
    ref_hits = {row["security_id"] for row in reference["base_hits"]}
    ref_order = [row["security_id"] for row in reference["base_hits"]]

    mine, trace = funnel.candidates(day_ordinal)
    my_hits = {row["security_id"] for row in mine}
    my_order = [row["security_id"] for row in mine]

    # Per-security universe status from the vectorised scan.
    rows, ordinals, eligible, known, missing, hits, holes, states, cap_float = funnel.scan(day_ordinal)
    status = {}
    for index, row_id in enumerate(rows):
        sid = panel.securities[int(ordinals[index])]["security_id"]
        if not eligible[index]:
            status[sid] = "excluded" if states[index] == -1 else "unknown"
        elif holes[index] or missing[index]:
            status[sid] = "unknown"
        elif not known[index]:
            status[sid] = "excluded"
        else:
            status[sid] = "hit" if hits[index] else "not_hit"
    common = set(status) & set(ref_status)
    status_mismatch = [{"security_id": sid, "mine": status[sid], "reference": ref_status[sid]}
                       for sid in sorted(common) if status[sid] != ref_status[sid]]
    hit_mismatch = sorted(my_hits ^ ref_hits)
    order_mismatch = [] if my_order == ref_order else [{"mine": my_order[:20], "reference": ref_order[:20]}]
    return {
        "date": day, "securities": len(common), "reference_hits": len(ref_hits), "mine_hits": len(my_hits),
        "status_mismatch": len(status_mismatch), "status_mismatch_examples": status_mismatch[:10],
        "hit_mismatch": len(hit_mismatch), "hit_mismatch_examples": hit_mismatch[:10],
        "order_mismatch": order_mismatch, "trace": trace,
    }


def main():
    started = time.time()
    panel = I.load()
    table = I.compute(panel, "full")
    spec = normalize_strategy(json.loads((ROOT / "rebuild" / "strategy.json").read_text()))
    funnel = S.Funnel(panel, table, spec)
    results = []
    for day in ("2015-06-15", "2021-11-01", "2026-09-24"):
        ordinal = panel.calendar.index(day)
        outcome = compare(panel, funnel, spec, ordinal, spec)
        results.append(outcome)
        print(day, "hits", outcome["mine_hits"], "mismatch", outcome["hit_mismatch"],
              "status", outcome["status_mismatch"], "order", bool(outcome["order_mismatch"]), flush=True)
    payload = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
               "reference": "lqw.v04_strategy.evaluate_strategy on a real Dataset",
               "sessions": results, "elapsed_seconds": round(time.time() - started, 1)}
    (ROOT / "evidence" / "14_signal_equivalence.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1))
    print("wrote evidence/14_signal_equivalence.json")


if __name__ == "__main__":
    main()
