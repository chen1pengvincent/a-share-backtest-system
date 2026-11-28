"""Prepare synthetic UI evidence, executed exclusively by the frozen worker.

This fixture copies the deterministic price formula from
tests/test_rolling_pipeline.fixture(6) and the train-only protocol from
tests/test_factor_training.fitted_protocol(). The driver never trains or
backtests: it only prepares input, enqueues work, invokes the supplied .app,
and verifies the persisted output. No significance threshold is relaxed.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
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

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from lqw.build_info import build_identity
from lqw.detail_store import DetailReader
from lqw.store import Store, canonical, digest


def fixture():
    days, current = [], date(2012, 1, 1)
    while current <= date(2017, 12, 31):
        if current.weekday() < 5:
            days.append(current.isoformat())
        current += timedelta(days=1)
    prices = [Decimal("10") + Decimal(index % 91) / 100 + Decimal((index // 91) % 2) / 2
              for index in range(len(days))]
    return {"evidence": "synthetic", "price_basis": "raw", "volume_unit": "shares", "calendar": days,
        "quality": {"complete": True, "issues": [], "scope": "synthetic_ui_fixture"}, "corporate_actions": [],
        "securities": [{"security_id": "A", "code": "SYNTHETIC-A", "board": "mock", "list_date": days[0]}],
        "rules": [{"id": "mock-1", "effective_from": "2012-01-01", "board": "mock", "buy_min": 100,
            "buy_step": 100, "sell_step": 100, "stamp_tax_sell": "0", "transfer_fee": "0",
            "t_plus": 1, "price_tick": "0.01", "sell_odd_lot": True}],
        "benchmark_kind": "synthetic_price_index", "benchmark": [{"date": day, "close": "100"} for day in days],
        "bars": [{"date": day, "security_id": "A", "open": str(price), "close": str(price),
            "high": str(price + 1), "low": str(max(Decimal(".01"), price - 1)), "volume": "1000000",
            "suspended": False, "limit_up": None, "limit_down": None} for day, price in zip(days, prices, strict=True)],
        "source": {"kind": "synthetic", "generator": "tests.test_rolling_pipeline.fixture(6)",
                   "purpose": "frozen_ui_training_and_continuous_account_acceptance"},
        "coverage": {"start_date": days[0], "end_date": days[-1], "securities": 1, "rows": len(days)},
        "warnings": ["合成 UI 验收：虚构证券、价格、工作日历与交易制度，仅验证软件流程，不代表真实市场或投资有效性。"]}


def protocol():
    return {"family_id": "synthetic-ui-trained-six-years",
        "baseline": {"id": "hold", "strategy": {"kind": "buy_hold", "weights": {"A": ".8"}}},
        "candidates": [{"id": "momentum", "strategy": {"kind": "factor_rules", "weights": {"A": ".8"},
            "factors": [{"id": "f", "kind": "momentum", "lookback": 2}],
            "condition": {"factor": "f", "op": ">", "threshold": {"train_quantile": ".5"}},
            "preprocessing": {"f": {"missing": "train_median", "standardize": "train_zscore"}},
            "invalid_policy": "cash"}, "parameter_grid": {"factor/f/lookback": [5, 20]}}],
        "execution": {"initial_cash": "10000", "commission_rate": "0.0003", "minimum_commission": "1",
                      "slippage_bps": "0", "max_participation": "1"},
        "training_mode": "train_only", "selection": {"metric": "total_return", "tie_break": "grid_order"},
        "label_horizons": [1, 3, 5, 7, 10],
        "budget": {"max_candidates": 10, "max_parameter_variants": 30, "max_account_runs": 200},
        "statistics": {"bootstrap_samples": 9999, "time_series_assumptions_confirmed": True}}


def write_report(path, evidence):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".pending")
    temporary.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    temporary.replace(path)


def checked_provenance(document, source_sha):
    assert document["provenance"]["packaged"] is True, "Result was not produced by the frozen application"
    assert document["provenance"]["source_sha256"] == source_sha, "Result came from a different application build"


def checked_details(store, account):
    assert account["accounting_validated"] is True
    assert account["manifest"]["detail_mode"] == "artifact"
    refs = account["detail_refs"]
    reader = DetailReader(store.root / "research-details", refs["detail_id"])
    assert reader.verify() == refs
    document = store.get_document(refs["detail_id"])
    assert document["kind"] == "research_detail"
    assert {key: document[key] for key in refs} == refs
    actual = {name: reader.tables.get(name, {}).get("rows", 0) for name in account["detail_counts"]}
    assert actual == account["detail_counts"]
    assert not {"orders", "fills", "signals", "ledger", "open_trades", "closed_trades"} & set(account)
    for detailed, compact in zip(reader.iter_rows("equity_curve"), account["equity_curve"], strict=True):
        assert {key: value for key, value in detailed.items() if key != "positions"} == compact
    return reader


def inspect_run(store, task_id, snapshot_id, source_sha, expected_dates):
    task = store.task(task_id)
    assert task["status"] == "succeeded", (task["status"], task.get("error"))
    document = store.get_document(task["result"]["id"])
    checked_provenance(document, source_sha)
    result = document["result"]
    assert document["evidence"] == result["evidence"] == "synthetic"
    assert document["snapshot_id"] == snapshot_id
    assert result["status"] == "completed", result.get("reason")
    assert [fold["test_year"] for fold in result["folds"]] == [2016, 2017]
    assert result["budget"]["completed_fit_runs"] == 4
    assert result["budget"]["completed_primary_runs"] == 10
    assert result["budget"]["completed_account_runs"] == result["budget"]["planned_account_runs"] == 40
    attempts = result["attempts"]
    assert len(attempts) == 14
    events = [event for event in store.documents("rolling_trial") if event["task_id"] == task_id]
    indexed = {(event["attempt"]["attempt_index"], event["attempt"]["status"]): event for event in events}
    assert len(events) == len(indexed) == 28
    assert set(indexed) == {(index, status) for index in range(14) for status in ("running", "completed")}
    details, training = [], []
    for attempt in attempts:
        index = attempt["attempt_index"]
        assert attempt["status"] == "completed"
        assert indexed[index, "completed"]["attempt"] == attempt
        assert "result" not in indexed[index, "running"]["attempt"]
        for status in ("running", "completed"):
            checked_provenance(indexed[index, status], source_sha)
        if attempt["phase"] == "train":
            fitted = attempt["result"]["fitted_strategy"]["fitted_state"]
            assert attempt["result"]["kind"] == "factor_fit"
            assert len(fitted["model_sha256"]) == len(fitted["training"]["input_sha256"]) == 64
            assert fitted["training"]["end_date"] < f"{attempt['test_year'] - 1}-01-01"
            training.append({"attempt_index": index, "test_year": attempt["test_year"],
                "variant_id": attempt["variant_id"], "start_date": attempt["start_date"], "end_date": attempt["end_date"],
                "model_sha256": fitted["model_sha256"], "artifact_sha256": fitted["sha256"],
                "training_input_sha256": fitted["training"]["input_sha256"], "training": fitted["training"],
                "running_event": indexed[index, "running"]["id"], "completed_event": indexed[index, "completed"]["id"]})
        else:
            reader = checked_details(store, attempt["result"])
            details.append({"attempt_index": index, "phase": attempt["phase"], "test_year": attempt["test_year"],
                            "candidate_id": attempt["candidate_id"], "detail_id": reader.identity, "counts": attempt["result"]["detail_counts"]})
    for fold in result["folds"]:
        assert fold["training"]["fit_performed"] is True and len(fold["training"]["fits"]) == 2
        purged = fold["label_partitions"]["10"]["train"]["purged_anchors"]
        assert not set(fold["training"]["retained_anchors"]) & set(purged)
        for fit in fold["training"]["fits"]:
            assert attempts[fit["attempt_index"]]["result"]["model_sha256"] == fit["model_sha256"]
    continuous = result["continuous_accounts"]
    assert continuous["status"] == "completed" and continuous["account_mode"] == "continuous_capital"
    assert continuous["initial_reset_count"] == 1
    assert continuous["forced_year_end_liquidation"] is False and continuous["year_boundary_cost_included"] is True
    assert continuous["dates"] == expected_dates == result["out_of_sample"]["dates"]
    assert {day[:4] for day in expected_dates} == {"2016", "2017"}
    boundaries = {}
    for name, index in continuous["runs"].items():
        attempt = attempts[index]
        assert attempt["phase"] == "continuous_test"
        schedule = continuous["model_schedules"][name]
        assert len(schedule) == 2
        assert schedule[1]["decision_from"] == max(day for day in expected_dates if day < "2017-01-01")
        if name == "momentum":
            assert all(segment["strategy"].get("fitted_state") for segment in schedule)
        reader = checked_details(store, attempt["result"])
        selected_days = {schedule[1]["decision_from"], min(day for day in expected_dates if day >= "2017-01-01")}
        boundaries[name] = [row for row in reader.iter_rows("equity_curve") if row["date"] in selected_days]
        assert len(boundaries[name]) == 2
    # Statistical blockage is retained, and a low p-value is never required to
    # pass this software/lineage fixture. No result is an investment conclusion.
    assert result["statistics"]["status"] in {"completed", "blocked"}
    if result["statistics"]["status"] == "blocked":
        assert result["statistics"]["significance_available"] is False
    return {"run_id": document["id"], "run_provenance": document["provenance"], "result_sha256": digest(result),
        "test_years": [2016, 2017], "training_events": training, "saved_trial_event_count": len(events),
        "trial_event_ids": [event["id"] for event in events], "artifact_accounts": details,
        "continuous_dates": continuous["dates"], "continuous_runs": continuous["runs"],
        "continuous_model_schedules": continuous["model_schedules"], "continuous_boundary_rows": boundaries,
        "statistics": result["statistics"], "significance_available": result["significance_available"], "budget": result["budget"]}


def main():
    parser = argparse.ArgumentParser(description="生成仅用于界面验收的合成训练、两年滚动与连续账户记录")
    parser.add_argument("--app", type=Path, default=PROJECT / "dist/Local Quant Workbench.app")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--report", type=Path, default=PROJECT / "evidence/round2/ui-fixture.json")
    parser.add_argument("--expect-source", default=build_identity()["source_sha256"])
    args = parser.parse_args()
    app, report_path = args.app.resolve(), args.report.resolve()
    workspace = (args.workspace or PROJECT / "workspaces" / ("最终界面合成验收-" + uuid.uuid4().hex[:10])).resolve()
    if workspace.exists():
        parser.error("输出工作区必须是不存在的新目录，防止旧记录混入本次验收。")
    if report_path.exists():
        shutil.copy2(report_path, report_path.with_name(report_path.stem + "-previous-" + str(time.time_ns()) + ".json"))
    evidence = {"schema": "lqw-frozen-ui-fixture-v1", "status": "running", "app": str(app),
        "workspace": str(workspace), "expected_source_sha256": args.expect_source, "evidence": "synthetic",
        "description": "合成 UI 验收：训练期真实拟合、2016/2017 两个测试年、跨年连续资金和已登记明细。仅验证软件，不代表真实市场或投资结论。",
        "driver_role": "only_prepare_enqueue_invoke_and_verify_no_source_training_or_backtest",
        "network_tasks": False, "credentials_configured": False, "schedule_enabled": False, "ai_enabled": False,
        "statistics_contract": "保留默认严格门槛；9999次重采样；合成假设确认仅用于软件集成，不冒充真实市场假设验收；不要求显著，退化如实受阻。"}
    write_report(report_path, evidence)
    try:
        executable = app / "Contents/MacOS/LocalQuantWorkbench"
        assert executable.is_file(), "Frozen executable is missing"
        manifests = [path for path in (app / "Contents/Resources/build-manifest.json", app / "Contents/Frameworks/build-manifest.json",
                                      app / "Contents/MacOS/_internal/build-manifest.json") if path.is_file()]
        assert manifests, "Frozen build manifest is missing"
        manifest = json.loads(manifests[0].read_text())
        assert manifest["source_sha256"] == args.expect_source == build_identity()["source_sha256"]
        evidence["executable_sha256"] = hashlib.sha256(executable.read_bytes()).hexdigest()
        store = Store(workspace)
        store.set_meta("credentials_require_setup", True)
        assert store.meta("settings")["schedule_enabled"] is False and store.meta("settings")["ai_enabled"] is False
        raw, settings = fixture(), protocol()
        snapshot = store.publish_snapshot(raw)
        strategy = store.add_document("strategy", {"name": "合成 UI 验收 · 训练期拟合动量",
            "description": evidence["description"], "spec": {**settings["execution"], "strategy": settings["candidates"][0]["strategy"]}})
        task = store.enqueue("rolling", {"snapshot_id": snapshot["id"], "protocol": settings})
        evidence.update(snapshot_id=snapshot["id"], strategy_id=strategy["id"], task_id=task["id"],
                        protocol=settings, submitted_protocol_sha256=digest(settings), snapshot_coverage=raw["coverage"])
        write_report(report_path, evidence)
        env = {key: value for key, value in os.environ.items() if key in {"HOME", "TMPDIR", "LANG", "USER", "LOGNAME"}}
        env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        command = [str(executable), "--workspace", str(workspace), "--worker", "--once", "--no-browser"]
        started = time.monotonic()
        worker = subprocess.run(command, env=env, cwd="/private/tmp", capture_output=True, text=True, timeout=900)
        evidence["worker"] = {"command": command, "exit_code": worker.returncode,
                              "elapsed_monotonic_seconds": time.monotonic() - started}
        evidence["task_terminal"] = store.task(task["id"])
        assert worker.returncode == 0, "Frozen worker exited nonzero"
        evidence.update(inspect_run(store, task["id"], snapshot["id"], args.expect_source,
                                   [day for day in raw["calendar"] if day >= "2016-01-01"]))
        assert store.meta("credentials_require_setup") is True
        assert not store.meta("credential_tushare")
        assert all(task["kind"] == "rolling" for task in store.tasks())
        evidence["status"] = "passed"
    except BaseException as exc:
        evidence.update(status="failed", failure_type=type(exc).__name__, failure=str(exc))
        raise
    finally:
        write_report(report_path, evidence)
    print(canonical({"status": evidence["status"], "workspace": str(workspace), "run_id": evidence["run_id"],
                     "report": str(report_path), "statistics_status": evidence["statistics"]["status"]}), flush=True)


if __name__ == "__main__":
    main()
