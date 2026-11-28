"""U-04: what the tick rounding does to slippage.

`lqw.v04_execution` applies `rule.price(open * (1 + slip))`, i.e. round-half-up
to 0.01.  For a low-priced share the whole 15 bp slide can vanish: 2.70*1.0015
= 2.70405 -> 2.70.  This script quantifies the two candidate repairs on the
fills actually produced by the capped run (read-only, no engine change):

  minimal   only the swallowed fills move one tick against the trader (277)
  strict    every fill rounds away from the trader (ceil buy / floor sell)

Output: evidence/u04_tick_rounding_impact.json
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

HERE = pathlib.Path(__file__).resolve().parent
TRADES = HERE / "out" / "trades-full-capped5.jsonl"
EVIDENCE = HERE.parent / "evidence" / "u04_tick_rounding_impact.json"

TICK = Decimal("0.01")
SLIP = Decimal("0.0015")


def conservative(open_price: Decimal, side: str) -> Decimal:
    """The price the trade *should* have got, rounded against the trader."""
    if side == "buy":
        return (open_price * (1 + SLIP) / TICK).quantize(Decimal(1), rounding=ROUND_CEILING) * TICK
    return (open_price * (1 - SLIP) / TICK).quantize(Decimal(1), rounding=ROUND_FLOOR) * TICK


def main() -> dict:
    fills = [json.loads(line) for line in TRADES.open()]
    minimal_cost = Decimal(0)
    strict_cost = Decimal(0)
    strict_changed = 0
    swallowed = []
    for fill in fills:
        open_price = Decimal(fill["open_price"])
        price = Decimal(fill["fill_price"])
        quantity = Decimal(fill["quantity"])
        side = fill["side"]
        want = conservative(open_price, side)
        if price == open_price:
            swallowed.append({
                "date": fill["date"], "security_id": fill["security_id"],
                "side": side, "quantity": int(quantity),
                "open_price": str(open_price), "fill_price": str(price),
                "one_tick_against": str(open_price + TICK if side == "buy" else open_price - TICK),
            })
            minimal_cost += TICK * quantity
        if want != price:
            strict_changed += 1
            strict_cost += (want - price) * quantity if side == "buy" else (price - want) * quantity

    report = {
        "fills": len(fills),
        "swallowed_fills": len(swallowed),
        "swallowed_share": round(len(swallowed) / len(fills), 6),
        "minimal_repair_cost_yuan": str(minimal_cost),
        "strict_rounding_changed_fills": strict_changed,
        "strict_rounding_cost_yuan": str(strict_cost),
        "note": (
            "minimal = only the 277 fills where slippage was swallowed move one tick against "
            "the trader; strict = every fill rounds away from the trader (ceil for buys, floor "
            "for sells). Costs are cash outlays vs the current run, before compounding."
        ),
        "examples": swallowed[:10],
    }
    EVIDENCE.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "examples"}, ensure_ascii=False, indent=2))
    return report


if __name__ == "__main__":
    main()
