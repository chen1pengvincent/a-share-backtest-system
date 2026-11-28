"""Exercise the actual frozen worker, then migrate and replay with no network tasks."""
from pathlib import Path
import argparse
import json
import os
import subprocess
import sys
import time
import uuid

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from lqw.store import Store
from lqw.build_info import build_identity
from lqw.detail_store import DetailReader

parser = argparse.ArgumentParser()
parser.add_argument("--app", type=Path, default=root / "dist/Local Quant Workbench.app")
parser.add_argument("--report", type=Path, default=root / "evidence/final-bundle-smoke.json")
args = parser.parse_args()
args.app = args.app.resolve()
args.report = args.report.resolve()
executable = args.app / "Contents/MacOS/LocalQuantWorkbench"
workspace = root / "workspaces" / ("最终安装 验证-" + uuid.uuid4().hex[:8])
evidence = {"app": str(args.app), "workspace": str(workspace), "network_tasks": False,
            "physical_clean_machine": False, "second_mac": False, "steps": []}
source_sha256 = build_identity()["source_sha256"]
evidence["expected_source_sha256"] = source_sha256
env = {key: value for key, value in os.environ.items() if key in {"HOME", "TMPDIR", "LANG", "USER", "LOGNAME"}}
env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"

def invoke(*arguments):
    started = time.monotonic()
    done = subprocess.run([str(executable), *map(str, arguments)], env=env, cwd="/private/tmp",
                          capture_output=True, text=True, timeout=120)
    evidence["steps"].append({"arguments": list(map(str, arguments)), "exit_code": done.returncode,
                              "seconds": round(time.monotonic() - started, 3)})
    if done.returncode:
        raise RuntimeError("Frozen entry failed; see return code in report")
    return done

def task(store, kind, payload):
    record = store.enqueue(kind, payload)
    invoke("--workspace", store.root, "--worker", "--once", "--no-browser")
    record = store.task(record["id"])
    assert record["status"] == "succeeded", (kind, record["status"], record.get("error"))
    if kind in {"backtest", "replay", "labels", "rolling"}:
        provenance = store.get_document(record["result"]["id"])["provenance"]
        assert provenance["packaged"] is True
        assert provenance["source_sha256"] == source_sha256, "The frozen app is not the source version under acceptance"
    evidence["steps"][-1].update(task_id=record["id"], kind=kind, status=record["status"])
    return record["result"]


def checked_details(store, result):
    """Read the published, hashed artifact; absent inline arrays cannot pass."""
    tables = {"signals", "orders", "fills", "ledger", "equity_curve", "closed_trades", "open_trades"}
    assert result["manifest"]["detail_mode"] == "artifact"
    assert set(result["detail_counts"]) == tables
    assert all(type(count) is int and count >= 0 for count in result["detail_counts"].values())
    refs = result["detail_refs"]
    reader = DetailReader(store.root / "research-details", refs["detail_id"])
    assert reader.verify() == refs
    registered = store.get_document(refs["detail_id"])
    assert registered["kind"] == "research_detail"
    assert {key: registered[key] for key in refs} == refs
    assert set(reader.tables) == {table for table, count in result["detail_counts"].items() if count}
    assert {table: reader.tables.get(table, {}).get("rows", 0) for table in tables} == result["detail_counts"]
    for table in tables - {"equity_curve"}:
        assert table not in result, "Rolling details must remain in their verified artifact"
    assert len(result["equity_curve"]) == result["detail_counts"]["equity_curve"]
    for detailed, compact in zip(reader.iter_rows("equity_curve"), result["equity_curve"], strict=True):
        assert {key: value for key, value in detailed.items() if key != "positions"} == compact
    return reader


def checked_rolling(store, run_id, *, degenerate):
    """The five-year fixed fixture has five primary accounts and ten events."""
    document = store.get_document(run_id)
    result = document["result"]
    assert result["status"] == "completed"
    assert result["evidence"] == "synthetic"
    assert len(result["folds"]) == 1 and result["folds"][0]["test_year"] == 2016
    budget = result["budget"]
    for key in ("planned_primary_runs", "attempted_primary_runs", "completed_primary_runs"):
        assert budget[key] == 5, (key, budget[key])
    for key in ("planned_account_runs", "completed_account_runs"):
        assert budget[key] == 20, (key, budget[key])
    for key in ("planned_continuous_primary_runs", "completed_continuous_primary_runs"):
        assert budget[key] == 2, (key, budget[key])
    for key in ("planned_fit_runs", "attempted_fit_runs", "completed_fit_runs"):
        assert budget[key] == 0, (key, budget[key])
    attempts = result["attempts"]
    assert len(attempts) == 5
    assert [(item["attempt_index"], item["phase"], item["candidate_id"]) for item in attempts] == [
        (0, "tune", "ma"), (1, "test", "baseline"), (2, "test", "ma"),
        (3, "continuous_test", "baseline"), (4, "continuous_test", "ma")]
    events = [item for item in store.documents("rolling_trial") if item["task_id"] == document["task_id"]]
    assert len(events) == 10
    indexed = {(item["attempt"]["attempt_index"], item["attempt"]["status"]): item for item in events}
    assert set(indexed) == {(index, status) for index in range(5) for status in ("running", "completed")}
    details = []
    for attempt in attempts:
        assert attempt["status"] == "completed" and attempt["result"]["accounting_validated"] is True
        assert indexed[(attempt["attempt_index"], "completed")]["attempt"] == attempt
        assert "result" not in indexed[(attempt["attempt_index"], "running")]["attempt"]
        for status in ("running", "completed"):
            provenance = indexed[(attempt["attempt_index"], status)]["provenance"]
            assert provenance["packaged"] is True and provenance["source_sha256"] == source_sha256
        reader = checked_details(store, attempt["result"])
        orders, fills = list(reader.iter_rows("orders")), list(reader.iter_rows("fills"))
        assert len(orders) == attempt["result"]["detail_counts"]["orders"]
        assert len(fills) == attempt["result"]["detail_counts"]["fills"]
        if degenerate:
            assert orders and not fills and attempt["result"]["metrics"]["total_return"] == 0
            assert {order["status"] for order in orders} == {"rejected"}
            assert {order["reason"] for order in orders} == {"prior_day_volume_cap"}
        details.append({"attempt_index": attempt["attempt_index"], "phase": attempt["phase"],
                        "candidate_id": attempt["candidate_id"], "detail_id": reader.identity,
                        "counts": attempt["result"]["detail_counts"]})
    continuous = result["continuous_accounts"]
    assert continuous["status"] == "completed" and continuous["account_mode"] == "continuous_capital"
    assert continuous["initial_reset_count"] == 1 and continuous["year_boundary_cost_included"] is True
    assert continuous["forced_year_end_liquidation"] is False
    assert continuous["runs"] == {"baseline": 3, "ma": 4}
    assert continuous["dates"] == result["folds"][0]["account_dates"]["test"]
    assert len(continuous["dates"]) == 261
    assert continuous["summary"] == [{"id": name, "metrics": attempts[index]["result"]["metrics"],
                                        "observations": 261} for name, index in continuous["runs"].items()]
    if degenerate:
        assert result["statistics"]["status"] == "blocked"
        assert result["statistics"]["reason"] == "DEGENERATE_DIFFERENCE"
        assert result["statistics"]["significance_available"] is False
    else:
        assert result["statistics"]["status"] == "completed"
        assert sum(item["counts"]["fills"] for item in details) > 0
    return {"run_id": run_id, "folds": 1, "primary_accounts": 5, "account_runs": 20,
            "continuous_accounts": 2, "saved_trial_events": len(events),
            "detail_artifacts": details, "statistics": result["statistics"]}

try:
    doctor = invoke("--workspace", workspace, "--doctor", "--no-browser")
    evidence["environment"] = json.loads(doctor.stdout)
    store = Store(workspace)
    demo = task(store, "demo", {})
    result = task(store, "backtest", {"strategy_id": demo["strategy_ids"][0],
                                      "snapshot_id": demo["snapshot_id"], "parameters": {}})
    original = store.get_document(result["id"])
    evidence["account"] = {"run_id": original["id"], "evidence": original["evidence"],
                           "provenance": original["provenance"],
                           "ledger_rows": len(original["result"]["ledger"])}
    replay = task(store, "replay", {"run_id": original["id"]})
    evidence["replay_before_export"] = store.get_document(replay["id"])["result"]
    assert evidence["replay_before_export"]["exact_match"] is True
    labels = task(store, "labels", {"snapshot_id": demo["snapshot_id"], "as_of": "2016-12-30", "anchor_start": "2016-12-01", "anchor_end": "2016-12-30"})
    label_result = store.get_document(labels["id"])["result"]
    evidence["labels"] = {key: value for key, value in label_result.items() if key != "rows"}
    protocol = {"family_id": "bundle-smoke", "baseline": {"id": "baseline", "strategy": {"kind": "constant_weight", "weights": {"DEMO_SH": "0.5"}}},
        "candidates": [{"id": "ma", "strategy": {"kind": "moving_average", "lookback": 20, "weights": {"DEMO_SH": "0.5"}}, "parameter_grid": {}}],
        "execution": {"initial_cash": "1000000", "commission_rate": "0.0003", "minimum_commission": "5", "slippage_bps": "10", "max_participation": "0.01"},
        "training_mode": "fixed_no_fit", "selection": {"metric": "total_return", "tie_break": "grid_order"},
        "label_horizons": [1, 3, 5, 7, 10], "budget": {"max_candidates": 10, "max_parameter_variants": 30, "max_account_runs": 200},
        "statistics": {"bootstrap_samples": 9999, "time_series_assumptions_confirmed": True}}
    rolling = task(store, "rolling", {"snapshot_id": demo["snapshot_id"], "protocol": protocol})
    # This deliberately large one-security order is rejected by the frozen
    # prior-day volume cap. Preserve the negative case; do not relax the engine.
    evidence["degenerate_rolling"] = checked_rolling(store, rolling["id"], degenerate=True)
    evidence["degenerate_rolling"]["explanation"] = "All single-security orders exceed the unchanged prior-day volume cap; no significance is available."
    # A separate, pre-existing three-security UI fixture exercises packaged
    # statistical dependencies. There is no assertion that its p-value passes.
    protocol = json.loads(json.dumps(protocol))
    protocol["family_id"] = "bundle-three-security-integration-fixture"
    for strategy in [protocol["baseline"]["strategy"], protocol["candidates"][0]["strategy"]]:
        strategy["weights"] = {"DEMO_SH": "0.3", "DEMO_SZ": "0.3", "DEMO_BJ": "0.3"}
    rolling = task(store, "rolling", {"snapshot_id": demo["snapshot_id"], "protocol": protocol})
    evidence["rolling"] = checked_rolling(store, rolling["id"], degenerate=False)
    assert len(store.documents("rolling_trial")) == 20
    evidence["saved_trial_events_total"] = 20
    exported = task(store, "export", {})
    evidence["export"] = exported
    imported = task(store, "import", {"path": exported["path"]})
    evidence["import"] = imported
    restored = Store(imported["path"])
    assert restored.meta("instance_id") != store.meta("instance_id")
    assert restored.meta("settings")["schedule_enabled"] is False
    assert restored.meta("credentials_require_setup") is True
    replay = task(restored, "replay", {"run_id": original["id"]})
    evidence["replay_after_import"] = restored.get_document(replay["id"])["result"]
    assert evidence["replay_after_import"]["exact_match"] is True
    assert restored.documents("rolling_trial") == store.documents("rolling_trial")
    assert checked_rolling(restored, evidence["degenerate_rolling"]["run_id"], degenerate=True) == {
        key: value for key, value in evidence["degenerate_rolling"].items() if key != "explanation"}
    assert checked_rolling(restored, evidence["rolling"]["run_id"], degenerate=False) == evidence["rolling"]
    evidence["restored_detail_artifacts_verified"] = True
    evidence["status"] = "passed"
finally:
    evidence.setdefault("status", "failed")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
print(json.dumps({"status": evidence["status"], "workspace": str(workspace), "steps": len(evidence["steps"])}))
