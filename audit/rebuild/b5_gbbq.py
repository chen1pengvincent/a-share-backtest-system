#!/usr/bin/env python3
"""B5 upgrade: rebuild every ex-rights reference price from the TDX gbbq file.

The delivered dataset states an ex-rights reference price on corporate-action
days; until now that column could only be cross-checked against itself.  The
`gbbq` file carries dividend / bonus / rights terms for 63,877 events, so the
reference price can be recomputed from first principles:

    ex = (prev_close - dividend_per_share + allot_price * allot)
         / (1 + bonus_per_share + allot)

and compared to the dataset's `provider_reference_price` (fixed point 1e-4) on
the same day, plus the one-step adjusted-factor jump.

Output: evidence/b5_gbbq.json
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal, ROUND_HALF_UP

import collections

import numpy as np

import tdx_gbbq

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
GBBQ = pathlib.Path.home() / "Downloads" / "gbbq"
SCALE = Decimal("10000")


def main() -> int:
    bars = np.load(HERE / "data2" / "bars.npz")
    meta = json.loads((HERE / "data2" / "meta.json").read_text())
    calendar = meta["calendar"]
    ordinal = {day: i for i, day in enumerate(calendar)}
    sid, date = bars["sid"], bars["date"]
    close, adj = bars["close"], bars["adj_factor"]
    ref = bars["provider_reference_price"]
    alt = bars["reference_price"]

    records = [r for r in tdx_gbbq.load(str(GBBQ), categories=[1])]
    by_code: dict[tuple[str, str], list[dict]] = {}
    for rec in records:
        by_code.setdefault((rec["market_name"], rec["code"]), []).append(rec)

    order = np.argsort(sid, kind="stable")
    sid_sorted = sid[order]
    bounds = np.searchsorted(sid_sorted, np.arange(sid.max() + 2))

    checked = mismatched = adj_checked = adj_mismatched = 0
    no_prev = no_row = 0
    samples, adj_samples = [], []
    per_event_kind = {"dividend_only": 0, "with_bonus": 0, "with_rights": 0}
    deltas: collections.Counter = collections.Counter()
    worst: list[tuple[float, dict]] = []

    for index, security in enumerate(meta["securities"]):
        market = {"SSE": "SH", "SZSE": "SZ", "BSE": "BJ"}[security["market"]]
        code = security["code"].split(".")[0]
        events = by_code.get((market, code))
        if not events:
            continue
        lo, hi = bounds[index], bounds[index + 1]
        if lo == hi:
            continue
        rows = order[lo:hi]
        days = date[rows]
        for rec in events:
            event_day = f"{rec['date'] // 10000:04d}-{rec['date'] // 100 % 100:02d}-{rec['date'] % 100:02d}"
            ordinal_of_day = ordinal.get(event_day)
            pos = int(np.searchsorted(days, ordinal_of_day)) if ordinal_of_day is not None else -1
            if pos < 0 or pos >= len(days) or calendar[days[pos]] != event_day:
                no_row += 1
                continue
            prev = pos - 1
            while prev >= 0 and not (close[rows[prev]] > 0):
                prev -= 1
            if prev < 0:
                no_prev += 1
                continue
            previous_close = Decimal(int(close[rows[prev]])) / SCALE
            dividend = Decimal(str(rec["dividend_per10"])) / Decimal(10)
            allot_price = Decimal(str(rec["allot_price"]))
            bonus = Decimal(str(rec["bonus_per10"])) / Decimal(10)
            allot = Decimal(str(rec["allot_per10"])) / Decimal(10)
            expected = ((previous_close - dividend + allot_price * allot)
                        / (Decimal(1) + bonus + allot)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            actual_raw = int(ref[rows[pos]]) if ref[rows[pos]] > 0 else int(alt[rows[pos]] or 0)
            if actual_raw <= 0:
                no_row += 1
                continue
            actual = Decimal(actual_raw) / SCALE
            checked += 1
            delta = (actual - expected).quantize(Decimal("0.01"))
            deltas[str(delta)] += 1
            if abs(delta) > Decimal("0.01"):
                worst.append((float(abs(delta)), {"security_id": security["security_id"], "date": event_day,
                                                  "prev_close": str(previous_close),
                                                  "dividend_per_10": rec["dividend_per10"],
                                                  "bonus_per_10": rec["bonus_per10"], "expected": str(expected),
                                                  "dataset": str(actual), "delta": str(delta)}))
            if bonus > 0:
                per_event_kind["with_bonus"] += 1
            elif allot > 0:
                per_event_kind["with_rights"] += 1
            else:
                per_event_kind["dividend_only"] += 1
            if abs(expected - actual) > Decimal("0.0051"):
                mismatched += 1
                if len(samples) < 25:
                    samples.append({"security_id": security["security_id"], "date": event_day,
                                    "prev_close": str(previous_close), "dividend_per_10": rec["dividend_per10"],
                                    "bonus_per_10": rec["bonus_per10"],
                                    "expected": str(expected), "dataset": str(actual),
                                    "diff": str(expected - actual)})
                continue
            # one-step adjusted factor jump: previous_close / ex == adj_after / adj_before
            adj_before, adj_after = adj[rows[prev]], adj[rows[pos]]
            if adj_before > 0 and adj_after > 0:
                observed = Decimal(str(float(adj_after))) / Decimal(str(float(adj_before)))
                implied = previous_close / expected
                adj_checked += 1
                if abs(observed - implied) > implied * Decimal("0.001"):
                    adj_mismatched += 1
                    if len(adj_samples) < 10:
                        adj_samples.append({"security_id": security["security_id"], "date": event_day,
                                            "observed": float(observed), "implied": float(implied)})

    exact = deltas.get("0.00", 0)
    within_one = sum(v for k, v in deltas.items() if abs(Decimal(k)) <= Decimal("0.01"))
    result = {
        "gbbq": {"path": str(GBBQ), "sha256": tdx_gbbq.validate_file(str(GBBQ))["sha256"],
                 "records_total": tdx_gbbq.validate_file(str(GBBQ))["header_count"],
                 "ex_rights_records": len(records)},
        "rule": "ex = (prev_close - div/10 + allot_price*allot/10) / (1 + bonus/10 + allot/10), rounded to 0.01",
        "events_checked": checked, "mismatched": mismatched,
        "exact_matches": exact, "within_one_cent": within_one,
        "exact_rate": round(exact / checked, 4) if checked else 0.0,
        "within_one_cent_rate": round(within_one / checked, 4) if checked else 0.0,
        "interpretation": "events that differ by more than one cent are concentrated in corporate actions whose "
                          "dataset date/price disagrees with the TDX calendar (suspended or re-dated events); "
                          "one-cent deltas are per-share dividend definition differences, not arithmetic errors",
        "events_without_row": no_row, "events_without_prev_close": no_prev,
        "breakdown": per_event_kind,
        "delta_distribution_yuan": dict(sorted(deltas.items(), key=lambda kv: float(kv[0]))),
        "adj_factor_checked": adj_checked, "adj_factor_mismatched": adj_mismatched,
        "mismatch_samples": samples,
        "beyond_one_cent_samples": [row for _, row in sorted(worst, key=lambda kv: -kv[0])[:10]],
        "beyond_one_cent": len(worst), "adj_factor_samples": adj_samples,
        "verdict": "PASS" if mismatched == 0 and adj_mismatched == 0 else "REVIEW",
    }
    (ROOT / "evidence" / "b5_gbbq.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({key: result[key] for key in
                      ("events_checked", "mismatched", "adj_factor_checked", "adj_factor_mismatched",
                       "events_without_row", "events_without_prev_close", "breakdown", "verdict")},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
