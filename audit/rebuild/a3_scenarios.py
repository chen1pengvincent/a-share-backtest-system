#!/usr/bin/env python3
"""A3: hand-computed ledger truth on synthetic microstructure fixtures.

Each fixture seeds one lot and leaves no entry signal, so the only possible
fill is the exit.  Expected cash and fees are computed here from the rule text
and the calendar alone; the engine is never asked what the answer should be.
"""
from __future__ import annotations

import json
import pathlib
import sys
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import engine as E
import indicators as I
import synth

OUT = HERE / "synth"
CENT = Decimal("0.01")
CASH = Decimal("1000000.00")
SID = "SYN_SSE_600001_19990101"


def tick(value, side="sell"):
    """Tick rounding under the conservative quotation adopted for U-04.

    A seller rounds the slipped price down, a buyer rounds it up: the grid may
    never hand the account a better price than the quoted one.
    """
    rounding = ROUND_CEILING if side == "buy" else ROUND_FLOOR
    return Decimal(value).quantize(CENT, rounding=rounding)


def cent(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def rules_table():
    rule = dict(json.loads((HERE / "data2" / "meta.json").read_text())["rules"][0])
    rule.update({"stamp_tax_sell": "0.001", "transfer_fee": "0", "transfer_basis": "notional",
                 "transfer_minimum": "0", "t_plus": 1, "price_tick": "0.01",
                 "buy_min": 100, "buy_step": 100, "sell_min": 100, "sell_step": 100, "sell_odd_lot": True})
    return [rule]


def sell_ledger(fill_price, quantity=1000, cash=None):
    notional = cent(fill_price * quantity)
    commission = max(Decimal("5"), cent(notional * Decimal("0.0001")))
    stamp = cent(notional * Decimal("0.001"))
    base = Decimal(cash) if cash is not None else CASH
    return {"notional": f"{notional:.2f}", "commission": f"{commission:.2f}",
            "stamp": f"{stamp:.2f}", "cash": f"{base + notional - commission - stamp:.2f}"}


def run_fixture(name, calendar, bars, fill_model="full", participation="0.05",
                quantity=1000, cost="10000.00", fill_price="10.00", cash=None):
    root = OUT / name
    synth.write_dataset(root, calendar, [synth.security(SID, "600001")], {SID: bars}, rules_table())
    panel = I.load(root)
    table = I.compute(panel, "full")
    spec = json.loads((HERE / "strategy.json").read_text())
    version = E.normalize_strategy(spec)["version"]
    lot = {"lot_id": "a3-lot", "security_id": SID, "quantity": quantity, "cost": cost,
           "buy_date": calendar[0], "sellable_date": calendar[1], "fill_price": fill_price,
           "strategy_version": version, "exit_version": version,
           "anchors": {"signal_low": "9.50", "buy_adj_factor": "1.0"}}
    engine = E.Engine(panel, table, spec, out_dir=HERE / "out-synth", cash=str(cash or CASH),
                      tag=name, initial_lots=[lot], fill_model=fill_model, participation=participation)
    engine.create()
    engine.run(calendar[1], calendar[-1])
    trades = [json.loads(x) for x in (HERE / "out-synth" / f"trades-{name}.jsonl").read_text().splitlines()]
    curve = [json.loads(x) for x in (HERE / "out-synth" / f"daily-{name}.jsonl").read_text().splitlines()]
    return trades, curve


def flat_bars(calendar, prices):
    bars, prev = [], Decimal("10.00")
    for index, day in enumerate(calendar):
        price = Decimal(str(prices[index]))
        bars.append(synth.bar(day, price, price, price, price, prev_close=prev))
        prev = price
    return bars


def check(label, expected, trades, curve):
    actual = {"trades": len(trades)}
    if trades:
        trade = trades[0]
        actual.update({"date": trade["date"], "quantity": trade["quantity"],
                       "fill": trade["fill_price"], "notional": trade["notional"],
                       "commission": trade["fees"]["commission"], "stamp": trade["fees"]["stamp_tax"],
                       "cash": curve[-1]["cash"]})
    keys = [key for key in expected if key in actual]
    ok = bool(trades) and all(str(actual[key]) == str(expected[key]) for key in keys)
    print(f"{label}: {'PASS' if ok else 'FAIL'} actual={json.dumps(actual, ensure_ascii=False)} "
          f"expected={json.dumps(expected, ensure_ascii=False)}")
    return {"scenario": label, "expected": expected, "actual": actual, "ok": ok}


def scenario_max_hold():
    calendar = synth.trading_days(date(2013, 1, 4), 90)
    trades, curve = run_fixture("a3-maxhold", calendar, flat_bars(calendar, ["10.00"] * 90))
    # 63 sessions held -> exit proposed on session 63, filled at the open of session 64.
    fill = tick(Decimal("10.00") * (1 - Decimal("0.0015")))
    return check("max_hold 63 sessions", {"date": calendar[63], "fill": str(fill), **sell_ledger(fill)},
                 trades, curve)


def scenario_take_profit():
    calendar = synth.trading_days(date(2013, 1, 4), 90)
    prices = ["10.00" if index < 20 else "11.30" for index in range(90)]
    trades, curve = run_fixture("a3-takeprofit", calendar, flat_bars(calendar, prices))
    # Close 11.30 crosses the 10.00 x 1.10 take-profit; the order fills at the next open (11.30).
    fill = tick(Decimal("11.30") * (1 - Decimal("0.0015")))
    return check("take_profit close 11.30", {"date": calendar[21], "fill": str(fill), **sell_ledger(fill)},
                 trades, curve)


def scenario_limit_down():
    calendar = synth.trading_days(date(2013, 1, 4), 90)
    bars = flat_bars(calendar, ["10.00"] * 90)
    for index in range(63, 66):  # 一字跌停 blocks the exit for three sessions
        bars[index].update({"open": synth.px("9.00"), "high": synth.px("9.00"),
                            "low": synth.px("9.00"), "close": synth.px("9.00"),
                            "limit_up": synth.px("11.00"), "limit_down": synth.px("9.00")})
    trades, curve = run_fixture("a3-limitdown", calendar, bars)
    fill = tick(Decimal("10.00") * (1 - Decimal("0.0015")))
    return check("limit_down rejection then fill",
                 {"date": calendar[66], "fill": str(fill), **sell_ledger(fill)}, trades, curve)


def scenario_suspended():
    calendar = synth.trading_days(date(2013, 1, 4), 90)
    bars = flat_bars(calendar, ["10.00"] * 90)
    for index in range(63, 69):  # six halted sessions
        bars[index].update({"suspended": 1, "open": 0, "high": 0, "low": 0, "close": 0,
                            "limit_up": 0, "limit_down": 0})
    trades, curve = run_fixture("a3-suspended", calendar, bars)
    fill = tick(Decimal("10.00") * (1 - Decimal("0.0015")))
    # U-05 option B: the halted session decides on the last known close, the
    # order waits while the name stays halted and fills at the first resumed
    # open (session 69), which is exactly "first tradable session".
    return check("suspension blocks the open",
                 {"date": calendar[69], "fill": str(fill), **sell_ledger(fill)}, trades, curve)


def scenario_large_notional():
    """A 10,000-share exit pushes the commission above the 5-yuan minimum."""
    calendar = synth.trading_days(date(2013, 1, 4), 90)
    bars = flat_bars(calendar, ["100.00"] * 90)
    trades, curve = run_fixture("a3-large", calendar, bars, quantity=10_000,
                                cost="1000000.00", fill_price="100.00", cash="2000000.00")
    fill = tick(Decimal("100.00") * (1 - Decimal("0.0015")))  # 99.85
    return check("large notional commission", {"date": calendar[63], "fill": str(fill),
                 **sell_ledger(fill, 10_000, "$CASH".replace("$CASH", "2000000.00"))}, trades, curve)


def scenario_partial_fill():
    """5% participation cap shrinks the 1,000-share exit to one 100-share lot per session."""
    calendar = synth.trading_days(date(2013, 1, 4), 90)
    bars = flat_bars(calendar, ["10.00"] * 90)
    for row in bars:
        row["volume"] = 2000 * 10_000  # fixed point; 5% of 2,000 shares = 100 shares per session
    trades, curve = run_fixture("a3-partial", calendar, bars, fill_model="capped")
    fill = tick(Decimal("10.00") * (1 - Decimal("0.0015")))
    ledger = sell_ledger(fill, 100)
    return check("participation cap partial fill",
                 {"date": calendar[63], "quantity": 100, "fill": str(fill),
                  "notional": ledger["notional"], "commission": ledger["commission"],
                  "stamp": ledger["stamp"]}, trades, curve)


def main():
    results = [builder() for builder in (scenario_max_hold, scenario_take_profit,
                                         scenario_limit_down, scenario_suspended,
                                         scenario_partial_fill, scenario_large_notional)]
    (HERE / "out-synth" / "a3-truth.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    ok = all(row["ok"] for row in results)
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
