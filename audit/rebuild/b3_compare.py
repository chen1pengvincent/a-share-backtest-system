#!/usr/bin/env python3
"""Compare a JoinQuant P0 NAV export against the local engine run.

Usage: ./.venv/bin/python rebuild/b3_compare.py --jq jq_nav.csv --local daily-p0-local.jsonl --tag p0
"""
from __future__ import annotations

import argparse
import json
import pathlib

import numpy as np


def read_jq(path):
    rows = []
    text = pathlib.Path(path).read_text().splitlines()
    for line in text:
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.replace("\t", ",").split(",")]
        if len(parts) < 2:
            continue
        try:
            nav = float(parts[1])
        except ValueError:
            continue
        day = parts[0][:10]
        if len(day) == 10 and day[4] == "-":
            rows.append((day, nav))
    return rows


def read_local(path):
    rows = []
    for line in pathlib.Path(path).read_text().splitlines():
        if not line.strip():
            continue
        doc = json.loads(line)
        if doc.get("equity") is None:
            continue
        rows.append((doc["date"], float(doc["equity"])))
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--jq", required=True)
    parser.add_argument("--local", required=True)
    parser.add_argument("--tag", default="p0")
    parser.add_argument("--out", default="evidence")
    args = parser.parse_args()

    jq = read_jq(args.jq)
    local = read_local(args.local)
    lmap = dict(local)
    pairs = [(d, v, lmap[d]) for d, v in jq if d in lmap]
    if not pairs:
        raise SystemExit("no overlapping dates")

    days = [p[0] for p in pairs]
    a = np.array([p[1] for p in pairs], dtype=float)
    b = np.array([p[2] for p in pairs], dtype=float)
    rel = (a - b) / b
    jq_ret = np.diff(a) / a[:-1]
    lo_ret = np.diff(b) / b[:-1]
    first = None
    for i, (d, x, y) in enumerate(pairs):
        if abs((x - y) / y) > 0.01:
            first = (d, x, y, (x - y) / y)
            break

    report = {
        "tag": args.tag,
        "jq_rows": len(jq),
        "local_rows": len(local),
        "matched_days": len(pairs),
        "first_date": days[0],
        "last_date": days[-1],
        "jq_final": float(a[-1]),
        "local_final": float(b[-1]),
        "jq_total_return": float(a[-1] / a[0] - 1),
        "local_total_return": float(b[-1] / b[0] - 1),
        "max_abs_relative_diff": float(np.max(np.abs(rel))),
        "mean_abs_relative_diff": float(np.mean(np.abs(rel))),
        "daily_return_corr": float(np.corrcoef(jq_ret, lo_ret)[0, 1]) if len(a) > 2 else None,
        "max_abs_daily_return_gap": float(np.max(np.abs(jq_ret - lo_ret))) if len(a) > 2 else None,
        "first_divergence_over_1pct": first,
        "within_0_01pct_days": int((np.abs(rel) <= 0.0001).sum()),
        "within_1pct_days": int((np.abs(rel) <= 0.01).sum()),
        "verdict": None,
    }
    if report["max_abs_relative_diff"] <= 0.0001:
        report["verdict"] = "P0 通过：逐日净值最大差 <= 0.01%"
    elif report["max_abs_relative_diff"] <= 0.01:
        report["verdict"] = "P0 近似通过：最大差 0.01%-1%，需逐日归因"
    else:
        report["verdict"] = "P0 未通过：最大差 > 1%，存在复刻语义差异"
    out = pathlib.Path(args.out)
    out.mkdir(exist_ok=True)
    (out / ("b3_compare_%s.json" % args.tag)).write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
