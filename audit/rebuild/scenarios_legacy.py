#!/usr/bin/env python3
"""Legacy-window replay used by the acceptance suite (71 sessions, 2012).

Kept apart from the mutation driver so the suite stays importable and fast.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys
from decimal import Decimal

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import engine as E
import indicators as I

START, END, CASH = "2012-01-04", "2012-04-23", "1000000"
# Second window spans the 002304 and 601288 ex-rights dates, so any mistake in the
# adjustment layer moves its trade ledger.
CA_START, CA_END = "2012-05-02", "2012-06-29"
GOLDEN = HERE / "ref" / "legacy-golden.json"
CA_GOLDEN = HERE / "ref" / "corporate-window-golden.json"
RULE_OVERRIDES: dict = {}
_CACHE: dict = {}


def _panel():
    if "panel" not in _CACHE:
        _CACHE["panel"] = I.load()
        _CACHE["table"] = I.compute(_CACHE["panel"], "full")
    panel, table = _CACHE["panel"], _CACHE["table"]
    if RULE_OVERRIDES:
        rules = [dict(rule, **RULE_OVERRIDES) for rule in panel.meta["rules"]]
        panel = I.Panel(meta=dict(panel.meta, rules=rules), calendar=panel.calendar,
                        securities=panel.securities, arrays=panel.arrays,
                        day_ptr=panel.day_ptr, day_rows=panel.day_rows)
    return panel, table


def run(tag="legacy-suite", start=START, end=END):
    panel, table = _panel()
    spec = json.loads((HERE / "strategy.json").read_text())
    engine = E.Engine(panel, table, spec, out_dir=HERE / "out-synth", cash=CASH, tag=tag)
    engine.create()
    engine.run(start, end)
    daily = [json.loads(x) for x in (HERE / "out-synth" / f"daily-{tag}.jsonl").read_text().splitlines()]
    trades = [json.loads(x) for x in (HERE / "out-synth" / f"trades-{tag}.jsonl").read_text().splitlines()]
    return daily, trades


def ledger_digest(trades):
    payload = json.dumps([{key: trade[key] for key in ("date", "security_id", "side", "quantity",
                                                      "fill_price", "notional")} for trade in trades],
                         sort_keys=True).encode()
    return {"count": len(trades), "sha256": hashlib.sha256(payload).hexdigest()}


def run_corporate(tag="corporate-suite"):
    return run(tag, CA_START, CA_END)


def golden_corporate(trades):
    digest = ledger_digest(trades)
    if not CA_GOLDEN.exists():
        CA_GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        CA_GOLDEN.write_text(json.dumps(digest, indent=1))
        return []
    expected = json.loads(CA_GOLDEN.read_text())
    if expected != digest:
        return [f"corporate-window ledger changed: {digest} != {expected}"]
    return []


def golden(trades):
    """Compare the replay's trade ledger with the recorded reference."""
    digest = ledger_digest(trades)
    if not GOLDEN.exists():
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(json.dumps(digest, indent=1))
        return []
    expected = json.loads(GOLDEN.read_text())
    if expected != digest:
        return [f"golden ledger changed: {digest} != {expected}"]
    return []
