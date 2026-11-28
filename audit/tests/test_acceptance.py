"""Acceptance must reject missing evidence and measure the agreed outcomes."""
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rebuild"))
import acceptance as a
import parity_compare as p
import parity_final2 as h


def write_run(root, origin, *, values=(100, 110, 105), pnl="1", closed=True, **changes):
    root.mkdir()
    calendar = ["2023-01-03", "2023-01-04", "2023-01-05"]
    daily = root / "daily.jsonl"
    daily.write_text("".join(json.dumps({"date": day, "equity": str(value)}) + "\n"
                             for day, value in zip(calendar, values)))
    manifest = {"run_id": root.name, "origin": origin, "execution_mode": "independent",
                "initial_cash": "100", "start": calendar[0], "end": calendar[-1], "calendar": calendar,
                "files": {"daily": {"path": daily.name, "sha256": a.digest(daily.read_bytes())}},
                "win_rate_rule": a.WIN_RATE_RULE, "closed_trades_complete": True,
                "position_grouping": "acquisition_lot_with_bonus_descendants_v1",
                **{key: "a" * 64 for key in ("strategy_sha256", "execution_config_sha256", "data_sha256", "code_sha256")}}
    if closed:
        trades = root / "closed.jsonl"
        trades.write_text(json.dumps({"position_id": "p1", "open_date": calendar[0], "close_date": calendar[1],
                                     "buy_notional": "100", "sell_notional": str(Decimal(100) + Decimal(pnl)),
                                     "fees": "0", "cash_distributions": "0", "dividend_tax": "0", "net_pnl": pnl}) + "\n")
        manifest["files"]["closed_trades"] = {"path": trades.name, "sha256": a.digest(trades.read_bytes())}
    fills = root / "trades.jsonl"
    fills.write_text("\n".join(json.dumps({"fill_id": str(i), "date": calendar[i], "code": "600001.SH",
                                         "side": side, "quantity": 100}) for i, side in enumerate(("buy", "sell"))) + "\n")
    manifest["files"]["trades"] = {"path": fills.name, "sha256": a.digest(fills.read_bytes())}
    manifest.update(changes)
    (root / "run_manifest.json").write_text(json.dumps(manifest))
    return root


def refresh_file(root, key, text):
    manifest = json.loads((root / "run_manifest.json").read_text())
    path = root / manifest["files"][key]["path"]
    path.write_text(text)
    manifest["files"][key]["sha256"] = a.digest(path.read_bytes())
    (root / "run_manifest.json").write_text(json.dumps(manifest))


def test_comparator_rejects_missing_day_and_extra_trade():
    assert not p.compare({"d1": 100, "d2": 110}, {"d1": 100}, 1e-5)["pass"]
    trade = ("d1", "600000", "buy", 100)
    assert not p.match_trades([trade], [trade, trade], .99)["pass"]
    assert not p.match_trades([], [], .99)["pass"]


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_comparator_rejects_invalid_nav(value):
    assert not p.compare({"d1": value}, {"d1": value}, 1e-5)["pass"]


def test_selftest_starts_with_clean_control():
    trade = ("d1", "600000", "buy", 100)
    assert p.selftest({"d1": 100}, {"d1": 200}, [trade], 0)["pass"]


def test_historical_fail_is_not_labelled_pass():
    result, _ = h.reconcile({"2023-01-01": Decimal(100)}, {"2023-01-01": Decimal(101)}, {}, {})
    assert not result["pass"]
    assert result["verdict"] == "HISTORICAL_RECONCILIATION_FAIL"
    assert result["independent_acceptance"] is False


def test_historical_missing_day_fails():
    result, _ = h.reconcile({"2023-01-01": Decimal(100)},
                            {"2023-01-01": Decimal(100), "2023-01-02": Decimal(100)}, {}, {})
    assert not result["pass"]
    assert result["missing_local_days"] == ["2023-01-02"]


def test_metrics_use_opening_cash_including_first_day_loss():
    actual = a.nav_metrics({"d1": Decimal(90), "d2": Decimal(95)}, Decimal(100))
    assert actual == {"total_return": Decimal("-0.05"), "max_drawdown": Decimal("0.1")}


def test_independent_equal_runs_pass(tmp_path):
    local = write_run(tmp_path / "local", "tushare")
    ref = write_run(tmp_path / "ref", "joinquant")
    result = a.compare_runs(local, ref)
    assert result["pass"]
    assert result["metrics"]["total_return"]["local"] == "0.05"
    assert result["tolerances_percentage_points"] == {"total_return": "0.1", "max_drawdown": "0.1", "win_rate": "0.5"}


@pytest.mark.parametrize("field,value", [("date", "2023-01-05"), ("quantity", 200),
                                       ("side", "sell"), ("code", "600002.SH")])
def test_metric_equality_cannot_hide_different_trades(tmp_path, field, value):
    local = write_run(tmp_path / "local", "tushare")
    ref = write_run(tmp_path / "ref", "joinquant")
    fills = [json.loads(line) for line in (ref / "trades.jsonl").read_text().splitlines()]
    fills[0][field] = value
    refresh_file(ref, "trades", "\n".join(json.dumps(row) for row in fills) + "\n")
    result = a.compare_runs(local, ref)
    assert result["verdict"] == "FAIL" and not result["trades"]["pass"]
    assert all(row["pass"] for row in result["metrics"].values())


def test_return_threshold_is_percentage_points_and_inclusive(tmp_path):
    local = write_run(tmp_path / "local", "tushare", values=(100, 100, "100.1"))
    ref = write_run(tmp_path / "ref", "joinquant", values=(100, 100, 100))
    assert a.compare_runs(local, ref)["pass"]
    daily = (local / "daily.jsonl").read_text().replace("100.1", "100.10001")
    refresh_file(local, "daily", daily)
    assert a.compare_runs(local, ref)["verdict"] == "FAIL"


def test_drawdown_checks_path_not_just_terminal_value(tmp_path):
    local = write_run(tmp_path / "local", "tushare", values=(100, 90, 100))
    ref = write_run(tmp_path / "ref", "joinquant", values=(100, 100, 100))
    result = a.compare_runs(local, ref)
    assert result["metrics"]["total_return"]["pass"]
    assert not result["metrics"]["max_drawdown"]["pass"]
    assert not result["pass"]


def test_win_rate_affects_acceptance(tmp_path):
    local = write_run(tmp_path / "local", "tushare", pnl="0")
    ref = write_run(tmp_path / "ref", "joinquant", pnl="1")
    result = a.compare_runs(local, ref)
    assert result["verdict"] == "FAIL"
    assert result["metrics"]["win_rate"]["difference_percentage_points"] == "100"


@pytest.mark.parametrize("changes", [{"execution_mode": "order_replay"}, {"origin": "joinquant"},
                                      {"postprocessed": True}, {"initial_cash": "200"},
                                      {"strategy_sha256": "b" * 64}, {"execution_config_sha256": "b" * 64},
                                      {"position_grouping": "each_sale"}, {"position_grouping": ""},
                                      {"closed_trades_complete": False}, {"win_rate_rule": "unknown"}])
def test_wrong_provenance_or_inconsistent_rules_cannot_pass(tmp_path, changes):
    local = write_run(tmp_path / "local", "tushare", **changes) if "origin" not in changes else write_run(tmp_path / "local", "joinquant")
    ref = write_run(tmp_path / "ref", "joinquant")
    result = a.compare_runs(local, ref)
    assert not result["pass"] and result["issues"]


def test_missing_win_evidence_is_incomplete(tmp_path):
    local = write_run(tmp_path / "local", "tushare", closed=False)
    ref = write_run(tmp_path / "ref", "joinquant")
    result = a.compare_runs(local, ref)
    assert result["verdict"] == "INCOMPLETE"
    assert result["metrics"]["win_rate"]["local"] is None


def test_file_changed_after_manifest_is_rejected(tmp_path):
    local = write_run(tmp_path / "local", "tushare")
    ref = write_run(tmp_path / "ref", "joinquant")
    (local / "daily.jsonl").write_text("{}\n")
    assert "哈希不一致" in a.compare_runs(local, ref)["issues"][0]


@pytest.mark.parametrize("mutation", ["missing", "tampered"])
def test_all_manifest_evidence_is_verified_as_raw_bytes(tmp_path, mutation):
    local = write_run(tmp_path / "local", "tushare")
    ref = write_run(tmp_path / "ref", "joinquant")
    original = local / "source-evidence.bin"
    original.write_bytes(b"\x00\xfforiginal evidence\n")
    manifest = json.loads((local / "run_manifest.json").read_text())
    manifest["files"]["source_evidence"] = {"path": original.name, "sha256": a.digest(original.read_bytes())}
    (local / "run_manifest.json").write_text(json.dumps(manifest))
    assert a.compare_runs(local, ref)["pass"]
    if mutation == "missing":
        original.unlink()
    else:
        original.write_bytes(b"\x00\xffchanged evidence\n")
    result = a.compare_runs(local, ref)
    assert not result["pass"]
    assert result["verdict"] == "INCOMPLETE"
    assert original.name in result["issues"][0]


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "nan"])
def test_new_run_rejects_missing_duplicate_and_invalid_daily_rows(tmp_path, mutation):
    local = write_run(tmp_path / "local", "tushare")
    ref = write_run(tmp_path / "ref", "joinquant")
    rows = (local / "daily.jsonl").read_text().splitlines()
    if mutation == "missing":
        rows.pop()
    elif mutation == "duplicate":
        rows.append(rows[-1])
    else:
        rows[0] = rows[0].replace('"100"', '"NaN"')
    refresh_file(local, "daily", "\n".join(rows) + "\n")
    assert not a.compare_runs(local, ref)["pass"]


def test_incorrect_closed_profit_rejected(tmp_path):
    local = write_run(tmp_path / "local", "tushare")
    ref = write_run(tmp_path / "ref", "joinquant")
    rows = (local / "closed.jsonl").read_text().replace('"net_pnl": "1"', '"net_pnl": "2"')
    refresh_file(local, "closed_trades", rows)
    result = a.compare_runs(local, ref)
    assert not result["pass"] and "不相符" in result["issues"][0]


def test_acceptance_cli_failure_exit_and_machine_report(tmp_path):
    out = tmp_path / "result.json"
    code = a.main(["--local-run", str(tmp_path / "missing"), "--reference-run", str(tmp_path / "missing2"), "--output", str(out)])
    assert code == 2
    assert json.loads(out.read_text())["pass"] is False


def test_legacy_comparator_failure_exit(tmp_path):
    (tmp_path / "nav.csv").write_text("time,returns\n2023-01-03,0\n2023-01-04,0\n")
    (tmp_path / "orders.csv").write_text("action,filled,match_time,security,status\nopen,100,2023-01-03,600000.XSHG,done\n")
    (tmp_path / "daily-x.jsonl").write_text('{"date":"2023-01-03","equity":"100"}\n')
    (tmp_path / "trades-x.jsonl").write_text('{"date":"2023-01-03","security_id":"CN_A_SH_600000_19900101","side":"buy","quantity":100}\n')
    code = p.main(["--tag", "x", "--nav", str(tmp_path / "nav.csv"), "--orders", str(tmp_path / "orders.csv"),
                   "--initial-cash", "100", "--out-dir", str(tmp_path), "--output", str(tmp_path / "result.json")])
    assert code == 2
