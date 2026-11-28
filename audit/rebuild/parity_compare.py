"""Parity comparator: local engine vs JoinQuant reference run.

Reads:
  * evidence/b3/jq_nav_<short>.csv      (JoinQuant daily NAV, cumulative returns)
  * evidence/b3/jq_orders_<short>.csv  (JoinQuant order log)
  * rebuild/out/daily-<tag>.jsonl      (local daily ledger)
  * rebuild/out/trades-<tag>.jsonl     (local fills)

Produces evidence/parity_<tag>.json with:
  nav    daily relative differences, max and the first breach of the criterion
  trades set-level matching (date, code, side, quantity) and the match rate
  selftest  two injected defects that the comparator must flag
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "rebuild" / "out"
EVID = ROOT / "evidence"


def _f(value: str) -> float:
    return float(value)


def jq_nav(path: Path, initial_cash: float) -> dict[str, float]:
    """Convert cumulative returns using the explicitly supplied opening capital."""
    if not math.isfinite(initial_cash) or initial_cash <= 0:
        raise ValueError("initial_cash must be positive and finite")
    nav = {}
    for row in csv.DictReader(path.read_text().splitlines()):
        day = row["time"][:10]
        if day in nav:
            raise ValueError(f"duplicate NAV date: {day}")
        nav[day] = initial_cash * (1.0 + float(row["returns"]))
    return nav


def local_nav(path: Path) -> dict[str, float]:
    nav = {}
    for line in path.read_text().splitlines():
        row = json.loads(line)
        if row["date"] in nav:
            raise ValueError(f"duplicate NAV date: {row['date']}")
        if row.get("equity") is None:
            raise ValueError(f"missing equity: {row['date']}")
        nav[row["date"]] = float(row["equity"])
    return nav


def _code(security_id: str) -> str:
    parts = security_id.split("_")
    return parts[3] if len(parts) >= 4 and parts[2] in {"SH", "SZ", "BJ"} else security_id


def jq_trades(path: Path) -> list[tuple]:
    text = path.read_text().strip().splitlines()
    header = text[0].split(",")
    idx = {name: header.index(name) for name in ("action", "filled", "match_time", "security", "status")}
    out = []
    for line in text[1:]:
        parts = line.split(",")
        if len(parts) < len(header):
            continue
        if parts[idx["status"]] != "done":
            continue
        filled = int(float(parts[idx["filled"]] or 0))
        if not filled:
            continue
        day = parts[idx["match_time"]][:10]
        code = parts[idx["security"]].split(".")[0]
        side = "buy" if parts[idx["action"]] == "open" else "sell"
        out.append((day, code, side, filled))
    return out


def local_trades(path: Path) -> list[tuple]:
    out = []
    for line in path.read_text().splitlines():
        row = json.loads(line)
        out.append((row["date"], _code(row["security_id"]), row["side"], int(row["quantity"])))
    return out


def compare(jq: dict[str, float], loc: dict[str, float], tol: float) -> dict:
    if not math.isfinite(tol) or tol < 0:
        raise ValueError("tol must be nonnegative and finite")
    common = sorted(set(jq) & set(loc))
    missing_local = sorted(set(jq) - set(loc))
    missing_jq = sorted(set(loc) - set(jq))
    invalid = sorted({d for source in (jq, loc) for d, value in source.items()
                      if not math.isfinite(value) or value <= 0})
    breaches = []
    worst = (None, 0.0)
    for day in common:
        if day in invalid:
            continue
        rel = abs(loc[day] - jq[day]) / jq[day]
        if rel > worst[1]:
            worst = (day, rel)
        if rel > tol:
            breaches.append(day)
    return {
        "common_days": len(common),
        "first_day": common[0] if common else None,
        "last_day": common[-1] if common else None,
        "final_jq": jq[common[-1]] if common else None,
        "final_local": loc[common[-1]] if common else None,
        "final_relative_difference": (loc[common[-1]] - jq[common[-1]]) / jq[common[-1]] if common and common[-1] not in invalid else None,
        "max_relative_difference": worst[1],
        "max_relative_day": worst[0],
        "criterion_tolerance": tol,
        "days_over_tolerance": len(breaches),
        "first_day_over_tolerance": breaches[0] if breaches else None,
        "missing_local_days": missing_local,
        "missing_jq_days": missing_jq,
        "invalid_nav_days": invalid,
        "pass": bool(common) and not (breaches or missing_local or missing_jq or invalid),
    }


def match_trades(jq: list[tuple], loc: list[tuple], min_rate: float) -> dict:
    if not math.isfinite(min_rate) or not 0 <= min_rate <= 1:
        raise ValueError("min_rate must be between 0 and 1")
    jq_c, loc_c = Counter(jq), Counter(loc)
    matched = sum(min(jq_c[key], loc_c[key]) for key in jq_c)
    rate = matched / max(len(jq), 1)
    local_rate = matched / max(len(loc), 1)
    return {
        "jq_trades": len(jq),
        "local_trades": len(loc),
        "matched_on_date_code_side_quantity": matched,
        "match_rate_of_jq": rate,
        "match_rate_of_local": local_rate,
        "jq_only_count": len(jq) - matched,
        "local_only_count": len(loc) - matched,
        "criterion_min_rate": min_rate,
        "pass": bool(jq) and bool(loc) and min(rate, local_rate) >= min_rate,
        "jq_only_sample": [list(x) for x in list((jq_c - loc_c).elements())[:10]],
        "local_only_sample": [list(x) for x in list((loc_c - jq_c).elements())[:10]],
    }


def selftest(jq_nav_map: dict[str, float], loc_nav_map: dict[str, float], loc: list[tuple], tol: float) -> dict:
    """The comparator must flag a one-row NAV perturbation and a dropped fill."""
    days = sorted(jq_nav_map)
    if not days or not loc:
        return {"pass": False, "reason": "NAV and fills are required for comparator self-test"}
    # Start from a known equal pair; an already failing comparison proves nothing.
    broken_nav = dict(jq_nav_map)
    target = days[len(days) // 2]
    broken_nav[target] = broken_nav[target] * (1.0 + max(3 * tol, 1e-6))
    nav_check = compare(jq_nav_map, broken_nav, tol)
    drop = max(1, len(loc) // 20)
    broken = loc[:-drop] if loc else []
    trade_check = match_trades(loc, broken, 0.99)
    missing = dict(jq_nav_map)
    del missing[target]
    extra = loc + [("2099-01-01", "SELFTEST", "buy", 1)] * max(1, len(loc) // 10)
    missing_detected = not compare(jq_nav_map, missing, tol)["pass"]
    extra_detected = not match_trades(loc, extra, 0.99)["pass"]
    return {
        "nav_injection_detected": not nav_check["pass"],
        "nav_injection_day": target,
        "trade_drop_detected": not trade_check["pass"],
        "missing_day_detected": missing_detected,
        "extra_trade_detected": extra_detected,
        "pass": (not nav_check["pass"]) and (not trade_check["pass"]) and missing_detected and extra_detected,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="parity-jq")
    ap.add_argument("--nav", default="evidence/b3/jq_nav_82971e44.csv")
    ap.add_argument("--orders", default="evidence/b3/jq_orders_82971e44.csv")
    ap.add_argument("--tol", type=float, default=1e-5, help="0.001%% daily NAV criterion")
    ap.add_argument("--min-rate", type=float, default=0.99)
    ap.add_argument("--initial-cash", type=float, required=True)
    ap.add_argument("--out-dir", type=Path, default=OUT)
    ap.add_argument("--output", type=Path)
    args = ap.parse_args(argv)

    jq = jq_nav(ROOT / args.nav, args.initial_cash)
    loc = local_nav(args.out_dir / f"daily-{args.tag}.jsonl")
    jq_fills = jq_trades(ROOT / args.orders)
    loc_fills = local_trades(args.out_dir / f"trades-{args.tag}.jsonl")

    result = {
        "tag": args.tag,
        "purpose": "order_replay_diagnostic",
        "independent_acceptance": False,
        "sources": {"jq_nav": args.nav, "jq_orders": args.orders,
                    "local_daily": f"rebuild/out/daily-{args.tag}.jsonl",
                    "local_trades": f"rebuild/out/trades-{args.tag}.jsonl"},
        "nav": compare(jq, loc, args.tol),
        "trades": match_trades(jq_fills, loc_fills, args.min_rate),
        "selftest": selftest(jq, loc, loc_fills, args.tol),
    }
    result["pass"] = bool(result["nav"]["pass"] and result["trades"]["pass"] and result["selftest"]["pass"])
    EVID.mkdir(exist_ok=True)
    path = args.output or EVID / f"parity_{args.tag}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in result.items() if k != "selftest"}, ensure_ascii=False, indent=1))
    print("selftest", result["selftest"])
    print("pass", result["pass"], "->", path)
    return 0 if result["pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
