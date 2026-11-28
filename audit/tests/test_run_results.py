"""Financial attribution and the official runner's acceptance artifacts."""
from copy import deepcopy
from decimal import Decimal
import json
import pathlib
import sys

import pytest
import numpy as np

REBUILD = pathlib.Path(__file__).resolve().parents[1] / "rebuild"
sys.path.insert(0, str(REBUILD))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import acceptance
import run_backtest as runner
import run_results as results
from test_strategy_adapter import panel_at, spec_for


def fill(day, side, quantity, notional, *, lot="a", order=None, fee="5"):
    return {"date": day, "side": side, "quantity": quantity, "notional": str(notional),
            "lot_id": lot, "order_id": order or day + side + lot, "security_id": "s",
            "fees": {"commission": fee}}


def bonus(day="2024-01-04"):
    return {"date": day, "bonus": [{"event_id": "bonus", "security_id": "s", "shares": 20,
             "created_lots": [{"lot_id": "b", "parent_lot_id": "a", "quantity": 20}]}]}


def dividend(day="2024-01-04"):
    return {"date": day, "cash": [{"event_id": "cash", "security_id": "s", "gross": "100",
            "tax": "20", "amount": "80", "entitled_lots": [
                {"lot_id": "a", "gross": "100", "tax": "20", "amount": "80"}]}],
            "paid": [{"event_id": "cash", "amount": "80"}]}


def test_partial_sale_is_not_closed_and_fees_are_included():
    trades = [fill("2024-01-02", "buy", 100, 1000), fill("2024-01-03", "sell", 40, 440)]
    account = {"lots": [{"lot_id": "a", "security_id": "s", "quantity": 60}]}
    actual = results.position_results(trades, [], account)
    assert actual["closed"] == []
    assert actual["open"][0]["fees"] == "10"
    trades.append(fill("2024-01-04", "sell", 60, 660))
    actual = results.position_results(trades, [], {"lots": []})
    assert actual["closed"][0]["net_pnl"] == "85"


@pytest.mark.parametrize("legacy", [False, True])
def test_one_order_can_have_distinct_daily_fills_without_losing_duplicate_detection(legacy):
    trades = [fill("2024-01-02", "buy", 1000, 10000, order="entry")]
    trades += [fill(day, "sell", quantity, quantity * 10, order="continuing-exit")
               for day, quantity in (("2024-01-03", 200), ("2024-01-05", 300),
                                     ("2024-01-08", 500))]
    if not legacy:
        for index, row in enumerate(trades):
            row["fill_id"] = "actual-fill-" + str(index)
    account = {"lots": [], "cash": "99980"}
    result = results.position_results(trades, [], account, initial_cash="100000")
    assert result["open"] == []
    assert len(result["closed"]) == 1
    closed = result["closed"][0]
    assert closed["sold_quantity"] == 1000
    assert closed["fees"] == "20" and closed["net_pnl"] == "-20"
    assert len(set(closed["fill_ids"])) == 4
    assert closed["order_ids"] == ["entry", "continuing-exit"]
    with pytest.raises(ValueError, match="成交编号重复"):
        results.position_results(trades + [deepcopy(trades[-1])], [], account,
                                 initial_cash="100000")


def test_bonus_stays_with_original_lot_until_all_descendants_sell():
    trades = [fill("2024-01-02", "buy", 100, 1000), fill("2024-01-03", "sell", 100, 1100)]
    actual = results.position_results(trades, [bonus()], {"lots": [
        {"lot_id": "b", "security_id": "s", "quantity": 20}]})
    assert actual["closed"] == []
    trades.append(fill("2024-01-05", "sell", 20, 180, lot="b"))
    actual = results.position_results(trades, [bonus(), dividend()], {"lots": [], "cash": "1345"}, initial_cash="1000")
    closed = actual["closed"][0]
    assert closed["close_date"] == "2024-01-05"
    assert closed["cash_distributions"] == "100"
    assert closed["dividend_tax"] == "20"
    assert closed["net_pnl"] == "345"
    assert closed["bonus_quantity"] == 20
    assert closed["lot_ids"] == ["a", "b"]


def test_dividend_after_original_sale_and_receivable_not_counted_twice():
    trades = [fill("2024-01-02", "buy", 100, 1000), fill("2024-01-03", "sell", 100, 950)]
    account = {"lots": [], "cash": "940", "receivables": {"cash": {"remaining_amount": "80"}}}
    actual = results.position_results(trades, [dividend()], account, initial_cash="1000")
    assert actual["closed"][0]["net_pnl"] == "20"
    assert actual["closed"][0]["close_date"] == "2024-01-03"
    assert acceptance.win_metrics(actual["closed"], "2024-01-02", "2024-01-04")["win_rate"] == 1


def test_registered_future_right_prevents_premature_closed_position():
    trades = [fill("2024-01-02", "buy", 100, 1000), fill("2024-01-03", "sell", 100, 1100)]
    account = {"lots": [], "rebuild_corporate": {"registrations": {"event": {"lots": [{"lot_id": "a"}]}}}}
    actual = results.position_results(trades, [], account)
    assert actual["closed"] == []
    assert actual["open"][0]["pending_registered_rights"] is True


def test_repeated_bonus_descendants_share_one_original_position():
    second = {"date": "2024-01-05", "bonus": [{"event_id": "bonus2", "security_id": "s", "shares": 2,
              "created_lots": [{"lot_id": "c", "parent_lot_id": "b", "quantity": 2}]}]}
    trades = [fill("2024-01-02", "buy", 100, 1000), fill("2024-01-06", "sell", 100, 900),
              fill("2024-01-06", "sell", 20, 180, lot="b"), fill("2024-01-06", "sell", 2, 18, lot="c")]
    actual = results.position_results(trades, [bonus(), second], {"lots": []})
    assert len(actual["closed"]) == 1
    assert actual["closed"][0]["net_pnl"] == "78"


@pytest.mark.parametrize("mutation", ["duplicate_fill", "oversell", "wrong_final", "missing_cash", "duplicate_cash"])
def test_broken_evidence_fails_closed(mutation):
    trades = [fill("2024-01-02", "buy", 100, 1000), fill("2024-01-03", "sell", 100, 1100)]
    events = [dividend()]
    account = {"lots": [], "cash": "1170"}
    if mutation == "duplicate_fill":
        trades.append(deepcopy(trades[1]))
    elif mutation == "oversell":
        trades[1]["quantity"] = 101
    elif mutation == "wrong_final":
        account["lots"] = [{"lot_id": "a", "security_id": "s", "quantity": 1}]
    elif mutation == "missing_cash":
        events = []
    else:
        events.append(deepcopy(events[0]))
    with pytest.raises(ValueError):
        results.position_results(trades, events, account, initial_cash="1000")


def test_official_cli_accepts_python_strategy_and_publishes_bound_manifest(tmp_path, capsys):
    panel = panel_at(tmp_path / "data", [10] * 5)
    spec = spec_for("python")
    spec["source"] = '''def evaluate(context, parameters, state):
    if context["phase"] == "position_management":
        return {"exits": [{"lot_id": lot["lot_id"], "quantity": lot["quantity"]} for lot in context["lots"]]}
    calls = state.get("calls", 0) + 1
    return {"candidates": [{"security_id": context["securities"][0], "target_weight": "0.2", "score": "1"}] if calls == 1 else [], "state": {"calls": calls}}
'''
    spec_path = tmp_path / "strategy.json"
    spec_path.write_text(json.dumps(spec))
    out = tmp_path / "out"
    report = runner.main(["--data", str(tmp_path / "data"), "--strategy", str(spec_path),
                          "--start", panel.calendar[0], "--end", panel.calendar[-1],
                          "--cash", "100000", "--tag", "test-manifest", "--out", str(out)])
    run = acceptance.load_run(out)
    manifest = run["manifest"]
    assert report["metrics"]["closed_positions"] == 1
    assert report["metrics"]["win_rate"] == 0
    assert manifest["origin"] == "synthetic"
    assert manifest["strategy_sha256"] == results.object_hash(json.loads((out / "resolved-strategy-test-manifest.json").read_text()))
    assert manifest["parameters"]["loaded_lqw_source"] == str(REBUILD.parents[1])
    assert run["metrics"]["total_return"] == 0
    assert manifest["closed_trades_complete"] is True
    for entry in manifest["files"].values():
        assert results.file_hash(out / entry["path"]) == entry["sha256"]


def test_failed_opening_exports_committed_fill_and_account_without_completion(tmp_path):
    panel = panel_at(tmp_path / "data", [10, 10.2, 10.4, 10.5, 10.6],
                     second=[10, 10.2, 10.4, 10.5, 10.6])
    # Both orders are valid at the signal close. Only the second opening
    # price is missing; the first order commits before partial_unknown.
    broken = (panel.arrays["sid"] == 1) & (panel.arrays["date"] == 3)
    panel.arrays["open"][broken] = 0
    np.savez_compressed(tmp_path / "data/bars.npz", **panel.arrays)
    spec_path = tmp_path / "strategy.json"
    spec_path.write_text(json.dumps(spec_for()))
    out = tmp_path / "out"
    out.mkdir()
    (out / "run_manifest.json").write_text('{"stale": true}')
    with pytest.raises(RuntimeError, match="execution unknown"):
        runner.main(["--data", str(tmp_path / "data"), "--strategy", str(spec_path),
                     "--start", panel.calendar[0], "--end", panel.calendar[-1],
                     "--cash", "100000", "--tag", "failed", "--out", str(out)])
    assert not (out / "run_manifest.json").exists()
    failure = json.loads((out / "run_failure.json").read_text())
    receipt = failure["execution_receipt"]
    assert receipt["status"] == "partial_unknown"
    fills = [json.loads(line) for line in (out / "trades-failed.jsonl").read_text().splitlines()]
    assert len(fills) == 1 and fills[0]["fill_id"] == receipt["fills"][0]["fill_id"]
    assert fills[0]["quantity"] == 1900
    account = json.loads((out / "final-account-failed.json").read_text())
    assert account == receipt["account"]
    assert Decimal(account["cash"]) == Decimal("80050.00")
    assert sum(lot["quantity"] for lot in account["lots"]) == 1900
    summary = json.loads((out / "summary-failed.json").read_text())
    assert summary["run_complete"] is False and summary["fills"] == 1
    assert summary["sessions"] == 3 and summary["requested_sessions"] == 5
    assert (out / "corporate-failed.jsonl").exists()
    assert not (out / "report-failed.json").exists()


def test_joinquant_profile_is_explicit_and_native_input_is_unchanged(tmp_path):
    panel = panel_at(tmp_path / "data", [10] * 3)
    panel.meta["rules"][0].update(buy_min=200, buy_step=1, sell_step=1, sell_min=200)
    before = deepcopy(panel.meta["rules"])
    args = runner.argument_parser().parse_args(["--jq-parity", "--quantity-mode", "jq_100"])
    modified, spec, config, fast = runner.resolve_configuration(args, panel)
    assert args.dividend_tax == "jq"
    assert spec["execution"]["slippage_bps"] == "7.5"
    assert modified.meta["rules"][0]["buy_min"] == 200
    assert modified.meta["rules"][0]["buy_step"] == 100
    assert modified.meta["rules"][0]["stamp_tax_sell"] == "0.0005"
    assert panel.meta["rules"] == before
    assert config["corporate_profile"] == "joinquant_fixed20"
    assert config["quantity_mode"] == "jq_100"
    assert config["fill_model"] == "capped" and config["participation"] == "1"
    assert fast is True


@pytest.mark.parametrize("flags, model, participation", [
    ([], "full", None),
    (["--fill-model", "capped"], "capped", "0.05"),
    (["--jq-parity", "--participation", "0.2"], "capped", "0.2"),
    (["--jq-parity", "--fill-model", "full"], "full", None),
])
def test_liquidity_profile_keeps_explicit_assumptions(tmp_path, flags, model, participation):
    panel = panel_at(tmp_path / "data", [10] * 3)
    args = runner.argument_parser().parse_args(flags)
    _, _, config, _ = runner.resolve_configuration(args, panel)
    assert config["fill_model"] == model and config["participation"] == participation


@pytest.mark.parametrize("flags", [["--jq-parity", "--zero-costs"], ["--jq-parity", "--dividend-tax", "none"]])
def test_contradictory_execution_flags_cannot_silently_override(tmp_path, flags):
    panel = panel_at(tmp_path / "data", [10] * 3)
    with pytest.raises(ValueError):
        runner.resolve_configuration(runner.argument_parser().parse_args(flags), panel)


def test_report_includes_opening_cash_in_drawdown():
    actual = runner.metrics([{"date": "2024-01-02", "equity": "90"},
                             {"date": "2024-01-03", "equity": "95"}], initial_cash="100")
    assert actual["max_drawdown"] == pytest.approx(.1)
    assert actual["total_return"] == pytest.approx(-.05)


def test_same_tag_parallel_runs_keep_separate_accounts(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    panel = panel_at(tmp_path / "data", [10, 11, 12, 13, 14])
    strategy = tmp_path / "strategy.json"
    strategy.write_text(json.dumps(spec_for("price_above_ma")))

    def run(cash):
        out = tmp_path / str(cash)
        runner.main(["--data", str(tmp_path / "data"), "--strategy", str(strategy),
                     "--start", panel.calendar[0], "--end", panel.calendar[-1],
                     "--cash", str(cash), "--tag", "same-name", "--out", str(out)])
        account = json.loads((out / "final-account-same-name.json").read_text())
        fills = [json.loads(row) for row in (out / "trades-same-name.jsonl").read_text().splitlines()]
        expected = Decimal(cash)
        for fill_row in fills:
            fees = sum(Decimal(value) for value in fill_row["fees"].values())
            expected += (Decimal(fill_row["notional"]) if fill_row["side"] == "sell"
                         else -Decimal(fill_row["notional"])) - fees
        assert Decimal(account["cash"]) == expected
        assert (out / "run_manifest.json").is_file()
        databases = list((out / "account-workspace").glob("*/workspace.sqlite3"))
        assert len(databases) == 1
        return databases[0], sum(row["quantity"] for row in fills if row["side"] == "buy")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(run, [100000, 200000]))
    assert first[0] != second[0]
    assert 0 < first[1] < second[1]
