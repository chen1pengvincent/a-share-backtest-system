"""U-20/U-21 alignment: recompute the local parity NAV with dividend tax withheld.

Orders are held identical to `parity-jq8` (this is arithmetic on the same ledger,
not a new strategy run), so any remaining gap against the JoinQuant NAV is purely
the dividend-tax band and the bonus-share rounding.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EV = ROOT / "evidence"
TAG = "parity-jq8"
JQ_RUN = "3dd052b5959c5895bc8a8e1aa2d52f5e"
BANDS = ((31, Decimal("0.20")), (365, Decimal("0.10")), (10 ** 9, Decimal("0")))


def money(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def rate_for(days: int) -> Decimal:
    for limit, rate in BANDS:
        if days <= limit:
            return rate
    return Decimal(0)


def main() -> int:
    panel = json.loads((ROOT / "rebuild/data_jq100/meta.json").read_text())
    cal = panel["calendar"]
    idx = {d: i for i, d in enumerate(cal)}

    db = sqlite3.connect(ROOT / f"rebuild/run/{TAG}/workspace.sqlite3")
    # last account snapshot per day: walk all corporate events and carry lots forward
    events = []
    for (p,) in db.execute("select payload from documents where kind='v04_account_event'"):
        doc = json.loads(p)
        det = doc.get("details") or {}
        if det.get("date") and (det.get("changes") or {}).get("cash"):
            events.append(det)
    events.sort(key=lambda d: d["date"])

    # lots as of each corporate date, rebuilt from the trades ledger
    lots = []  # (security_id, quantity, buy_date)
    trades = [json.loads(l) for l in (ROOT / f"rebuild/out/trades-{TAG}.jsonl").read_text().splitlines()]
    trades.sort(key=lambda r: r["date"])
    ti = 0
    tax_by_day = {}
    detail = []
    for ev in events:
        day = ev["date"]
        while ti < len(trades) and trades[ti]["date"] <= day:
            t = trades[ti]
            if t["side"] == "buy":
                lots.append([t["security_id"], int(t["quantity"]), t["date"]])
            else:
                need = int(t["quantity"])
                for lot in lots:
                    if lot[0] != t["security_id"] or need <= 0:
                        continue
                    take = min(lot[1], need)
                    lot[1] -= take
                    need -= take
                lots[:] = [l for l in lots if l[1] > 0]
            ti += 1
        total = Decimal(0)
        for item in ev["changes"]["cash"]:
            sid = item["security_id"]
            cash_ps = Decimal(item["amount"]) / Decimal(item["quantity"])
            tax = Decimal(0)
            for lot in lots:
                if lot[0] != sid:
                    continue
                held = idx[day] - idx[lot[2]]
                tax += Decimal(lot[1]) * cash_ps * rate_for(held)
            tax = money(tax)
            total += tax
            detail.append({"date": day, "security_id": sid, "gross": item["amount"],
                           "tax": str(tax), "net": str(money(Decimal(item["amount"]) - tax)),
                           "holding_days": sorted({idx[day] - idx[l[2]] for l in lots if l[0] == sid})})
        if total:
            tax_by_day[day] = total

    dna = {}
    for line in (ROOT / f"rebuild/out/daily-{TAG}.jsonl").read_text().splitlines():
        r = json.loads(line)
        if r.get("equity") is not None:
            dna[r["date"]] = float(r["equity"])
    days = sorted(dna)
    adjusted = {}
    running = 0.0
    for d in days:
        if d in tax_by_day:
            running += float(tax_by_day[d])
        adjusted[d] = dna[d] - running

    jq = {}
    for row in (EV / "b3/jq_nav_r19.csv").read_text().splitlines()[1:]:
        day, ret = row.split(",")
        jq[day] = 10_000_000 * (1 + float(ret))

    common = [d for d in days if d in jq]
    diffs = {d: jq[d] - adjusted[d] for d in common}
    worst = max(common, key=lambda d: abs(diffs[d]) / adjusted[d])
    out = {
        "generated": "2026-11-06",
        "jq_run": JQ_RUN,
        "local_tag": TAG,
        "mode": "same ledger, dividend tax withheld post hoc (orders unchanged)",
        "tax_events": detail,
        "tax_by_day": {k: str(v) for k, v in sorted(tax_by_day.items())},
        "total_tax": str(sum(tax_by_day.values(), Decimal(0))),
        "nav": {
            "common_days": len(common),
            "final_local_adjusted": round(adjusted[common[-1]], 2),
            "final_jq": round(jq[common[-1]], 2),
            "final_relative_difference": round((jq[common[-1]] - adjusted[common[-1]]) / adjusted[common[-1]], 9),
            "max_relative_difference": round(abs(diffs[worst]) / adjusted[worst], 9),
            "max_relative_day": worst,
            "days_over_1e_5": sum(1 for d in common if abs(diffs[d]) / adjusted[d] > 1e-5),
            "criterion": 1e-5,
        },
        "verdict": None,
    }
    nav = out["nav"]
    if nav["max_relative_difference"] <= 1e-5:
        out["verdict"] = "PASS：红利税分档对齐后，日净值相对差 <0.001%"
    else:
        out["verdict"] = ("REVIEW：仍有残差，见 nav.max_relative_day；"
                          "剩余额度应与 688301 送转 2 股（约 222 元）和聚宽 NAV 千元取整同量级")
    target = EV / "parity_tax_adjusted.json"
    target.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n")
    print(json.dumps({"tax_total": out["total_tax"], **nav, "verdict": out["verdict"]},
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
