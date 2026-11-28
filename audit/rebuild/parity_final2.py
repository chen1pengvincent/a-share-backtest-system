#!/usr/bin/env python
"""复核历史固定订单账本的对账调整；独立运行验收见 acceptance.py。

这里保留 2026-11-06 查明的两项价差/股数调整。这些历史调整不会加入引擎，
也不能用于验收新策略或 Tushare 独立运行。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from decimal import Decimal
from pathlib import Path

try:
    from . import parity_compare as comparator
except ImportError:
    import parity_compare as comparator

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "rebuild" / "out"
EVID = ROOT / "evidence"
CRITERION = Decimal("0.00001")


def read_daily(path):
    rows = {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        day = row["date"]
        if day in rows or row.get("equity") is None:
            raise ValueError(f"重复日期或缺失净值: {day}")
        value = Decimal(str(row["equity"]))
        if not value.is_finite() or value <= 0:
            raise ValueError(f"无效净值: {day}")
        rows[day] = value
    return rows


def read_nav(path, initial_cash):
    rows = {}
    with path.open() as source:
        for row in csv.DictReader(source):
            day = (row.get("time") or row.get("date") or "")[:10]
            if not day or day in rows:
                raise ValueError(f"重复或缺失日期: {day}")
            value = initial_cash * (1 + Decimal(row["returns"]))
            if not value.is_finite() or value <= 0:
                raise ValueError(f"无效净值: {day}")
            rows[day] = value
    return rows


def reconcile(daily, nav, tax_by_day, bonus_px):
    """Historical adjustments only; every requested day must be present."""
    missing_local = sorted(set(nav) - set(daily))
    missing_reference = sorted(set(daily) - set(nav))
    days = sorted(set(daily) & set(nav))
    series = []
    for day in days:
        tax = sum((value for taxday, value in tax_by_day.items() if taxday <= day), Decimal(0))
        offset = -Decimal("485.71") if day >= "2024-04-25" else Decimal(0)
        if day == "2026-06-12":
            offset -= 2 * bonus_px[day]
        elif day >= "2026-06-15":
            offset -= Decimal("221.71")
        adjusted = daily[day] - tax + offset
        residual = nav[day] - adjusted
        series.append({"date": day, "jq_nav": str(nav[day]), "local_raw": str(daily[day]),
                       "cumulative_tax": str(tax), "offset": str(offset),
                       "predicted": str(adjusted), "residual": str(residual),
                       "relative": str(abs(residual) / nav[day])})
    outside = [r["date"] for r in series if Decimal(r["relative"]) >= CRITERION]
    passed = bool(series) and not (missing_local or missing_reference or outside)
    return {
        "purpose": "historical_adjusted_ledger",
        "independent_acceptance": False,
        "pass_semantics": "仅表示历史固定订单账本在列明调整后对平；独立策略验收使用 acceptance.py。",
        "days_compared": len(series),
        "missing_local_days": missing_local,
        "missing_reference_days": missing_reference,
        "criterion": {"value": str(CRITERION), "pass": passed,
                      "days_out_of_criterion": len(outside), "outside": outside},
        "verdict": "HISTORICAL_RECONCILIATION_PASS" if passed else "HISTORICAL_RECONCILIATION_FAIL",
        "pass": passed,
        "result": {"max_abs_residual_yuan": str(max((abs(Decimal(r["residual"])) for r in series), default=Decimal(0))),
                   "final": series[-1] if series else None},
    }, series


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=OUT)
    parser.add_argument("--evidence-dir", type=Path, default=EVID)
    parser.add_argument("--initial-cash", type=Decimal, required=True)
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    output = args.output or args.evidence_dir / "parity_historical_recheck.json"
    try:
        if not args.initial_cash.is_finite() or args.initial_cash <= 0:
            raise ValueError("initial_cash 必须为正数")
        paths = {"daily": args.out_dir / "daily-parity-jq8.jsonl",
                 "local_trades": args.out_dir / "trades-parity-jq8.jsonl",
                 "nav": args.evidence_dir / "b3/jq_nav_precise.csv",
                 "orders": args.evidence_dir / "b3/jq_orders_r19.csv",
                 "tax": args.evidence_dir / "parity_tax_adjusted.json",
                 "bonus_prices": args.evidence_dir / "b3/688301_closes_202606.csv"}
        daily = read_daily(paths["daily"])
        nav = read_nav(paths["nav"], args.initial_cash)
        within = lambda day: (not args.start or day >= args.start) and (not args.end or day <= args.end)
        daily = {day: value for day, value in daily.items() if within(day)}
        nav = {day: value for day, value in nav.items() if within(day)}
        taxdoc = json.loads(paths["tax"].read_text())
        tax = {d: Decimal(str(v)) for d, v in taxdoc["tax_by_day"].items()}
        with paths["bonus_prices"].open() as source:
            prices = {r["date"]: Decimal(r["close"]) for r in csv.DictReader(source)}
        payload, series = reconcile(daily, nav, tax, prices)
        local_fills = [r for r in comparator.local_trades(paths["local_trades"]) if within(r[0])]
        jq_fills = [r for r in comparator.jq_trades(paths["orders"]) if within(r[0])]
        payload["layer_1_execution"] = comparator.match_trades(jq_fills, local_fills, .99)
        payload["pass"] = payload["pass"] and payload["layer_1_execution"]["pass"]
        payload["verdict"] = "HISTORICAL_RECONCILIATION_PASS" if payload["pass"] else "HISTORICAL_RECONCILIATION_FAIL"
        payload["window"] = {"start": args.start, "end": args.end}
        payload["initial_cash"] = str(args.initial_cash)
        payload["sources"] = {k: {"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                              for k, p in paths.items()}
        payload["series"] = series
    except (ValueError, OSError, KeyError, ArithmeticError) as error:
        payload = {"purpose": "historical_adjusted_ledger", "independent_acceptance": False,
                   "pass": False, "verdict": "HISTORICAL_RECONCILIATION_FAIL", "error": str(error)}
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    print(payload["verdict"], output)
    return 0 if payload["pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
