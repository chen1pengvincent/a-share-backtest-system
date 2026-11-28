#!/usr/bin/env python3
"""Isolated real-process acceptance; synthetic inputs are never market evidence.

Only processes created by this driver may be stopped.  The production source
is copied before use so concurrent development cannot invalidate checkpoints.
No credentials, network transports, launch agents, OS clocks or live accounts
are accessed or changed by this script.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def require(value, message):
    if not value:
        raise AssertionError(message)


def process_snapshot():
    """Read only process identity; omit command lines and environment."""
    snapshot = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,pgid=,state=,lstart="],
        capture_output=True, text=True, check=True)
    rows = {}
    for line in snapshot.stdout.splitlines():
        fields = line.split(None, 4)
        if len(fields) == 5:
            rows[int(fields[0])] = {"pid": int(fields[0]), "ppid": int(fields[1]),
                "pgid": int(fields[2]), "state": fields[3], "started": fields[4]}
    return rows


def process_family(parent):
    """macOS ps has no Linux --ppid/-P selector."""
    rows = process_snapshot()
    owned, frontier = [], [parent]
    while frontier:
        owner = frontier.pop()
        for row in rows.values():
            if row["ppid"] == owner:
                owned.append(row); frontier.append(row["pid"])
    return owned


def freeze(output):
    from lqw.build_info import build_identity
    identity = build_identity()
    target = output / "source"
    target.mkdir()
    for relative, expected in identity["files"].items():
        raw = (ROOT / relative).read_bytes()
        require(hashlib.sha256(raw).hexdigest() == expected, "source changed while copying")
        path = target / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    script = target / "scripts" / Path(__file__).name
    shutil.copyfile(Path(__file__), script)
    require(build_identity() == identity, "source changed while freezing")
    write_json(output / "source-identity.json", identity)
    return script


def injected_network_task(output, workspace, network_mode="injected"):
    """Exercise the dispatcher with either an injected or real OS failure."""
    import httpx
    from unittest.mock import patch
    from lqw import v04_ingestion as ingestion
    from lqw.data import TushareClient
    from lqw.store import Store
    from lqw.worker import WorkerLock, execute_task
    require(workspace.resolve().is_relative_to(output / "workspaces"), "fault injection escaped its workspace")
    store = Store(workspace)
    calls = []
    local_socket = None
    local_address = None
    refused_errno = None
    if network_mode == "loopback":
        import socket
        local_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        local_socket.bind(("127.0.0.1", 0))
        local_address = local_socket.getsockname()
        # Retaining a bound, non-listening socket prevents another service from
        # taking this address.  TCP fails before any HTTP/TLS; on this Mac a
        # bound non-listening endpoint times out rather than returning ECONNREFUSED.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(1)
            refused_errno = probe.connect_ex(local_address)
        require(refused_errno != 0, "isolated non-listening socket unexpectedly accepted")
    def wire(request):
        body = json.loads(request.content)
        calls.append({"api": body["api_name"], "params": body["params"]})
        raise httpx.ConnectError("engineered offline transport", request=request)
    def factory(**kwargs):
        if network_mode == "injected":
            return TushareClient("engineering-fake-never-sent", transport=httpx.MockTransport(wire), max_attempts=1, min_interval=0, **kwargs)
        transport = httpx.HTTPTransport(proxy="http://127.0.0.1:" + str(local_address[1]), retries=0, verify=True, trust_env=False)
        client = TushareClient("engineering-fake-never-sent", transport=transport, max_attempts=1, min_interval=0, **kwargs)
        request = client.request
        def actual_request(api, params, *, limit):
            call = {"api":api,"params":params,"limit":limit}
            calls.append(call)
            started = time.monotonic()
            result = request(api, params, limit=limit)
            call.update(provider_status=result.get("status"), accepted=result.get("accepted"),
                provider_attempts=result.get("attempts"), http_status=result.get("http_status"), elapsed_seconds=time.monotonic()-started)
            return result
        client.request = actual_request
        return client
    original = ingestion.run_update
    def injected(*args, **kwargs):
        day = args[2]
        return original(*args, **kwargs, _client_factory=factory,
            _now=lambda: datetime.fromisoformat(day + "T21:00:00+08:00"))
    try:
        with WorkerLock(store) as fd:
            task = store.claim("engineering-network-fault-process-" + str(os.getpid()))
            require(task and task["kind"] == "v04_update", "no update to inject")
            with patch.object(ingestion, "run_update", injected):
                execute_task(store, task["id"], lock_fd=fd)
    finally:
        if local_socket:
            local_socket.close()
    write_json(output / (task["id"] + "-network-" + network_mode + ".json"), {
        "task_id": task["id"], "pid": os.getpid(), "external_http_requests": 0,
        "fault_injection": network_mode == "injected",
        "transport": "httpx.MockTransport" if network_mode == "injected" else "httpx.HTTPTransport",
        "os_network_failure": network_mode == "loopback", "bound_non_listening_loopback": local_address,
        "os_connection_errno": refused_errno, "engineered_clock": True, "calls": calls})


class Acceptance:
    def __init__(self, output, loops, dates):
        from lqw.build_info import build_identity
        from lqw import v04_service as service
        self.output, self.loops, self.dates = output, loops, dates
        self.processes = []
        self.records = {"schema_version": "v04-real-process-acceptance-1",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "source": build_identity(), "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "evidence_kind": "synthetic_engineering_real_processes",
            "network_used": False, "system_clock_changed": False,
            "limitations": ["不是市场策略效果证据", "未模拟整机睡眠或重启", "每日历史重算不能证明真实交易日的按时通知"],
            "scenarios": {}}
        self.fixture = service.demo_dataset()
        self.base = service.templates()
        self.factor = dict(self.base["python_factor"])
        self.factor["source"] = self.factor["source"].replace("    values = {}", f"    workload = 0\n    for i in range({loops}):\n        workload = (workload + i) % 100003\n    values = {{}}")
        self.study = dict(self.base["study_template"])
        self.study.update(start_date=self.fixture["calendar"][21], end_date=self.fixture["calendar"][20+dates])

    def save(self):
        write_json(self.output / "report.json", self.records)

    def record(self, name, value):
        self.records["scenarios"][name] = {"status": "passed", **value}
        self.save()
        print(json.dumps({"scenario": name, "status": "passed"}), flush=True)

    def setup(self, name, timeout):
        from lqw.store import Store
        from lqw import v04_service as service
        store = Store(self.output / "workspaces" / name)
        store.set_meta("settings", {"timeout_seconds": timeout})
        dataset = service.save_dataset(store, self.fixture)
        return store, {"type": "factor", "dataset_id": dataset["id"], "factor": self.factor, "study": self.study}

    def spawn(self, store, *, once=False):
        log = self.output / (store.root.name + f"-worker-{len(self.processes)}.log")
        command = [sys.executable, "-m", "lqw", "--workspace", str(store.root), "--worker"]
        if once:
            command.append("--once")
        with log.open("wb") as sink:
            child = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                stdout=sink, stderr=subprocess.STDOUT, start_new_session=True,
                env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.processes.append(child)
        return child

    def stop(self, child):
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill(); child.wait(timeout=5)

    def wait(self, predicate, *, seconds=180, label="condition", store=None):
        deadline = time.monotonic() + seconds
        maximum_running = 0
        while time.monotonic() < deadline:
            if store is not None:
                running = sum(t["status"] == "running" for t in store.tasks())
                maximum_running = max(maximum_running, running)
                require(running <= 1, "multiple running tasks in one workspace")
            result = predicate()
            if result:
                return result, maximum_running
            time.sleep(0.05)
        raise AssertionError("timed out: " + label)

    def steps(self, store, root):
        return {row["id"]: row for row in store.iter_documents("v04_factor_step")
                if row["signature"]["checkpoint_id"] == root}

    def hashes(self, store, root):
        from lqw.store import digest
        return {key: digest(row) for key, row in self.steps(store, root).items()}

    def completed(self, store, root):
        for task in store.tasks():
            if task["status"] == "succeeded" and task["payload"].get("root_task_id", task["id"]) == root:
                return task
        bad = [t for t in store.tasks() if t["status"] in {"blocked", "failed"} and t["payload"].get("root_task_id", t["id"]) == root]
        if bad:
            raise AssertionError("research failed: " + json.dumps(bad))
        return None

    def result_signature(self, store, task):
        from lqw.v04_result_rows import iter_table
        from lqw.store import digest
        result = store.get_document(task["result_id"])["result"]
        names = ("rows", "conditional_rows", "coverage", "group_members", "split_training", "split_purged_overlap", "split_validation")
        tables = {name: list(iter_table(store, result, name)) for name in names}
        return {"tables": {name: {"rows": len(rows), "sha256": digest(rows)} for name, rows in tables.items()},
            "metrics_sha256": digest({key: result.get(key) for key in ("status", "rank_stability", "full_declared_scope_complete", "labels_complete", "daily_factor_values_available")})}

    def check_preserved(self, store, root, before):
        current = self.hashes(store, root)
        require(all(current.get(k) == v for k,v in before.items()), "committed checkpoints changed")
        require(len(current) == self.dates, "missing or duplicate business dates")
        require(len({row["date"] for row in self.steps(store, root).values()}) == self.dates, "duplicate date")
        return {"before": before, "after": current, "complete_dates": self.dates}

    def retry_api(self, store, task_id):
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        from lqw.app import create_app
        from lqw.security import SessionGuard, Keychain
        guard = SessionGuard("127.0.0.1:18765")
        with patch.object(Keychain, "status", return_value={"configured": False, "status": "engineering_no_credentials"}):
            with TestClient(create_app(store, guard), base_url=guard.origin) as client:
                session = client.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
                require(session.status_code == 200, "session creation failed")
                client.headers.update({"Origin": guard.origin, "X-CSRF-Token": session.json()["csrf"]})
                result = client.post("/api/v1/tasks/" + task_id + "/retry", json={})
                require(result.status_code == 200, "retry API failed")
                return store.task(result.json()["task_id"])

    def priority(self):
        from lqw import v04_service as service
        store, payload = self.setup("priority", 60)
        strategy = service.save_strategy(store, self.base["momentum"])
        service.create_strategy_account(store, strategy["id"], "engineering-historical", "10000", mode="historical_replay")
        original = store.enqueue("v04_research", payload)
        worker = self.spawn(store)
        self.wait(lambda: len(self.steps(store, original["id"])) >= 2, label="first checkpoints", store=store)
        before = self.hashes(store, original["id"])
        daily = store.enqueue("v04_daily", {"account_id": "engineering-historical", "dataset_id": payload["dataset_id"], "date": self.study["start_date"]})
        finished, maximum = self.wait(lambda: self.completed(store, original["id"]), label="priority continuation", store=store)
        daily = store.task(daily["id"])
        old = store.task(original["id"])
        require(old["status"] == "interrupted" and old["error"]["code"] == "DAILY_PRIORITY", "research did not yield")
        require(daily["status"] == "succeeded", "daily task failed")
        require(daily["started_at"] <= finished["started_at"], "continuation ran before daily")
        checkpoints = self.check_preserved(store, original["id"], before)
        self.baseline_signature = self.result_signature(store, finished)
        baseline = store.enqueue("v04_research", payload)
        baseline, _ = self.wait(lambda: self.completed(store, baseline["id"]), label="independent baseline", store=store)
        require(self.result_signature(store, baseline) == self.baseline_signature, "resumption differs from fresh full calculation")
        self.stop(worker)
        self.record("priority_and_exact_resume", {"workspace": str(store.root), "original": old, "daily": daily, "continuation": finished,
            "baseline": baseline, "baseline_equal": True, "result_signature": self.baseline_signature,
            "checkpoints": checkpoints, "maximum_sampled_running": maximum, "worker_pid": worker.pid})

    def cancel(self):
        store, payload = self.setup("cancel", 60)
        task = store.enqueue("v04_research", payload)
        worker = self.spawn(store)
        self.wait(lambda: len(self.steps(store, task["id"])) >= 2, label="cancel checkpoints", store=store)
        before = self.hashes(store, task["id"])
        store.cancel(task["id"])
        self.wait(lambda: store.task(task["id"])["status"] == "cancelled", label="cancellation", store=store)
        time.sleep(0.7)
        self.stop(worker)
        require(len(store.tasks()) == 1 and not list(store.iter_documents("v04_run")), "cancelled task retried or published")
        after = self.hashes(store, task["id"])
        require(all(after.get(k) == v for k,v in before.items()), "cancel changed committed checkpoint")
        self.record("cancel_without_automatic_retry", {"workspace": str(store.root), "task": store.task(task["id"]), "before": before, "after": after})

    def crash(self):
        store, payload = self.setup("crash", 6)
        original = store.enqueue("v04_research", payload)
        supervisor = self.spawn(store)
        self.wait(lambda: len(self.steps(store, original["id"])) >= 1, label="precrash checkpoint", store=store)
        before = self.hashes(store, original["id"])
        family = process_family(supervisor.pid)
        child_pids = [row["pid"] for row in family if row["ppid"] == supervisor.pid]
        require(child_pids, "no real task child found")
        supervisor.kill(); supervisor.wait(timeout=5)
        competitor = self.spawn(store, once=True)
        code = competitor.wait(timeout=5)
        require(code == 2 and store.task(original["id"])["status"] == "running", "orphan child did not retain lock")
        # The killed parent's child retains the flock until its own OS deadline.
        # Probe using real workers; every refused owner must leave task untouched.
        probes = [{"pid": competitor.pid, "exit_code": code}]
        deadline = time.monotonic() + 15
        recovered = False
        while time.monotonic() < deadline:
            time.sleep(0.4)
            replacement = self.spawn(store, once=True)
            code = replacement.wait(timeout=5)
            probes.append({"pid": replacement.pid, "exit_code": code})
            if code == 0:
                recovered = True; break
            require(code == 2, "unexpected recovery exit")
        require(recovered and store.task(original["id"])["status"] == "interrupted", "stale running task not recovered")
        require(len(store.tasks()) == 1 and not list(store.iter_documents("v04_run")), "crash blindly replayed or published")
        retry = self.retry_api(store, original["id"])
        require(retry["payload"]["root_task_id"] == original["id"], "retry lost root")
        store.set_meta("settings", {"timeout_seconds": 60})
        replacement = self.spawn(store)
        finished, _ = self.wait(lambda: self.completed(store, original["id"]), label="crash retry finish", store=store)
        self.stop(replacement)
        checkpoints = self.check_preserved(store, original["id"], before)
        require(self.result_signature(store, finished) == self.baseline_signature, "crash retry differs from baseline")
        self.record("supervisor_sigkill_lock_and_api_resume", {"workspace": str(store.root), "killed_pid": supervisor.pid,
            "task_child_pids": child_pids, "lock_probes": probes, "original": store.task(original["id"]), "retry": finished,
            "process_family_before_sigkill": family,
            "requires_user_retry": True, "baseline_equal": True, "checkpoints": checkpoints})

    def slicing_and_idempotency(self):
        store, payload = self.setup("slices", 3)
        with ThreadPoolExecutor(max_workers=8) as pool:
            tasks = list(pool.map(lambda _: store.enqueue("v04_research", payload, "concurrent-one-request"), range(16)))
        require(len({t["id"] for t in tasks}) == 1, "concurrent submission duplicated")
        root = tasks[0]["id"]
        worker = self.spawn(store)
        finished, maximum = self.wait(lambda: self.completed(store, root), label="automatic time slices", store=store)
        self.stop(worker)
        slices = list(store.iter_documents("v04_time_slice"))
        require(slices, "workload did not reach real time slice boundary")
        require(all(row["completed_dates"] > row["prior_completed_dates"] for row in slices), "slice without durable progress")
        require(self.result_signature(store, finished) == self.baseline_signature, "sliced result differs from baseline")
        checkpoints = self.check_preserved(store, root, {})
        self.record("automatic_slices_and_concurrent_submit", {"workspace": str(store.root), "concurrent_requests": 16,
            "unique_original_task_ids": 1, "time_slices": slices, "tasks": store.tasks(), "checkpoints": checkpoints,
            "baseline_equal": True, "maximum_sampled_running": maximum})

    def descendant_lifecycle(self):
        store, payload = self.setup("descendant-lifecycle", 60)
        payload["factor"] = dict(payload["factor"])
        payload["factor"]["source"] = payload["factor"]["source"].replace(f"range({self.loops})", "range(50000000)")
        task = store.enqueue("v04_research", payload)
        supervisor = self.spawn(store)
        self.wait(lambda: len(self.steps(store, task["id"])) >= 1, label="first completed strategy date", seconds=30, store=store)
        family, _ = self.wait(lambda: (rows if len(rows := process_family(supervisor.pid)) >= 2 else None), label="strategy descendant", seconds=20)
        descendants = [row for row in family if row["ppid"] != supervisor.pid]
        require(descendants, "strategy descendant not observed")
        store.cancel(task["id"])
        self.wait(lambda: store.task(task["id"])["status"] == "cancelled", label="descendant cancellation", store=store)
        cancelled_at = time.monotonic()
        snapshots = []
        while time.monotonic() - cancelled_at < 10:
            current = process_snapshot()
            alive = [row for old in descendants if (row := current.get(old["pid"]))
                     and row["started"] == old["started"] and not row["state"].startswith("Z")]
            snapshots.append({"seconds_after_cancelled": time.monotonic() - cancelled_at, "alive": alive})
            if not alive:
                break
            time.sleep(0.05)
        self.stop(supervisor)
        detail = {"workspace": str(store.root), "process_family_before_cancel": family,
            "task": store.task(task["id"]), "snapshots_after_cancelled": snapshots,
            "outlived_cancelled_task": bool(snapshots[0]["alive"])}
        self.records["scenarios"]["strategy_descendant_lifecycle"] = detail
        self.save()
        require(not snapshots[-1]["alive"], "strategy descendant exceeded cleanup bound")
        require(not detail["outlived_cancelled_task"], "strategy descendant remains alive after task is marked cancelled")
        self.record("strategy_descendant_lifecycle", detail)

    def scheduler_controls(self):
        from lqw import v04_scheduler as scheduler, v04_service as service, v04_execution as execution, v04_ingestion as ingestion
        from lqw.store import Store, digest
        from lqw.v04_strategy import execution_configuration
        source_path = self.output / "recorded-seed.json"
        raw = source_path.read_bytes()
        seed = json.loads(raw)
        require(seed["evidence_kind"] == "recorded", "control seed must be an existing recorded artifact")
        store = Store(self.output / "workspaces" / "scheduler-controls")
        store.set_meta("settings", {"timeout_seconds": 60})
        dataset = service.save_dataset(store, seed)
        strategy_definition = deepcopy(self.base["momentum"])
        strategy_definition["universe"]["markets"] = sorted({row["market"] for row in seed["securities"]})
        strategy = service.save_strategy(store, strategy_definition)
        def account(identity):
            # Isolated lifecycle fixture: this does not pass or replace the app's
            # strategy-validation/activation workflow and is never a real account.
            execution.create_account(store, account_id=identity, initial_cash="10000",
                execution_config=execution_configuration(strategy["definition"]),
                strategy_family_id=strategy["definition"]["family_id"], mode="live", evidence="recorded")
            store.add_document("v04_account_binding", {"account_id": identity, "strategy_id": strategy["id"],
                "mode": "live", "initial_cash": "10000.00"}, "v04-binding-" + digest(identity))
        account("engineering-live-mode-fixture")
        actual = datetime.now().astimezone()
        future = next(day for day in seed["calendar"] if day > actual.date().isoformat())
        moment = lambda clock: datetime.fromisoformat(future + "T" + clock + "+08:00")
        config = scheduler.configure_schedule(store, "engineering-live-mode-fixture", {
            "enabled": True, "source_family": seed["source_family"], "start_date": future,
            "reason": "isolated engineering clock fixture; never production activation"}, now=moment("21:00:00"))
        runner = lambda *args, **kwargs: SimpleNamespace(returncode=1)
        selected = scheduler.tick(store, now=moment("21:30:00"), notification_runner=runner)
        require(len(selected["enqueued"]) == 1, "one daily selection expected")
        original = store.task(selected["enqueued"][0])
        supervisor = self.spawn(store)
        family, _ = self.wait(lambda: (rows if (rows := process_family(supervisor.pid)) else None), seconds=15, label="daily task child")
        child = next(row for row in family if row["ppid"] == supervisor.pid)
        os.kill(child["pid"], signal.SIGKILL)
        self.wait(lambda: store.task(original["id"])["status"] == "interrupted", label="daily interruption", store=store)
        self.wait(lambda: store.meta("v04_scheduler_monitor_status", {}).get("status") == "running", label="background monitor starts automatically")
        monitor = store.meta("v04_scheduler_monitor_status")
        interrupted = scheduler.tick(store, now=moment("21:31:00"), notification_runner=runner)
        alerts = list(store.iter_documents("v04_schedule_alert"))
        require(any(row["code"] == "task_interrupted:" + original["id"] for row in alerts), "missing daily interruption alert")
        retry = self.retry_api(store, original["id"])
        self.wait(lambda: store.task(retry["id"])["status"] in {"succeeded", "failed", "blocked"}, label="daily API retry terminal", store=store)
        repeated = scheduler.tick(store, now=moment("21:40:00"), notification_runner=runner)
        state = scheduler.schedule_state(store)
        require(len(state["dispatches"]) == 1 and not repeated["enqueued"], "daily was dispatched twice")
        require(state["dispatches"][0]["current_task"]["id"] == retry["id"], "schedule still points to old failure")
        require(state["dispatches"][0]["current_task"]["verified_retry_chain"] == [original["id"], retry["id"]], "retry lineage lost")
        require(all(row["delivery_confirmed"] is False for row in state["notification_attempts"]), "mock became delivered notification")
        account("engineering-late-real-clock")
        past = max(day for day in seed["calendar"] if day < actual.date().isoformat())
        late_task = store.enqueue("v04_daily", {"account_id": "engineering-late-real-clock", "dataset_id": dataset["id"], "date": past})
        self.wait(lambda: store.task(late_task["id"])["status"] in {"succeeded", "blocked", "failed"}, label="past-day actual-clock calculation", store=store)
        late_task = store.task(late_task["id"])
        require(late_task["status"] == "succeeded", "late calculation did not finish")
        late = store.get_document(late_task["result_id"])
        require(late["publication"] is None and late["status"] == "late_computed_not_published", "past-day signal was published")
        self.stop(supervisor)
        # Missing sources stay missing; there is no substitute market fixture.
        missing_store = Store(self.output / "workspaces" / "missing-source")
        for item in store.iter_documents("v04_strategy"):
            missing_store.add_document(item["kind"], {k:v for k,v in item.items() if k not in {"id","kind","created_at"}}, item["id"])
        execution.create_account(missing_store, account_id="engineering-missing", initial_cash="10000",
            execution_config=execution_configuration(strategy["definition"]), strategy_family_id=strategy["definition"]["family_id"], mode="live", evidence="recorded")
        missing_store.add_document("v04_account_binding", {"account_id":"engineering-missing","strategy_id":strategy["id"],"mode":"live","initial_cash":"10000.00"}, "v04-binding-"+digest("engineering-missing"))
        scheduler.configure_schedule(missing_store, "engineering-missing", {"enabled":True,"source_family":seed["source_family"],"start_date":future,"reason":"engineering missing input"}, now=moment("21:00:00"))
        missing = scheduler.tick(missing_store, now=moment("23:01:00"), notification_runner=runner)
        require(not missing["enqueued"] and not missing_store.tasks(), "missing input generated work")
        missing_alerts = list(missing_store.iter_documents("v04_schedule_alert"))
        require({"input_before_freeze_missing", "publication_deadline_missed"} <= {row["code"] for row in missing_alerts}, "missing or late alert omitted")
        self.record("daily_interruption_retry_late_and_missing", {"workspace": str(store.root),
            "seed_sha256": hashlib.sha256(raw).hexdigest(), "seed_bytes_unchanged": True,
            "account_setup": "isolated engine live-mode fixture; activation workflow not tested",
            "schedule_clock": "explicit engineering future clock", "actual_server_clock_late_check": True,
            "original": store.task(original["id"]), "retry": store.task(retry["id"]), "schedule_state": state,
            "first_tick": selected, "interrupted_tick": interrupted, "repeated_tick": repeated,
            "background_monitor_without_manual_tick": monitor, "late_task": late_task,
            "late_result": {"id":late["id"],"status":late["status"],"publication":late["publication"]},
            "missing_tick":missing,"missing_alerts":missing_alerts,"os_notification_requested":False})
        config = ingestion.save_update_config(store, {"name":"engineering offline update","source_family":seed["source_family"],
            "seed_dataset_id":dataset["id"],"security_map":{row["security_id"]:row["code"] for row in seed["securities"]},
            "history_sessions":1,"max_requests":2,"refresh_time":"20:30"})
        update = store.enqueue("v04_update", {"config_id":config["id"],"date":future,"purpose":"signal"})
        def fault_process():
            result = subprocess.run([sys.executable, str(Path(__file__)), "--output", str(self.output),
                "--frozen-driver", "--fault-task-workspace", str(store.root)], cwd=ROOT, timeout=30, check=False)
            require(result.returncode == 0, "network fault child failed")
        fault_process()
        require(store.task(update["id"])["status"] == "blocked", "offline task did not block")
        retry = self.retry_api(store, update["id"])
        fault_process()
        require(store.task(retry["id"])["status"] == "blocked", "offline retry did not block")
        attempts, runs = list(store.iter_documents("v04_update_attempt")), list(store.iter_documents("v04_update_run"))
        require(len(attempts) == 2 and len(runs) == 2, "offline retry reset budget or dropped history")
        require(all(not row.get("formal_signal_eligible") and row.get("dataset_id") is None for row in runs), "offline input was promoted")
        self.record("network_failure_injected_real_task_process", {"workspace":str(store.root), "fault_injection":True,
            "actual_network_disabled":False,"real_http_requests":0,"clock":"explicit engineering future clock",
            "task":store.task(update["id"]),"retry":store.task(retry["id"]),"attempts":attempts,"runs":runs,
            "request_budget_preserved":True})

    def os_network_controls(self):
        from lqw import v04_service as service, v04_ingestion as ingestion
        from lqw.store import Store
        seed = json.loads((self.output / "recorded-seed.json").read_bytes())
        store = Store(self.output / "workspaces" / "os-network-failure")
        dataset = service.save_dataset(store, seed)
        day = next(day for day in seed["calendar"] if day > datetime.now().astimezone().date().isoformat())
        config = ingestion.save_update_config(store, {"name":"isolated OS network failure","source_family":seed["source_family"],
            "seed_dataset_id":dataset["id"],"security_map":{row["security_id"]:row["code"] for row in seed["securities"]},
            "history_sessions":1,"max_requests":2,"refresh_time":"20:30"})
        original = store.enqueue("v04_update", {"config_id":config["id"],"date":day,"purpose":"signal"})
        records = []
        task = original
        for index in range(2):
            result = subprocess.run([sys.executable, str(Path(__file__)), "--output", str(self.output), "--frozen-driver",
                "--fault-task-workspace", str(store.root), "--network-mode", "loopback"], cwd=ROOT, timeout=30, check=False)
            require(result.returncode == 0, "OS network failure child did not finish")
            task = store.task(task["id"])
            require(task["status"] == "blocked", "OS connection failure did not block update")
            proof = json.loads((self.output / (task["id"] + "-network-loopback.json")).read_bytes())
            require(proof["os_network_failure"] and proof["os_connection_errno"] != 0 and len(proof["calls"]) == 1,
                "OS connection failure not proven")
            require(proof["calls"][0]["provider_status"] in {"network_error","network_timeout"}
                and proof["calls"][0]["accepted"] is False and proof["calls"][0]["http_status"] is None,
                "real transport did not record a network failure")
            records.append({"task":task,"network":proof})
            if index == 0:
                task = self.retry_api(store, task["id"])
        attempts, runs = list(store.iter_documents("v04_update_attempt")), list(store.iter_documents("v04_update_run"))
        require(len(attempts) == 2 and len(runs) == 2, "OS failure request budget was reset")
        require(all(row["status"] == "blocked" and not row.get("formal_signal_eligible") and row.get("dataset_id") is None for row in runs), "OS failure produced qualified data")
        require(len(list(store.iter_documents("v04_dataset"))) == 1, "OS failure published a new dataset")
        self.record("real_os_network_failure_and_cumulative_retry", {"workspace":str(store.root),
            "records":records,"attempts":attempts,"runs":runs,"request_budget_preserved":True,
            "external_http_requests":0,"system_network_settings_changed":False,
            "clock":"explicit engineering future clock","transport":"actual httpx.HTTPTransport via bound non-listening loopback proxy"})

    def run(self, section="runtime"):
        try:
            self.save()
            if section == "lifecycle":
                self.descendant_lifecycle()
            elif section == "controls":
                self.scheduler_controls()
            elif section == "os-network":
                self.os_network_controls()
            else:
                self.priority()
                self.cancel()
                self.crash()
                self.slicing_and_idempotency()
            self.records["status"] = "passed"
        except BaseException as error:
            self.records["status"] = "failed"
            self.records["failure"] = {"type": type(error).__name__, "message": str(error)}
            raise
        finally:
            for process in self.processes:
                self.stop(process)
            self.records["finished_at"] = datetime.now(timezone.utc).isoformat()
            self.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--frozen-driver", action="store_true")
    parser.add_argument("--loops", type=int, default=8_000_000)
    parser.add_argument("--dates", type=int, default=16)
    parser.add_argument("--section", choices=("runtime", "lifecycle", "controls", "os-network"), default="runtime")
    parser.add_argument("--recorded-seed", type=Path)
    parser.add_argument("--fault-task-workspace", type=Path)
    parser.add_argument("--network-mode", choices=("injected", "loopback"), default="injected")
    args = parser.parse_args()
    output = args.output.resolve()
    require(4 <= args.dates <= 40 and 1_000 <= args.loops <= 50_000_000, "invalid workload")
    if args.frozen_driver:
        require(ROOT == output / "source", "driver must execute frozen source")
        if args.fault_task_workspace:
            injected_network_task(output, args.fault_task_workspace, args.network_mode)
            return
        Acceptance(output, args.loops, args.dates).run(args.section)
    else:
        output.mkdir(parents=True, exist_ok=False)
        script = freeze(output)
        if args.section in {"controls", "os-network"}:
            require(args.recorded_seed is not None, "controls require an unchanged existing recorded seed")
            shutil.copyfile(args.recorded_seed, output / "recorded-seed.json")
        result = subprocess.run([sys.executable, str(script), "--output", str(output), "--frozen-driver", "--loops", str(args.loops), "--dates", str(args.dates), "--section", args.section], cwd=script.parents[1], check=False)
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
