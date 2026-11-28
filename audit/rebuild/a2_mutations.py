#!/usr/bin/env python3
"""A1 invariants + A2 mutation detection over the acceptance suite.

The suite is: the five A3 hand-truth scenarios, a 71-session legacy-window replay
with its accounting invariants, and a golden trade ledger.  A mutation passes
only when at least one of those checks turns red.
"""
from __future__ import annotations

import contextlib
import json
import pathlib
import sys
from decimal import Decimal

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import a3_scenarios as A3
import engine as E
import indicators as I
import scenarios_legacy as LEG  # noqa: E402  (kept separate so the suite stays importable)

CENT = Decimal("0.01")


def invariants(daily, trades):
    """Accounting invariants that must hold on any replay, synthetic or real."""
    problems = []
    seen = set()
    by_day = {}
    for trade in trades:
        by_day.setdefault(trade["date"], Decimal("0"))
        fees = sum(Decimal(value) for value in trade["fees"].values())
        signed = Decimal(trade["notional"]) * (1 if trade["side"] == "sell" else -1)
        by_day[trade["date"]] += signed - fees
    previous = None
    for row in daily:
        cash = Decimal(row["cash"])
        if cash < 0:
            problems.append(f"negative cash on {row['date']}: {cash}")
        if row.get("equity") is not None:
            expected = cash + Decimal(row.get("holdings_value") or "0") + Decimal(row.get("receivables") or "0")
            if Decimal(row["equity"]) != expected:
                problems.append(f"equity identity on {row['date']}: {row['equity']} != {expected}")
        if previous is not None and row["date"] in by_day:
            if cash - previous != by_day[row["date"]]:
                problems.append(f"cash flow mismatch on {row['date']}: {cash - previous} != {by_day[row['date']]}")
        previous = cash
    for trade in trades:
        key = (trade["order_id"], trade["date"])
        if key in seen:
            problems.append(f"duplicate fill {key}")
        seen.add(key)
        if Decimal(trade["fill_price"]) <= 0:
            problems.append(f"non-positive fill {key}")
        if trade["side"] == "buy" and trade["quantity"] % 100:
            problems.append(f"buy not in board lots {key} {trade['quantity']}")
    return problems


def run_suite():
    """Return the list of failures; an empty list means the suite is green."""
    failures = []
    for builder in (A3.scenario_max_hold, A3.scenario_take_profit, A3.scenario_limit_down,
                    A3.scenario_suspended, A3.scenario_partial_fill, A3.scenario_large_notional):
        result = builder()
        if not result["ok"]:
            failures.append("A3 " + result["scenario"])
    daily, trades = LEG.run()
    failures.extend(invariants(daily, trades))
    failures.extend(LEG.golden(trades))
    corporate_daily, corporate_trades = LEG.run_corporate()
    failures.extend(LEG.golden_corporate(corporate_trades))
    return failures


def main():
    baseline = run_suite()
    print("baseline failures:", len(baseline))
    report = {"baseline": baseline, "mutations": []}
    detected = 0
    for name, patch in MUTATIONS.items():
        with patch():
            failures = run_suite()
        red = bool(failures)
        detected += red
        report["mutations"].append({"mutation": name, "detected": red, "first_failure": failures[0] if failures else None})
        print(f"{name}: {'RED' if red else 'GREEN (undetected)'} {failures[0] if failures else ''}")
    report["detected"] = detected
    report["total"] = len(MUTATIONS)
    report["rate"] = detected / len(MUTATIONS)
    (HERE / "out-synth" / "a2-mutations.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"detection {detected}/{len(MUTATIONS)}")
    return 0 if baseline == [] and detected == len(MUTATIONS) else 1


# -- mutations ---------------------------------------------------------------
@contextlib.contextmanager
def _patch(target, attribute, value):
    original = getattr(target, attribute)
    setattr(target, attribute, value)
    try:
        yield
    finally:
        setattr(target, attribute, original)


@contextlib.contextmanager
def _config_with(**overrides):
    original = E.Engine.configuration

    def patched(self):
        config = original(self)
        config.update({key: str(value) for key, value in overrides.items()})
        return config

    with _patch(E.Engine, "configuration", patched):
        yield


@contextlib.contextmanager
def _rule_patch(**overrides):
    previous = LEG.RULE_OVERRIDES
    LEG.RULE_OVERRIDES = overrides
    LEG._CACHE.clear()
    try:
        yield
    finally:
        LEG.RULE_OVERRIDES = previous
        LEG._CACHE.clear()


@contextlib.contextmanager
def _fill_at_close():
    original = E.Engine.opening_market

    def patched(self, day_ordinal, securities):
        market = original(self, day_ordinal, securities)
        rows = self.panel.day_slice(day_ordinal)
        ordinals = self.panel.arrays["sid"][rows]
        for position, row in enumerate(rows):
            sid = self.panel.securities[int(ordinals[position])]["security_id"]
            if sid in market:
                close = self.panel.arrays["close"][int(row)]
                if close > 0:
                    market[sid]["open"] = str(Decimal(int(close)) / Decimal(10_000))
        return market

    with _patch(E.Engine, "opening_market", patched):
        yield


@contextlib.contextmanager
def _adj_one():
    original = I.load

    def patched(root=None):
        panel = original(root) if root is not None else original()
        panel.arrays["adj_factor"] = panel.arrays["adj_factor"] * 0 + 1.0
        return panel

    with _patch(I, "load", patched):
        LEG._CACHE.clear()
        try:
            yield
        finally:
            LEG._CACHE.clear()


def _tick_0001():
    """U-04 moved quoting out of TradingRule.price, so mutate the tick the
    execution layer builds for each order (sub-cent fills become payable)."""
    from lqw import v04_execution as execution

    original = execution._rule

    def patched(spec):
        obj = original(spec)
        if obj is not None:
            object.__setattr__(obj, "price_tick", Decimal("0.001"))
        return obj

    return _patch(execution, "_rule", patched)


@contextlib.contextmanager
def _stamp_on_buys():
    from lqw import v04_execution as execution

    original = execution._fees

    def patched(rule, side, price, quantity, config):
        notional, fees, debit = original(rule, side, price, quantity, config)
        if side == "buy":
            extra = (notional * Decimal("0.001")).quantize(Decimal("0.01"))
            fees = dict(fees)
            fees["stamp_tax"] = str(Decimal(fees.get("stamp_tax") or "0") + extra)
            debit = debit + extra
        return notional, fees, debit

    with _patch(execution, "_fees", patched):
        yield


@contextlib.contextmanager
def _legacy_halt_exit():
    """Revert U-05 option B: a halted session no longer decides on last close."""
    original = E.Engine.__init__

    def patched(self, *args, **kwargs):
        kwargs["exit_policy"] = "legacy"
        original(self, *args, **kwargs)

    with _patch(E.Engine, "__init__", patched):
        yield


@contextlib.contextmanager
def _cap_off():
    with _patch(E.Engine, "_apply_liquidity_caps", lambda self, day, market: []):
        yield


@contextlib.contextmanager
def _equity_without_holdings():
    original = E.Engine.run

    def patched(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        path = self.out / f"daily-{self.tag}.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for row in rows:
            if row.get("equity") is not None:
                row["equity"] = row["cash"]
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
        return result

    with _patch(E.Engine, "run", patched):
        yield


MUTATIONS = {
    "M01 zero slippage": lambda: _config_with(slippage_bps=0),
    "M02 no minimum commission": lambda: _config_with(minimum_commission=0),
    "M03 no stamp duty": lambda: _rule_patch(stamp_tax_sell="0"),
    "M04 tick 0.001": _tick_0001,
    "M05 fill at close": _fill_at_close,
    "M06 static adjustment": _adj_one,
    "M07 double commission rate": lambda: _config_with(commission_rate="0.0002"),
    "M08 stamp charged on buys": _stamp_on_buys,
    "M09 liquidity cap removed": _cap_off,
    "M10 equity without holdings": _equity_without_holdings,
    "M11 halted exit ignores frozen close": _legacy_halt_exit,
}

if __name__ == "__main__":
    raise SystemExit(main())
