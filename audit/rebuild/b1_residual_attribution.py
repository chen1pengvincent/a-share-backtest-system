"""Attribution of the residual B1 signal mismatches (round 2).

Splits every flag mismatch into non-exclusive causes that can be checked from
the delivered dataset itself:

* ``corporate_action_in_window`` - the 80-bar signal window ending at the
  mismatch contains an adjustment-factor step (ex-rights / ex-dividend).
* ``threshold_margin``          - the decision sits within 1.0 J point of the
  -13 entry threshold, or within 0.5% of the BBI/MA60 crossover.
* ``neither``                   - unexplained by the two rules above.

It also compares the *shape* of the two price series: for each mismatching
code the report records the jq-close / dataset-close ratio at the sampled
jq_prices dates, so a reader can see whether the ratio is constant (pure
anchor) or steps at ex-dates (different adjustment methodology).
"""
from __future__ import annotations

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "joinquant"))
import b_compare as bc  # noqa: E402

OUT = Path("evidence/b1_residual_attribution.json")
J_THRESHOLD = -13.0
WINDOW = 80


def bar_arrays() -> tuple[dict, dict, list]:
    bars = np.load("rebuild/data2/bars.npz")
    meta = json.loads(Path("rebuild/data2/meta.json").read_text())
    calendar = meta["calendar"]
    sid_index = {s["security_id"]: k for k, s in enumerate(meta["securities"])}
    code_to_sid = {s["code"]: s["security_id"] for s in meta["securities"]}
    per_code = {}
    sid, date, adj = bars["sid"], bars["date"], bars["adj_factor"]
    for code, security in code_to_sid.items():
        k = sid_index[security]
        mask = sid == k
        idx = np.where(mask)[0]
        order = np.argsort(date[idx], kind="stable")
        dates = [calendar[int(x)] for x in date[idx][order]]
        adjv = adj[idx][order]
        per_code[code] = {"date": dates, "pos": {d: i for i, d in enumerate(dates)}, "adj": adjv}
    return per_code, code_to_sid, calendar


def main() -> int:
    directory = Path(sys.argv[1])
    signals = list(csv.DictReader((directory / "jq_signals.csv").open()))
    prices = list(csv.DictReader((directory / "jq_prices.csv").open()))
    meta = json.loads((directory / "jq_meta.json").read_text())
    start, end = meta["start"], meta["end"]

    codes = sorted({row["code"] for row in signals})
    panel = bc.Panel()
    local = bc.local_reference(panel, codes, start, end)
    per_code, _, _ = bar_arrays()

    mismatches = []
    for row in signals:
        ref = local.get((row["date"], row["code"]))
        if ref is None or not ref["clean"]:
            continue
        buy_jq, exit_jq = int(row["buy_flag"]), int(row["trend_exit_flag"])
        buy_local = int(ref["bbi"] > ref["ma60"] and ref["j"] < J_THRESHOLD)
        exit_local = int(ref["bbi"] < ref["ma60"])
        if buy_jq == buy_local and exit_jq == exit_local:
            continue

        code, day = row["code"], row["date"]
        series = per_code[code]
        pos = series["pos"][day]
        lo = max(0, pos - WINDOW + 1)
        window_adj = series["adj"][lo:pos + 1]
        steps = int(np.sum(np.abs(np.diff(window_adj)) > 1e-9))

        jq_j, local_j = float(row["j"]), ref["j"]
        j_near = min(abs(jq_j - J_THRESHOLD), abs(local_j - J_THRESHOLD)) <= 1.0
        cross_gap = abs(ref["bbi"] - ref["ma60"]) / max(abs(ref["ma60"]), 1e-12)
        cross_near = cross_gap <= 0.005

        causes = []
        if steps:
            causes.append("corporate_action_in_window")
        if j_near or cross_near:
            causes.append("threshold_margin")
        if not causes:
            causes.append("neither")

        mismatches.append({
            "date": day, "code": code,
            "jq": {"buy": buy_jq, "exit": exit_jq, "j": jq_j},
            "local": {"buy": buy_local, "exit": exit_local, "j": local_j},
            "delta_j": round(local_j - jq_j, 6),
            "adj_steps_in_window": steps,
            "cross_gap_relative": round(cross_gap, 8),
            "causes": causes,
        })

    by_cause = defaultdict(int)
    for item in mismatches:
        for cause in item["causes"]:
            by_cause[cause] += 1
    unexplained = [m for m in mismatches if m["causes"] == ["neither"]]

    ratio_trace = defaultdict(list)
    checked_price = 0
    for row in prices:
        ref = local.get((row["date"], row["code"]))
        if ref is None or not ref["clean"]:
            continue
        checked_price += 1
        jq_close = float(row["close"])
        raw = jq_close * ref["anchor"] / ref["adj"]
        ratio_trace[row["code"]].append({
            "date": row["date"],
            "jq_over_dataset": round(raw / ref["close"], 6),
        })

    report = {
        "source": str(directory),
        "window": [start, end],
        "signal_mismatches": len(mismatches),
        "checked_rows": sum(1 for _ in signals),
        "cause_counts": dict(by_cause),
        "unexplained_count": len(unexplained),
        "unexplained": unexplained[:50],
        "mismatches_by_code": {c: sum(1 for m in mismatches if m["code"] == c)
                               for c in {m["code"] for m in mismatches}},
        "price_rows_checked": checked_price,
        "price_ratio_trace": {c: v for c, v in ratio_trace.items()
                              if any(m["code"] == c for m in mismatches)},
        "verdict": ("残留差异全部落在'窗口内含除权事件'或'阈值边界'两类可检查情形"
                    if not unexplained else "存在无法归因的残留差异"),
        "mismatches": mismatches,
    }
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print("mismatches", len(mismatches))
    print("causes", dict(by_cause))
    print("unexplained", len(unexplained))
    for m in unexplained[:5]:
        print("  ", m["date"], m["code"], m["delta_j"], m["cross_gap_relative"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
