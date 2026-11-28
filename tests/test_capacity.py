"""The packaged offline benchmark rejects altered input and late completion."""
import hashlib
import json
from pathlib import Path
import signal
import socket

import pytest

from lqw import capacity, launcher
from lqw.data import write_snapshot_stream
from lqw.store import canonical, digest


@pytest.fixture
def pinned_input(tmp_path, monkeypatch):
    # A small real snapshot exercises every publication/hash/row-count path;
    # production constants are independently compared with the original script.
    fixed = dict(capacity.INPUTS["pilot"], securities=2, start_date="2012-01-03", end_date="2012-02-03")
    monkeypatch.setattr(capacity, "INPUTS", {"pilot": fixed})
    config, days = capacity.workload("pilot")
    fixed["contract_sha256"] = digest(config)
    securities = [{"security_id": f"PERF_{i:06d}", "code": f"PERF_{i:06d}", "board": "synthetic", "list_date": days[0]} for i in range(2)]
    metadata = {"evidence": "synthetic", "price_basis": "raw", "volume_unit": "shares", "calendar": days,
        "quality": {"complete": True, "issues": []}, "securities": securities, "corporate_actions": [],
        "benchmark_kind": "synthetic_price_index", "source": {"kind": "synthetic"},
        "rules": [{"board": "synthetic", "effective_from": days[0], "buy_min": 100, "buy_step": 100,
                   "sell_step": 1, "stamp_tax_sell": "0.001", "transfer_fee": "0.00001", "t_plus": 1, "price_tick": "0.01"}]}
    rows = [{"date": day, "security_id": security["security_id"], "open": "10", "high": "10", "low": "10",
        "close": "10", "volume": 100_000_000_000, "suspended": False, "limit_up": None, "limit_down": None,
        "known_at": day + "T15:00:00+08:00"} for day in days for security in securities]
    root = tmp_path / "input"
    root.mkdir()
    info = write_snapshot_stream(root / "snapshots", metadata, {"bars": iter(rows), "benchmark": iter({"date": day, "close": "100"} for day in days)})
    fixed["snapshot_id"] = info["id"]
    fixed["manifest_sha256"] = hashlib.sha256((root / "snapshots" / info["id"] / "manifest.json").read_bytes()).hexdigest()
    (root / "workload.json").write_text(canonical(config))
    (root / "snapshot-id.txt").write_text(info["id"])
    monkeypatch.setattr(capacity, "_physical_memory", lambda: (8 * 1024**3, "test_fixture"))
    return root, config


def fingerprints(root):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def test_production_contracts_equal_original_fixed_benchmark():
    from scripts.benchmark_round2 import workload
    for name, fixed in capacity.INPUTS.items():
        assert capacity.workload(name) == workload(name)
        assert digest(capacity.workload(name)[0]) == fixed["contract_sha256"]
    assert capacity.workload("full")[0]["bar_rows"] == 23_082_000
    assert capacity.LIMIT_SECONDS == 3600


@pytest.mark.parametrize("stage", ["account", "labels"])
def test_offline_capacity_keeps_input_and_produces_verified_unique_outputs(pinned_input, tmp_path, monkeypatch, stage):
    root, config = pinned_input
    before = fingerprints(root)
    monkeypatch.setattr(socket, "socket", lambda *_a, **_k: pytest.fail("capacity must not use a network"))
    monkeypatch.setattr("lqw.security.Keychain.__init__", lambda *_a, **_k: pytest.fail("capacity must not use credentials"))
    report = capacity.run_capacity(stage, root, tmp_path / "output")
    assert report["status"] == "completed", report
    assert report["actual_input_rows"] == {"bars": config["bar_rows"], "benchmark": config["calendar_days"]}
    assert report["clock"]["includes_suspend"] is True
    assert 0 <= report["elapsed_continuous_seconds"] < 3600
    assert report["elapsed_realtime_seconds"] == (report["ended_time_ns"] - report["started_time_ns"]) / 1_000_000_000
    assert report["elapsed_monotonic_seconds"] >= 0
    assert report["peak_rss_bytes"] > 0
    assert report["disk_added_bytes"] > 0
    assert report["sixteen_gib_device_tested"] is False
    result_path = Path(report["result_path"])
    assert hashlib.sha256(result_path.read_bytes()).hexdigest() == report["result_sha256"]
    assert json.loads(Path(report["report_path"]).read_text()) == report
    if stage == "labels":
        assert report["actual_detail_counts"]["labels"] == report["rows_count"] == 200
        assert report["max_positions_held"] is None
    else:
        assert report["actual_detail_counts"]["equity_curve"] == config["calendar_days"]
        assert report["max_positions_held"] >= 1
    again = capacity.run_capacity(stage, root, tmp_path / "output")
    assert again["output_directory"] != report["output_directory"]
    assert again["result_sha256"] == report["result_sha256"]
    assert before == fingerprints(root)
    assert not list((tmp_path / "output").rglob("*.sqlite*"))


@pytest.mark.parametrize("tamper", ["contract", "contract_format", "contract_duplicate", "snapshot", "manifest", "parquet", "symlink"])
def test_unpinned_or_corrupted_input_preserves_failed_report(pinned_input, tmp_path, tamper):
    root, config = pinned_input
    snapshot = root / "snapshots" / (root / "snapshot-id.txt").read_text()
    if tamper == "contract":
        (root / "workload.json").write_text(canonical({**config, "securities": 1}))
    elif tamper == "contract_format":
        (root / "workload.json").write_text(json.dumps(config, indent=2))
    elif tamper == "contract_duplicate":
        path = root / "workload.json"
        path.write_text(path.read_text()[:-1] + ',"securities":2}')
    elif tamper == "snapshot":
        (root / "snapshot-id.txt").write_text("0" * 64)
    elif tamper == "manifest":
        (snapshot / "manifest.json").write_bytes((snapshot / "manifest.json").read_bytes() + b" ")
    elif tamper == "parquet":
        path = next(snapshot.rglob("*.parquet"))
        path.chmod(0o600)
        path.write_bytes(path.read_bytes() + b"tampered")
    else:
        path = root / "workload.json"
        target = root / "moved.json"
        path.rename(target)
        path.symlink_to(target)
    report = capacity.run_capacity("labels", root, tmp_path / "output")
    assert report["status"] == "failed"
    assert json.loads(Path(report["report_path"]).read_text())["status"] == "failed"
    assert "result_path" not in report


def test_missing_input_keeps_failure_and_does_not_create_input(tmp_path):
    missing = tmp_path / "missing"
    report = capacity.run_capacity("labels", missing, tmp_path / "output")
    assert report["status"] == "failed"
    assert not missing.exists()


def test_overlapping_output_never_mutates_input(pinned_input):
    root, _ = pinned_input
    before = fingerprints(root)
    for output in (root, root / "nested", root.parent):
        with pytest.raises(capacity.CapacityError, match="OVERLAP"):
            capacity.run_capacity("labels", root, output)
    assert fingerprints(root) == before


def test_resume_after_deadline_cannot_publish_success(pinned_input, tmp_path, monkeypatch):
    root, _ = pinned_input
    clock = [100.0]
    monkeypatch.setattr(capacity, "continuous_seconds", lambda: clock[0])
    original = capacity.build_label_report
    def finishes_after_resume(*args, **kwargs):
        result = original(*args, **kwargs)
        clock[0] = 3701.0
        return result
    monkeypatch.setattr(capacity, "build_label_report", finishes_after_resume)
    report = capacity.run_capacity("labels", root, tmp_path / "output")
    assert report["status"] == "failed"
    assert report["error_code"] == "CAPACITY_DEADLINE_EXCEEDED"
    assert report["elapsed_continuous_seconds"] == 3601
    assert report["elapsed_monotonic_seconds"] < 10
    assert "result_path" not in report
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_deadline_is_checked_inside_snapshot_row_iteration(pinned_input, monkeypatch):
    root, _ = pinned_input
    clock = [10.0]
    monkeypatch.setattr(capacity, "continuous_seconds", lambda: clock[0])
    reader = capacity.CheckedSnapshotReader(root / "snapshots", (root / "snapshot-id.txt").read_text(), capacity.Deadline())
    reader.verify()
    rows = reader.iter_rows()
    next(rows)
    clock[0] = 3611.0
    with pytest.raises(capacity.CapacityTimeout):
        next(rows)


def test_deadline_is_checked_after_final_report_serialization(pinned_input, tmp_path, monkeypatch):
    root, _ = pinned_input
    clock = [10.0]
    monkeypatch.setattr(capacity, "continuous_seconds", lambda: clock[0])
    original = capacity.canonical
    def pause_on_completed_report(value):
        text = original(value)
        if isinstance(value, dict) and value.get("schema") == "lqw-packaged-capacity-v1" and value.get("status") == "completed":
            clock[0] = 3611.0
        return text
    monkeypatch.setattr(capacity, "canonical", pause_on_completed_report)
    report = capacity.run_capacity("labels", root, tmp_path / "output")
    assert report["status"] == "failed"
    assert json.loads(Path(report["report_path"]).read_text())["error_code"] == "CAPACITY_DEADLINE_EXCEEDED"
    assert report["elapsed_continuous_seconds"] == 3601


def test_os_alarm_interrupts_work_and_restores_handler(pinned_input, tmp_path, monkeypatch):
    import time
    root, _ = pinned_input
    original_handler = signal.getsignal(signal.SIGALRM)
    monkeypatch.setattr(capacity, "LIMIT_SECONDS", .02)
    monkeypatch.setattr(capacity, "_input", lambda *_: time.sleep(.2))
    report = capacity.run_capacity("labels", root, tmp_path / "output")
    assert report["status"] == "failed"
    assert report["error_type"] == "CapacityTimeout"
    assert report["elapsed_monotonic_seconds"] < .2
    assert signal.getsignal(signal.SIGALRM) is original_handler
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_unverified_suspend_clock_fails_before_reading_input(tmp_path, monkeypatch):
    monkeypatch.setattr(capacity, "clock_info", lambda: {"basis": "fallback", "includes_suspend": False})
    monkeypatch.setattr(capacity, "_input", lambda *_: pytest.fail("unknown clock must block before execution"))
    report = capacity.run_capacity("account", tmp_path / "missing", tmp_path / "output")
    assert report["error_code"] == "CAPACITY_SUSPEND_CLOCK_UNAVAILABLE"
    assert report["status"] == "failed"


def test_utc_clock_rollback_is_failed_and_both_elapsed_clocks_are_reported(pinned_input, tmp_path, monkeypatch):
    root, _ = pinned_input
    ticks = iter([10_000_000_000, 9_000_000_000])
    monkeypatch.setattr(capacity.time, "time_ns", lambda: next(ticks))
    report = capacity.run_capacity("labels", root, tmp_path / "output")
    assert report["status"] == "failed"
    assert report["error_code"] == "CAPACITY_REALTIME_CLOCK_REVERSED"
    assert report["elapsed_realtime_seconds"] == -1
    assert report["elapsed_continuous_seconds"] >= 0


def test_full_account_must_actually_hold_every_security(pinned_input, tmp_path, monkeypatch):
    root, _ = pinned_input
    fixed = capacity.INPUTS["pilot"]
    monkeypatch.setattr(capacity, "INPUTS", {"full": fixed})
    config, _ = capacity.workload("full")
    fixed["contract_sha256"] = digest(config)
    (root / "workload.json").write_text(canonical(config))
    original = capacity._actual_details
    def missing_one_position(*args):
        counts, maximum = original(*args)
        assert maximum == config["securities"]
        assert counts["fills"] == counts["orders"] == config["securities"]
        return counts, maximum - 1
    monkeypatch.setattr(capacity, "_actual_details", missing_one_position)
    report = capacity.run_capacity("account", root, tmp_path / "output")
    assert report["status"] == "failed"
    assert report["error_code"] == "CAPACITY_FULL_POSITIONS_OR_TRADES_MISMATCH"


def test_cli_capacity_dispatch_and_failure_exit(tmp_path, monkeypatch):
    seen = []
    def run(*args):
        seen.append(args)
        return {"status": "failed"}
    monkeypatch.setattr(capacity, "run_capacity", run)
    monkeypatch.setattr("sys.argv", ["lqw", "--workspace", str(tmp_path / "output"), "--capacity-check", "labels", "--capacity-input", str(tmp_path / "input")])
    monkeypatch.setattr(launcher, "Store", lambda *_: pytest.fail("capacity must not open a research workspace"))
    with pytest.raises(SystemExit) as exit:
        launcher.main()
    assert exit.value.code == 1
    assert seen == [("labels", tmp_path / "input", tmp_path / "output")]


@pytest.mark.parametrize("args", [["--capacity-check", "labels"], ["--capacity-input", "/missing"],
                                  ["--capacity-check", "labels", "--capacity-input", "/missing"],
                                  ["--capacity-check", "generate", "--capacity-input", "/missing"],
                                  ["--capacity-check", "account", "--capacity-input", "/missing", "--worker"]])
def test_cli_rejects_incomplete_or_conflicting_capacity_mode(monkeypatch, args):
    monkeypatch.setattr("sys.argv", ["lqw", *args])
    with pytest.raises(SystemExit) as exit:
        launcher.main()
    assert exit.value.code == 2
