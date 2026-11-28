#!/usr/bin/env python3
"""Post-adoption check for U-04 (ADR-09): no fill may hide the slip.

For every realised fill the recorded price must equal the conservative tick
quote of the recorded open price — a buyer rounds up, a seller rounds down — and
therefore `fill_price == open_price` must never occur.  The pre-adoption count
is kept from `evidence/u04_tick_rounding_impact.json` so the two numbers sit in
one place.

Output: evidence/u04_adoption.json
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
TAG = "full-capped5"
TICK = Decimal("0.01")
SLIP = Decimal("0.0015")


def main():
    trades = [json.loads(line) for line in (HERE / "out" / f"trades-{TAG}.jsonl").read_text().splitlines()]
    swallowed, wrong, examples = 0, [], []
    for fill in trades:
        opening = Decimal(str(fill["open_price"]))
        rounding = ROUND_CEILING if fill["side"] == "buy" else ROUND_FLOOR
        raw = opening * (Decimal(1) + SLIP if fill["side"] == "buy" else Decimal(1) - SLIP)
        price = (raw / TICK).quantize(Decimal(1), rounding=rounding) * TICK
        if Decimal(str(fill["fill_price"])) == opening:
            swallowed += 1
        if abs(price - Decimal(str(fill["fill_price"]))) > Decimal("0.005"):
            wrong.append({"date": fill["date"], "security_id": fill["security_id"], "side": fill["side"],
                          "open": str(opening), "expected": str(price), "fill": fill["fill_price"]})
        elif len(examples) < 5:
            examples.append({"date": fill["date"], "side": fill["side"], "open": str(opening),
                             "fill": fill["fill_price"]})
    before = json.loads((ROOT / "evidence" / "u04_tick_rounding_impact.json").read_text())
    result = {
        "policy": "ADR-09: buy = ceil(open*(1+slip)), sell = floor(open*(1-slip)) on the 0.01 grid",
        "tag": TAG, "fills": len(trades),
        "swallowed_before_adoption": before["swallowed_fills"],
        "swallowed_after_adoption": swallowed,
        "prices_not_matching_policy": len(wrong), "examples": wrong[:5],
        "sample_quotes": examples,
        "verdict": "PASS" if swallowed == 0 and not wrong else "FAIL",
    }
    (ROOT / "evidence" / "u04_adoption.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({key: result[key] for key in ("fills", "swallowed_before_adoption",
                                                   "swallowed_after_adoption", "prices_not_matching_policy", "verdict")},
                     ensure_ascii=False, indent=1))
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
