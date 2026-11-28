"""Full-run regressions for account completeness and shared valuation."""
import json
import pathlib
import sys

import pytest
import numpy as np

REBUILD = pathlib.Path(__file__).resolve().parents[1] / "rebuild"
sys.path.insert(0, str(REBUILD))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import run_backtest as runner
import synth
from test_strategy_adapter import SID, OTHER, RULE, spec_for, panel_at
from test_strategy_adapter import held_lot

DAYS = ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04", "2026-06-05"]


@pytest.mark.parametrize("participation, volume", [("0.05", 10000), ("1", 500)])
def test_split_exits_share_volume_cap_and_carry_all_remaining_shares(tmp_path, participation, volume):
    panel = panel_at(tmp_path / "data", [10] * 5)
    panel.meta["rules"][0]["max_order_quantity"] = 400
    panel.arrays["volume"][:] = synth.px(volume)
    spec = spec_for("python")
    spec["source"] = '''def evaluate(context, parameters, state):
    return {"candidates": [], "exits": [{"lot_id": lot["lot_id"], "quantity": lot["quantity"]}
            for lot in context["lots"]] if context["phase"] == "position_management"
            and context["date"] == parameters["exit_day"] else []}
'''
    spec["parameters"] = {"exit_day": panel.calendar[0]}
    engine = runner.E.Engine(panel, None, spec, out_dir=tmp_path / "out", workspace=tmp_path / "workspace",
        cash="100000", initial_lots=[held_lot(spec)], fill_model="capped", participation=participation, tag="caps")
    engine.create()
    engine.run(panel.calendar[0], panel.calendar[-1], progress_every=0)
    trades = [json.loads(line) for line in (tmp_path / "out/trades-caps.jsonl").read_text().splitlines()]
    totals = {}
    for row in trades:
        assert row["side"] == "sell" and row["quantity"] <= 400
        totals[row["date"]] = totals.get(row["date"], 0) + row["quantity"]
    assert sum(totals.values()) == 1000
    assert all(quantity <= 500 for quantity in totals.values())
    assert len(totals) == 2
    account = runner.E.execution.get_account(engine.store, engine.account_id)
    assert not account["lots"] and not account["pending_sells"]


def corporate_run(tmp_path, *, verified=False, sell_before_ex=False, terminal=None, issue_ex=None):
    ex = issue_ex or DAYS[3]
    issue = {"security_id": SID, "code": "corporate_terms_unknown",
             "dates": {"record_date": DAYS[1], "ex_date": ex, "imp_ann_date": DAYS[0]},
             "missing_fields": ["cash_div_tax"]}
    event = {"event_id": "bonus", "security_id": SID, "kind": "distribution",
             "record_date": DAYS[1], "ex_date": ex, "cash_gross_per_share": "0",
             "bonus_ratio": "1", "share_available_date": ex,
             "implementation_announcement_date": DAYS[0], "source_refs": ["explicit-test-terms"]}
    bars = []
    for day in DAYS:
        price = 5 if day >= ex else 10
        bars.append(synth.bar(day, price, price, price, price, prev_close=price,
                    adj=2 if day >= ex else 1,
                    corporate_action_pending=int(day == ex), share_unit_changed=int(day == ex)))
    data = synth.write_dataset(tmp_path / "data", DAYS, [synth.security(SID, "600001.SH", membership_status="known")],
        {SID: bars}, [RULE], corporate={"distributions": [event] if verified else [], "issues": [issue]})
    spec = spec_for("python")
    spec["source"] = '''def evaluate(context, parameters, state):
    if context["phase"] == "position_management":
        return {"exits": [{"lot_id": lot["lot_id"], "quantity": lot["quantity"]} for lot in context["lots"]]
                if parameters["sell"] and context["date"] == "2026-06-02" else []}
    return {"candidates": [{"security_id": context["securities"][0], "target_weight": "0.1", "score": "1"}]
            if context["date"] == "2026-06-01" else []}
'''
    spec["parameters"] = {"sell": sell_before_ex}
    strategy = tmp_path / "strategy.json"
    strategy.write_text(json.dumps(spec))
    return ["--data", str(data), "--strategy", str(strategy), "--start", DAYS[0],
            "--end", terminal or DAYS[-1], "--cash", "100000", "--tag", "rights",
            "--out", str(tmp_path / "out"), "--dividend-tax", "jq"]


@pytest.mark.parametrize("sold", [False, True])
def test_unresolved_rights_block_even_without_orders_or_remaining_parent(tmp_path, sold):
    args = corporate_run(tmp_path, sell_before_ex=sold)
    reason = "corporate rights incomplete" if sold else "corporate candidate terms incomplete"
    with pytest.raises(RuntimeError, match=reason):
        runner.main(args)
    out = tmp_path / "out"
    failure = json.loads((out / "run_failure.json").read_text())
    rights = failure["corporate_rights"]
    if sold:
        assert failure["date"] == DAYS[3]
        assert any(row["reason"] == "unresolved_registered_right" for row in rights["problems"])
    else:
        # A held security must already have usable terms for the next open.
        assert failure["date"] == rights["date"] == DAYS[2]
        assert rights["phase"] == "candidate_or_held_market_terms"
        problem, = rights["problems"]
        assert problem["security_id"] == SID and problem["date"] == DAYS[3] and problem["issue_id"]
    account = json.loads((out / "final-account-rights.json").read_text())
    assert (len(account["lots"]) == 0) is sold
    assert not (out / "run_manifest.json").exists()
    daily = [json.loads(line) for line in (out / "daily-rights.jsonl").read_text().splitlines()]
    assert daily[-1]["date"] == DAYS[2]


def test_terminal_unresolved_entitlement_cannot_publish_complete_run(tmp_path):
    args = corporate_run(tmp_path, terminal=DAYS[2], issue_ex="2026-06-08", sell_before_ex=True)
    with pytest.raises(RuntimeError, match="corporate rights incomplete"):
        runner.main(args)
    account = json.loads((tmp_path / "out/final-account-rights.json").read_text())
    assert not account["lots"]
    assert account["rebuild_corporate"]["unresolved_registrations"]
    assert not (tmp_path / "out/run_manifest.json").exists()


def test_complete_event_reconciles_retained_issue_and_preserves_correct_nav(tmp_path):
    runner.main(corporate_run(tmp_path, verified=True))
    out = tmp_path / "out"
    assert (out / "run_manifest.json").exists()
    account = json.loads((out / "final-account-rights.json").read_text())
    assert sum(lot["quantity"] for lot in account["lots"]) == 2000
    daily = [json.loads(line) for line in (out / "daily-rights.jsonl").read_text().splitlines()]
    assert daily[-1]["equity"] == "100000.0000"


@pytest.mark.parametrize("resume", [False, True])
def test_halted_price_changes_units_once_for_cash_and_bonus(tmp_path, resume):
    from decimal import Decimal
    args = corporate_run(tmp_path, verified=True)
    path = tmp_path / "data/corporate.json"
    corporate = json.loads(path.read_text())
    corporate["distributions"][0]["cash_gross_per_share"] = "2"
    path.write_text(json.dumps(corporate))
    path = tmp_path / "data/bars.npz"
    with np.load(path) as raw:
        arrays = {key: raw[key] for key in raw.files}
    for index in (3, 4):
        for field in ("open", "high", "low", "close"):
            arrays[field][index] = synth.px(4) if resume and index == 4 else 0
        arrays["suspended"][index] = int(not (resume and index == 4))
    np.savez_compressed(path, **arrays)
    runner.main(args)
    daily = [json.loads(line) for line in (tmp_path / "out/daily-rights.jsonl").read_text().splitlines()]
    for row in daily[3:]:
        # 1,000 original shares become 2,000; gross 2,000 cash less 400 tax.
        assert Decimal(row["equity"]) == Decimal("99600")
        assert Decimal(row["holdings_value"]) == Decimal("8000")
    mark = daily[3]["valuation_prices"][SID]
    assert mark["status"] == "known_halt_corporate_adjusted"
    assert mark["price_date"] == DAYS[2] and mark["corporate_event_ids"] == ["bonus"]
    assert daily[4]["valuation_prices"][SID]["status"] == (
        "current_close" if resume else "known_halt_corporate_adjusted")


def test_empty_account_does_not_inherit_old_unresolved_entitlement(tmp_path):
    args = corporate_run(tmp_path)
    strategy = tmp_path / "strategy.json"
    spec = json.loads(strategy.read_text())
    spec["source"] = 'def evaluate(context, parameters, state):\n    return {"candidates": [], "exits": []}\n'
    strategy.write_text(json.dumps(spec))
    runner.main(args)
    assert (tmp_path / "out/run_manifest.json").exists()


@pytest.mark.parametrize("state", ["halt", "missing", "delisted"])
def test_held_price_policy_is_shared_by_nav_and_other_security_buys(tmp_path, state):
    panel = panel_at(tmp_path / "data", [10] * 5, second=[10] * 5)
    lost = (panel.arrays["sid"] == 0) & (panel.arrays["date"] >= 2)
    for field in ("open", "high", "low", "close", "volume"):
        panel.arrays[field][lost] = 0
    panel.arrays["suspended"][lost] = int(state != "missing")
    np.savez_compressed(tmp_path / "data/bars.npz", **panel.arrays)
    if state == "delisted":
        meta_path = tmp_path / "data/meta.json"
        meta = json.loads(meta_path.read_text())
        meta["securities"][0]["delist_date"] = panel.calendar[1]
        meta_path.write_text(json.dumps(meta))
    spec = spec_for("python")
    spec["source"] = '''def evaluate(context, parameters, state):
    if context["phase"] == "position_management":
        return {"exits": []}
    sid = parameters["entries"].get(context["date"])
    return {"candidates": [{"security_id": sid, "target_weight": "0.2", "score": "1"}] if sid else []}
'''
    spec["parameters"] = {"entries": {panel.calendar[0]: SID, panel.calendar[2]: OTHER}}
    strategy = tmp_path / "strategy.json"
    strategy.write_text(json.dumps(spec))
    args = ["--data", str(tmp_path / "data"), "--strategy", str(strategy),
            "--start", panel.calendar[0], "--end", panel.calendar[-1], "--cash", "100000",
            "--tag", "marks", "--out", str(tmp_path / "out")]
    if state == "halt":
        runner.main(args)
        trades = [json.loads(line) for line in (tmp_path / "out/trades-marks.jsonl").read_text().splitlines()]
        assert [(row["security_id"], row["date"], row["quantity"]) for row in trades] == [
            (SID, panel.calendar[1], 2000), (OTHER, panel.calendar[3], 2000)]
        daily = [json.loads(line) for line in (tmp_path / "out/daily-marks.jsonl").read_text().splitlines()]
        assert daily[2]["equity"] == "100000.0000"
        assert daily[2]["valuation_prices"][SID] == {"price": "10.0000",
            "price_date": panel.calendar[1], "status": "known_halt_last_close"}
    else:
        with pytest.raises(RuntimeError, match="holding valuation unknown"):
            runner.main(args)
        assert not (tmp_path / "out/run_manifest.json").exists()
