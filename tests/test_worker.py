import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

import pytest

from lqw.data import make_demo_snapshot, read_snapshot
from lqw.store import Store, StoreError
from lqw import worker


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "workspace")


def claimed(store, kind, payload=None):
    task = store.enqueue(kind, payload or {})
    assert store.claim("test-worker")["id"] == task["id"]
    return task


def test_entry_modes_source_and_frozen(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert worker.entry_command("--worker") == [sys.executable, "-m", "lqw", "--worker"]
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert worker.entry_command("--task", "t") == [sys.executable, "--task", "t"]


def test_single_worker_and_inherited_orphan_lock(store):
    with worker.WorkerLock(store) as fd:
        with pytest.raises(worker.WorkerBusy):
            with worker.WorkerLock(store):
                pass
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.5)"], pass_fds=(fd,))
    try:
        # Closing the parent descriptor must not unlock an unfinished child.
        with pytest.raises(worker.WorkerBusy):
            with worker.WorkerLock(store):
                pass
        child.wait(timeout=5)
        with worker.WorkerLock(store):
            pass
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_invalid_inherited_fd_cannot_execute(store, tmp_path):
    task = claimed(store, "daily")
    with (tmp_path / "other").open("w") as stream:
        with pytest.raises(worker.WorkerBusy):
            worker.execute_task(store, task["id"], lock_fd=stream.fileno())
    assert store.task(task["id"])["status"] == "running"


def test_terminal_result_is_atomic_and_cancellation_wins(store):
    task = claimed(store, "backtest")
    store.add_document("run", {"old": True}, "same-result")
    with pytest.raises(StoreError):
        store.publish_result(task["id"], {"id": "same-result"}, kind="run", payload={"new": True}, document_id="same-result")
    assert store.task(task["id"])["status"] == "running"
    store.cancel(task["id"])
    assert store.publish_result(task["id"], {"id": "late"}, kind="run", payload={"completed": True}, document_id="late")
    assert store.task(task["id"])["status"] == "cancelled"
    with pytest.raises(KeyError):
        store.get_document("late")
    assert not store.publish_result(task["id"], {"id": "overwrite"})
    assert store.task(task["id"])["result"] is None


def test_snapshot_publication_registers_all_files_together(store):
    doc = store.publish_snapshot(make_demo_snapshot())
    assert read_snapshot(store.root / "snapshots", doc["id"])["id"] == doc["snapshot_id"]
    with store.connect() as db:
        files = db.execute("SELECT path FROM files WHERE owner_id=?", (doc["id"],)).fetchall()
    assert len(files) == 11  # five years times two tables, plus manifest
    assert store.publish_snapshot(make_demo_snapshot()) == doc


def test_snapshot_conflicting_file_rolls_back_document(store):
    from lqw.data import write_snapshot
    result = write_snapshot(store.root / "snapshots", make_demo_snapshot())
    owner = store.add_document("strategy", {"fixture": True})
    with store.connect() as db:
        db.execute("INSERT INTO files VALUES(?,?,?,?)", (f"snapshots/{result['id']}/manifest.json", owner["id"], 1, "bad"))
    with pytest.raises(StoreError):
        store.publish_snapshot(make_demo_snapshot())
    with pytest.raises(KeyError):
        store.get_document(result["id"])


def test_labels_are_async_stored_rows_and_survive_migration(store):
    from lqw.migration import export_workspace, import_workspace
    snapshot = store.publish_snapshot(make_demo_snapshot())
    task = claimed(store, "labels", {"snapshot_id": snapshot["id"], "as_of": "2016-12-30", "anchor_start": "2016-12-01", "anchor_end": "2016-12-30"})
    worker.execute_task(store, task["id"])
    done = store.task(task["id"])
    assert done["status"] == "succeeded"
    run = store.get_document(done["result_id"])
    assert run["run_kind"] == "labels" and run["result"]["rows_count"] > 0
    assert any(row["status"] == "immature" for row in run["result"]["rows"])
    archived = export_workspace(store)
    imported = Store(import_workspace(archived["path"], store.root.parent)["path"])
    assert imported.get_document(run["id"])["result"] == run["result"]


def test_rolling_persists_each_trial_and_migrates_the_reference_graph(store):
    from lqw.migration import export_workspace, import_workspace
    snapshot = store.publish_snapshot(make_demo_snapshot())
    protocol = {"family_id": "test-rolling", "baseline": {"id": "baseline", "strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": "0.5"}}},
        "candidates": [{"id": "ma", "strategy": {"kind": "moving_average", "lookback": 20, "weights": {"DEMO_SH": "0.5"}}, "parameter_grid": {}}],
        "execution": {"initial_cash": "1000000", "commission_rate": "0.0003", "minimum_commission": "5", "slippage_bps": "10", "max_participation": "0.01"},
        "training_mode": "fixed_no_fit", "selection": {"metric": "total_return", "tie_break": "grid_order"},
        "label_horizons": [1, 3, 5, 7, 10], "budget": {"max_candidates": 10, "max_parameter_variants": 30, "max_account_runs": 200},
        "statistics": {"bootstrap_samples": 99, "time_series_assumptions_confirmed": False}}
    task = claimed(store, "rolling", {"snapshot_id": snapshot["id"], "protocol": protocol})
    worker.execute_task(store, task["id"])
    done = store.task(task["id"])
    assert done["status"] == "succeeded", done
    events = store.documents("rolling_trial")
    assert len(events) == 10  # Three annual trials plus baseline/candidate continuous accounts.
    assert sorted(item["attempt"]["status"] for item in events) == ["completed"] * 5 + ["running"] * 5
    continuous = [item for item in events if item["attempt"]["phase"] == "continuous_test"]
    assert len(continuous) == 4
    assert {item["attempt"]["candidate_id"] for item in continuous} == {"baseline", "ma"}
    assert all(item["attempt"]["test_year"] is None for item in continuous)
    assert all("result" in item["attempt"] for item in events if item["attempt"]["status"] == "completed")
    archived = export_workspace(store)
    restored = Store(import_workspace(archived["path"], store.root.parent)["path"])
    assert restored.documents("rolling_trial") == events


def test_real_task_child_executes_and_recovery_does_not_replay(store):
    old = claimed(store, "daily")
    queued = store.enqueue("daily", {})
    assert worker.run_worker(store, once=True) == 0
    assert store.task(old["id"])["status"] == "interrupted"
    result = store.task(queued["id"])
    assert result["status"] == "blocked"
    assert result["result"]["code"] == "DAILY_DATA_REQUIRED"
    assert worker.run_worker(store, drain=True) == 0
    assert len(store.tasks()) == 2


def test_worker_busy_does_not_recover_other_workers_task(store):
    task = claimed(store, "daily")
    status = {"status": "running", "pid": 999999, "worker_id": "existing-worker"}
    store.set_meta("worker_status", status)
    with worker.WorkerLock(store):
        assert worker.run_worker(store, once=True) == 2
    assert store.task(task["id"])["status"] == "running"
    assert store.meta("worker_status") == status


def test_staging_cleanup_only_removes_known_finished_task_temporaries(store):
    from lqw.detail_store import DetailSink
    running = claimed(store, "backtest", {})
    dead = store.enqueue("backtest", {})
    store.update_task(dead["id"], status="interrupted")
    live_sink = DetailSink(store.root / "research-details", owner_id=running["id"])
    dead_sink = DetailSink(store.root / "research-details", owner_id=dead["id"])
    independent = DetailSink(store.root / "research-details")
    finished = DetailSink(store.root / "research-details", owner_id=dead["id"])
    for sink in (live_sink, dead_sink, independent, finished):
        sink.append("ledger", {"value": "1"})
    published = finished.finish()
    with worker.WorkerLock(store):
        worker._cleanup_task_details(store)
    assert not dead_sink.staging.exists()
    assert live_sink.staging.is_dir() and independent.staging.is_dir()
    assert (store.root / "research-details" / published["manifest_id"]).is_dir()
    for sink in (live_sink, dead_sink, independent):
        sink.abort()


def test_worker_status_is_acknowledged_only_after_lock_acquisition(store, monkeypatch):
    observed = []
    def loop(*args, **kwargs):
        observed.append(store.meta("worker_status"))
        return 0
    monkeypatch.setattr(worker, "_work_loop", loop)
    assert worker.run_worker(store, once=True) == 0
    assert observed[0]["status"] == "running"
    assert observed[0]["pid"] == os.getpid()
    assert observed[0]["started_at"]
    final = store.meta("worker_status")
    assert final["status"] == "stopped"
    assert final["exit_code"] == 0
    assert final["worker_id"] == observed[0]["worker_id"]


def sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_timeout_really_stops_child_without_success(store):
    task = claimed(store, "backtest")
    child = sleeper()
    worker._monitor(store, task, child, timeout=0.05, poll_seconds=0.01)
    assert child.poll() is not None
    result = store.task(task["id"])
    assert result["status"] == "interrupted"
    assert result["error"]["code"] == "TASK_TIMEOUT"
    assert result["result"] is None


def test_cancel_really_stops_child(store):
    task = claimed(store, "backtest")
    child = sleeper()
    store.cancel(task["id"])
    worker._monitor(store, task, child, timeout=10, poll_seconds=0.01)
    assert child.poll() is not None
    assert store.task(task["id"])["status"] == "cancelled"


def test_exception_text_never_reaches_result(store, monkeypatch):
    task = claimed(store, "probe")
    secret = "not-a-real-token-secret-fixture"
    def failure(*_):
        raise RuntimeError(secret)
    monkeypatch.setattr(worker, "_dispatch", failure)
    worker.execute_task(store, task["id"])
    assert secret not in json.dumps(store.task(task["id"]))
    assert store.task(task["id"])["status"] == "failed"


@pytest.mark.parametrize("code", ["unrecognized-secret-fixture", "missing_weights"])
def test_research_blocked_never_echoes_dynamic_exception_text(store, monkeypatch, code):
    from lqw.contracts import ResearchBlocked
    task = claimed(store, "backtest")
    secret = "not-a-real-token-secret-fixture"
    def failure(*_):
        raise ResearchBlocked(code, secret)
    monkeypatch.setattr(worker, "_dispatch", failure)
    worker.execute_task(store, task["id"])
    result = store.task(task["id"])
    assert secret not in json.dumps(result)
    assert "unrecognized-secret-fixture" not in json.dumps(result)
    assert result["status"] == "blocked"


def test_probe_reads_latest_credential_each_task(store, monkeypatch):
    tokens = iter(["fake-token-one", "fake-token-two"])
    seen = []
    monkeypatch.setattr(worker.Keychain, "get", lambda _: next(tokens))
    class Client:
        def __init__(self, token):
            seen.append(token)
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def probe(self):
            return {"status": "checked", "credential_verified": True, "coverage_verified": False}
    monkeypatch.setattr(worker, "TushareClient", Client)
    for _ in range(2):
        task = claimed(store, "probe")
        worker.execute_task(store, task["id"])
        assert store.task(task["id"])["status"] == "succeeded"
    assert seen == ["fake-token-one", "fake-token-two"]
    assert store.meta("last_probe")["coverage_verified"] is False
    assert "fake-token" not in json.dumps(store.tasks()) + json.dumps(store.documents("capability"))


def test_demo_then_backtest_records_reproduction_identity(store, monkeypatch):
    frozen_build = worker.build_identity()
    monkeypatch.setattr(worker, "build_identity", lambda: frozen_build)
    task = claimed(store, "demo")
    worker.execute_task(store, task["id"])
    demo = store.task(task["id"])
    assert demo["status"] == "succeeded"
    result = demo["result"]
    task = claimed(store, "backtest", {"snapshot_id": result["snapshot_id"], "strategy_id": result["strategy_ids"][0],
                                      "parameters": {"start_date": "2012-01-02", "end_date": "2012-02-01"}})
    worker.execute_task(store, task["id"])
    completed = store.task(task["id"])
    assert completed["status"] == "succeeded", completed
    run = store.get_document(completed["result_id"])
    assert run["run_kind"] == "backtest"
    assert run["result"]["accounting_validated"] is True
    assert run["evidence"] == "synthetic"
    assert len(run["provenance"]["source_sha256"]) == 64
    assert len(run["result"]["fills"]) > 0
    # Current settings must not alter the original manifest specification.
    task = claimed(store, "replay", {"run_id": run["id"]})
    worker.execute_task(store, task["id"])
    replay_task = store.task(task["id"])
    assert replay_task["status"] == "succeeded", replay_task
    replay = store.get_document(replay_task["result_id"])
    assert replay["run_kind"] == "replay"
    assert replay["original_run_id"] == run["id"]
    assert replay["result"]["exact_match"] is True
    assert replay["result"]["difference_count"] == 0
    assert replay["result"]["workbench_data_fetch_performed"] is False
    changed_provenance = {**run["provenance"], "source_sha256": "0" * 64}
    original_payload = {key: value for key, value in run.items() if key not in {"id", "kind", "created_at"}}
    foreign = store.add_document("run", {**original_payload, "provenance": changed_provenance}, "different-code-run")
    task = claimed(store, "replay", {"run_id": foreign["id"]})
    worker.execute_task(store, task["id"])
    assert store.task(task["id"])["error"]["code"] == "REPLAY_CODE_MISMATCH"


def test_replay_mismatch_is_failure_with_exact_safe_paths(store, monkeypatch):
    snapshot_doc = store.publish_snapshot(make_demo_snapshot())
    snapshot = read_snapshot(store.root / "snapshots", snapshot_doc["id"])
    spec = {"strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": "1"}}, "end_date": "2012-01-10"}
    strategy = store.add_document("strategy", {"spec": spec})
    original = worker.run_backtest(spec, snapshot)
    run = store.add_document("run", {"run_kind": "backtest", "strategy_id": strategy["id"], "snapshot_id": snapshot_doc["id"],
                                     "result": original, "provenance": worker.build_identity()})
    from copy import deepcopy
    changed = deepcopy(original)
    changed["equity_curve"][0]["equity"] = "SECRET_FIXTURE_SHOULD_NOT_BE_IN_DIFF"
    monkeypatch.setattr(worker, "run_backtest", lambda *_, **_kwargs: changed)
    task = claimed(store, "replay", {"run_id": run["id"]})
    worker.execute_task(store, task["id"])
    result = store.task(task["id"])
    assert result["status"] == "failed"
    report = store.get_document(result["result_id"])["result"]
    assert report["exact_match"] is False
    assert report["difference_paths"] == ["/equity_curve/0/equity"]
    assert "SECRET_FIXTURE" not in json.dumps(report)
    assert worker._difference_paths({"one": 1}, {"one": 1.0})["difference_count"] == 1


def test_research_derives_account_status_does_not_trust_request(store, monkeypatch):
    snapshot = store.publish_snapshot(make_demo_snapshot())
    inputs = {"run_kind": "backtest", "snapshot_id": snapshot["id"], "result": {"status": "completed", "accounting_validated": False,
              "evidence": "synthetic", "equity_curve": [{"date": "2024-01-02", "return": 0.0}]}}
    baseline = store.add_document("run", inputs, "baseline")
    candidate = store.add_document("run", inputs, "candidate")
    observed = {}
    def compare(protocol, *_):
        observed.update(protocol)
        return {"status": "blocked", "reason": {"code": "ACCOUNTING_NOT_VALIDATED"}}
    monkeypatch.setattr(worker, "compare_returns", compare)
    task = claimed(store, "research", {"baseline_run_id": baseline["id"], "candidate_run_ids": [candidate["id"]],
           "protocol": {"candidate_family": [candidate["id"]], "accounting_validated": True}})
    worker.execute_task(store, task["id"])
    assert observed["accounting_validated"] is False
    run = store.get_document(store.task(task["id"])["result_id"])
    assert run["result"]["real_market_conclusion_available"] is False
    assert store.task(task["id"])["status"] == "blocked"


def enqueue_slow_strategy(store, marker):
    snapshot = store.publish_snapshot(make_demo_snapshot())
    source = f"import os, time\nfrom pathlib import Path\nPath({str(marker)!r}).write_text(str(os.getpid()))\ntime.sleep(30)\n"
    strategy = store.add_document("strategy", {"spec": {"strategy": {"kind": "python", "source": source,
        "trusted_code_ack": True, "price_basis": "raw", "warmup": 0, "required_fields": ["close"],
        "availability": "after_publication", "universe": ["DEMO_SH"]}}})
    settings = store.meta("settings")
    settings["timeout_seconds"] = 1
    store.set_meta("settings", settings)
    return store.enqueue("backtest", {"strategy_id": strategy["id"], "snapshot_id": snapshot["id"]})


def test_real_worker_hard_timeout_stops_strategy_process(store, tmp_path):
    marker = tmp_path / "started"
    task = enqueue_slow_strategy(store, marker)
    assert worker.run_worker(store, once=True) == 0
    assert marker.exists()
    result = store.task(task["id"])
    assert result["status"] == "interrupted"
    assert result["error"]["code"] == "TASK_TIMEOUT"
    assert store.documents("run") == []


def test_worker_crash_keeps_lock_until_orphan_os_deadline(store, tmp_path):
    marker = tmp_path / "started"
    task = enqueue_slow_strategy(store, marker)
    parent = subprocess.Popen(worker.entry_command("--workspace", store.root, "--worker", "--once"),
        cwd=Path(worker.__file__).resolve().parents[1], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        start_new_session=True)
    child_pid = None
    try:
        deadline = time.monotonic() + 5
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert marker.exists()
        child_pid = int(marker.read_text())
        parent.kill()
        parent.wait(timeout=5)
        # The replacement must not reclaim or duplicate the orphan's account.
        assert worker.run_worker(store, once=True) == 2
        assert store.task(task["id"])["status"] == "running"
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            try:
                with worker.WorkerLock(store):
                    break
            except worker.WorkerBusy:
                time.sleep(0.05)
        else:
            pytest.fail("orphan did not release its lock at its own OS deadline")
        assert worker.run_worker(store, once=True) == 0
        assert store.task(task["id"])["status"] == "interrupted"
        assert store.documents("run") == []
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=5)
        if child_pid is not None:
            try:
                os.killpg(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
