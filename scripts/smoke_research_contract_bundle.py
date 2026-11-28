"""Exercise research objectives, risk gates and fixed Python in the actual app.

The driver prepares a fixed synthetic fixture, enqueues jobs and verifies saved
results. All strategy execution, fitting and accounts run in the frozen worker.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from lqw.store import Store, digest
from seed_frozen_ui import fixture, protocol, checked_details


PYTHON_SOURCE = '''class HoldingStrategy:
    def __init__(self, parameters):
        self.weight = parameters["weight"]
        self.decisions = 0
    def on_close(self, context):
        self.decisions += 1
        if self.decisions > 1:
            return TargetPortfolio(rebalance=False)
        return TargetPortfolio({"A": self.weight})
def create_strategy(parameters):
    return HoldingStrategy(parameters)
'''


def python_config(weight):
    return {"kind": "python", "trusted_code_ack": True, "source": PYTHON_SOURCE,
            "price_basis": "raw", "warmup": 1, "history_window": 1,
            "required_fields": ["close"], "availability": "after_publication",
            "universe": ["A"], "parameters": {"weight": weight}}


def mixed_protocol():
    value = protocol()
    value["family_id"] = "packaged-research-contract-mixed-v1"
    value["baseline"] = {"id": "python-hold", "strategy": python_config(".4")}
    value["candidates"].insert(0, {"id": "python-candidate", "strategy": python_config(".6"),
                                    "parameter_grid": {"parameters/weight": [".6", ".8"]}})
    value["selection"] = {"metric": "max_drawdown", "direction": "minimize", "tie_break": "grid_order"}
    value["risk_constraints"] = {"max_drawdown_lte": "0.9"}
    # Intentionally unmet, fixed before execution. Failure must not remove a
    # candidate from the statistical family or turn into automatic adoption.
    value["adoption_criteria"] = {"min_total_return": "10", "max_drawdown_lte": "0.9"}
    return value


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", type=Path, default=ROOT / "dist/Local Quant Workbench.app")
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/round2/research-contract-bundle-smoke.json")
    args = parser.parse_args()
    app, report = args.app.resolve(), args.report.resolve()
    report.parent.mkdir(parents=True, exist_ok=True)
    if report.exists():
        shutil.copy2(report, report.with_name(report.stem + "-previous-" + str(time.time_ns()) + ".json"))
    expected = build_identity()["source_sha256"]
    executable = app / "Contents/MacOS/LocalQuantWorkbench"
    workspace = ROOT / "workspaces" / ("最终研究合同合成验收-" + uuid.uuid4().hex[:10])
    evidence = {"schema": "lqw-frozen-research-contract-smoke-v1", "status": "running",
        "app": str(app), "workspace": str(workspace), "expected_source_sha256": expected,
        "evidence": "synthetic", "network_requests": 0, "keychain_accesses": 0,
        "automatic_adoption": False, "driver_executes_strategies_or_accounts": False, "steps": []}
    def save():
        report.write_text(json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    save()
    try:
        manifest = json.loads((app / "Contents/Resources/build-manifest.json").read_text())
        assert manifest["packaged"] is True and manifest["source_sha256"] == expected
        evidence.update(manifest=manifest, executable_sha256=hashlib.sha256(executable.read_bytes()).hexdigest())
        save()
        store = Store(workspace)
        store.set_meta("credentials_require_setup", True)
        raw = fixture()
        snapshot = store.publish_snapshot(raw)
        env = {key: value for key, value in os.environ.items() if key in {"HOME", "TMPDIR", "LANG", "USER", "LOGNAME"}}
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        def task(target, kind, payload, expected_status="succeeded"):
            queued = target.enqueue(kind, payload)
            command = [str(executable), "--workspace", str(target.root), "--worker", "--once", "--no-browser"]
            started = time.monotonic()
            log_path = report.with_name(report.stem + "-" + queued["id"] + ".log")
            try:
                done = subprocess.run(command, env=env, cwd="/private/tmp", capture_output=True, text=True, timeout=900)
            except subprocess.TimeoutExpired as exc:
                chunks = [chunk.decode(errors="replace") if isinstance(chunk, bytes) else (chunk or "")
                          for chunk in (exc.stdout, exc.stderr)]
                log_path.write_text("STDOUT\n" + chunks[0] + "\nSTDERR\n" + chunks[1])
                evidence["steps"].append({"task_id": queued["id"], "kind": kind, "driver_status": "timeout",
                    "elapsed_seconds": time.monotonic() - started, "worker_log": str(log_path)})
                save()
                raise
            log_path.write_text("STDOUT\n" + done.stdout + "\nSTDERR\n" + done.stderr)
            terminal = target.task(queued["id"])
            step = {"task_id": queued["id"], "kind": kind, "exit_code": done.returncode,
                    "status": terminal["status"], "elapsed_seconds": time.monotonic() - started,
                    "worker_log": str(log_path)}
            evidence["steps"].append(step); save()
            assert done.returncode == 0 and terminal["status"] == expected_status, step
            if kind == "rolling":
                document = target.get_document(terminal["result"]["id"])
                assert document["provenance"] == manifest
                return document
            return terminal["result"]

        submitted = mixed_protocol()
        evidence["submitted_protocols"] = {"mixed": {"value": submitted, "sha256": digest(submitted)}}
        save()
        document = task(store, "rolling", {"snapshot_id": snapshot["id"], "protocol": submitted})
        result = document["result"]
        family = [candidate["id"] for candidate in submitted["candidates"]]
        assert result["status"] == "completed" and result["candidate_family"] == family
        assert [fold["test_year"] for fold in result["folds"]] == [2016, 2017]
        assert result["budget"]["completed_fit_runs"] == 4
        assert len(result["registered_variants"]) == 4
        assert result["budget"]["completed_primary_runs"] == result["budget"]["planned_primary_runs"] == 17
        assert result["budget"]["completed_account_runs"] == result["budget"]["planned_account_runs"]
        assert len(result["attempts"]) == 21
        trial_events = [event for event in store.documents("rolling_trial") if event["task_id"] == document["task_id"]]
        indexed_events = {(event["attempt"]["attempt_index"], event["attempt"]["status"]): event for event in trial_events}
        assert len(trial_events) == len(indexed_events) == 42
        assert set(indexed_events) == {(i, state) for i in range(21) for state in ("running", "completed")}
        for attempt in result["attempts"]:
            number = attempt["attempt_index"]
            assert indexed_events[number, "completed"]["attempt"] == attempt
            assert "result" not in indexed_events[number, "running"]["attempt"]
            assert indexed_events[number, "completed"]["provenance"] == manifest
            assert indexed_events[number, "running"]["provenance"] == manifest
        assessments = result["adoption_assessment"]
        assert assessments["account_mode"] == "continuous_capital"
        assert {row["candidate_id"] for row in assessments["candidates"]} == set(family)
        assert all(row["status"] == "failed" and row["meets_criteria"] is False for row in assessments["candidates"])
        assert set(result["out_of_sample"]["candidates"]) == set(family)
        statistics = result["statistics"]
        # This already-frozen varying-price fixture must execute the complete
        # two-candidate family. No low p-value or rejection is required.
        assert statistics["status"] == "completed" and statistics["significance_available"] is True
        assert statistics["protocol"]["candidate_family"] == family
        assert statistics["family_size"] == len(family) == 2
        assert [row["candidate"] for row in statistics["candidates"]] == family
        assert statistics["protocol"]["multiple_testing"] == "holm"
        assert statistics["protocol"]["bootstrap_samples"] == 9999
        assert statistics["protocol"]["seed"] == 20261004
        assert statistics["protocol"]["block_length"] == 20
        assert statistics["protocol"]["sensitivity_blocks"] == [10, 40]
        accounts = []
        for attempt in result["attempts"]:
            if attempt["phase"] != "train":
                reader = checked_details(store, attempt["result"])
                accounts.append({"attempt_index": attempt["attempt_index"], "phase": attempt["phase"],
                    "candidate_id": attempt["candidate_id"], "detail_id": reader.identity,
                    "detail_counts": attempt["result"]["detail_counts"]})
        for fold in result["folds"]:
            for name in family:
                selection = fold["selection"][name]
                assert len(selection["scores"]) == 2
                assert {row["variant_id"] for row in selection["scores"]} == {
                    row["variant_id"] for row in result["registered_variants"] if row["candidate_id"] == name}
                eligible = [row for row in selection["scores"] if row["eligible"]]
                best = min(eligible, key=lambda row: (Decimal(row["objective_value"]), row["grid_index"]))
                assert selection["selected_variant_id"] == best["variant_id"]
                assert selection["frozen_before_test"] is True
        continuous = result["continuous_accounts"]
        baseline = result["attempts"][continuous["runs"]["python-hold"]]["result"]
        reader = checked_details(store, baseline)
        fills = list(reader.iter_rows("fills"))
        # Same Python definition keeps its private counter as well as the
        # account across the year: this explicit one-shot fixture buys once.
        assert len(fills) == 1
        boundary_dates = [max(day for day in continuous["dates"] if day < "2017-01-01"),
                          min(day for day in continuous["dates"] if day >= "2017-01-01")]
        boundary_rows = [row for row in reader.iter_rows("equity_curve") if row["date"] in boundary_dates]
        assert len(boundary_rows) == 2 and all(row["positions"] for row in boundary_rows)
        boundary_signals = [row for row in reader.iter_rows("signals") if row["date"] in boundary_dates]
        assert len(boundary_signals) == 2
        assert all(row["rebalance"] is False and row["scheduled_model"]["instance_action"] == "retained"
                   and row["scheduled_model"]["model_changed"] is False for row in boundary_signals)
        assert continuous["initial_reset_count"] == 1 and continuous["year_boundary_cost_included"] is True
        evidence["mixed_training_python"] = {"run_id": document["id"], "result_sha256": digest(result),
            "candidate_family": family, "adoption_assessment": assessments, "accounts": accounts,
            "statistics": statistics,
            "boundary_rows": boundary_rows, "boundary_signals": boundary_signals,
            "saved_trial_event_count": len(trial_events), "baseline_fill_count": len(fills), "budget": result["budget"],
            "selection": [fold["selection"] for fold in result["folds"]]}

        sharpe = deepcopy(submitted)
        sharpe["family_id"] = "packaged-research-contract-sharpe-v1"
        sharpe["selection"] = {"metric": "sharpe", "direction": "maximize", "tie_break": "grid_order"}
        sharpe["candidates"] = [sharpe["candidates"][0]]
        sharpe["training_mode"] = "fixed_no_fit"
        evidence["submitted_protocols"]["sharpe"] = {"value": sharpe, "sha256": digest(sharpe)}
        save()
        scored = task(store, "rolling", {"snapshot_id": snapshot["id"], "protocol": sharpe})
        assert scored["result"]["status"] == "completed"
        for fold in scored["result"]["folds"]:
            selection = fold["selection"]["python-candidate"]
            best = max(selection["scores"], key=lambda row: (Decimal(row["objective_value"]), -row["grid_index"]))
            assert selection["selected_variant_id"] == best["variant_id"]
        evidence["sharpe_objective"] = {"run_id": scored["id"], "result_sha256": digest(scored["result"])}

        rejected = deepcopy(sharpe)
        rejected["family_id"] = "packaged-research-contract-risk-block-v1"
        rejected["risk_constraints"] = {"max_drawdown_lte": "0"}
        evidence["submitted_protocols"]["risk_block"] = {"value": rejected, "sha256": digest(rejected)}
        save()
        blocked = task(store, "rolling", {"snapshot_id": snapshot["id"], "protocol": rejected}, "blocked")
        blocked_result = blocked["result"]
        assert blocked_result["status"] == "blocked" and blocked_result["significance_available"] is False
        assert blocked_result["reason"] == "rolling_no_eligible_variant"
        assert len(blocked_result["attempts"]) == 2
        assert all(attempt["phase"] == "tune" and attempt["status"] == "completed" for attempt in blocked_result["attempts"])
        assert not blocked_result.get("out_of_sample")
        assert "statistics" not in blocked_result
        failed_scores = blocked_result["folds"][0]["selection"]["python-candidate"]["scores"]
        assert len(failed_scores) == 2 and all(row["eligible"] is False for row in failed_scores)
        evidence["all_variants_fail_risk"] = {"run_id": blocked["id"], "reason": blocked_result["reason"],
            "attempts_retained": len(blocked_result["attempts"]), "no_test_or_reduced_statistics": True}

        exported = task(store, "export", {})
        imported = task(store, "import", {"path": exported["path"]})
        restored = Store(imported["path"])
        for original in (document, scored, blocked):
            assert restored.get_document(original["id"]) == original
        assert restored.documents("rolling_trial") == store.documents("rolling_trial")
        assert restored.meta("credentials_require_setup") is True
        assert restored.meta("settings")["schedule_enabled"] is False
        evidence.update(export=exported, imported_workspace=str(restored.root), migrated_runs=3, status="passed")
    except BaseException as exc:
        evidence.update(status="failed", failure_type=type(exc).__name__, failure=str(exc))
        raise
    finally:
        save()
    print(json.dumps({"status": evidence["status"], "workspace": str(workspace), "report": str(report)}))


if __name__ == "__main__":
    main()
