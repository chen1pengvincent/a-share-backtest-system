"""Automatic decisions use fake clocks/OS runners and isolated workspaces only."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import plistlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from lqw import v04_execution as execution, v04_scheduler as scheduler, v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.store import Store, digest
from lqw.v04_strategy import execution_configuration
from lqw import native_notifications as notifications

T, E, N = "2026-10-22", "2026-10-23", "2026-10-26"


def moment(day=T, value="21:30:00"):
    return datetime.fromisoformat(day + "T" + value + "+08:00")


class Notifications:
    def __init__(self, code=0):
        self.calls = []; self.code = code
    def __call__(self, args, **kwargs):
        if args[0] == "/usr/bin/codesign":
            return SimpleNamespace(returncode=0)
        self.calls.append((args, kwargs))
        if self.code == 0:
            request = json.loads(Path(args[args.index("--request") + 1]).read_text())
            report = {key: request[key] for key in ("schema_version", "action", "request_id", "request_nonce")}
            report.update(bundle_id=notifications.BUNDLE_ID, authorization="authorized", alert_setting="enabled", sound_setting="enabled",
                notification_center_setting="enabled", alert_style="banner", request_accepted=True, delivery_confirmed=False,
                status="request_accepted_delivery_unknown")
            reply = Path(args[args.index("--response") + 1])
            reply.write_text(json.dumps(report)); reply.chmod(0o600)
        return SimpleNamespace(returncode=self.code)


@pytest.fixture(autouse=True)
def fake_notification_app(tmp_path, monkeypatch):
    app = tmp_path / notifications.APP_NAME
    executable = app / "Contents/MacOS" / notifications.EXECUTABLE
    executable.parent.mkdir(parents=True); executable.write_bytes(b"fake-notification-program"); executable.chmod(0o700)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": notifications.BUNDLE_ID, "CFBundleExecutable": notifications.EXECUTABLE}))
    monkeypatch.setattr(notifications, "helper_candidates", lambda: [app])
    monkeypatch.setattr(notifications.sys, "platform", "darwin")


class Launchctl:
    def __init__(self, *, bootstrap_fails=False):
        self.loaded = False; self.bootstrap_fails = bootstrap_fails; self.calls = []
    def __call__(self, args, **kwargs):
        self.calls.append(args)
        if args[1] == "print":
            return SimpleNamespace(returncode=0 if self.loaded else 113)
        if args[1] == "bootstrap":
            self.loaded = not self.bootstrap_fails
            return SimpleNamespace(returncode=1 if self.bootstrap_fails else 0)
        if args[1] == "bootout":
            self.loaded = False
        return SimpleNamespace(returncode=0)


def input_data(*, family="declared-local-source", evidence="recorded", missing=False, bse_required=False):
    fixture = service.demo_dataset()
    original = fixture["calendar"][:3]
    mapping = dict(zip(original, (T, E, N)))
    fixture["calendar"] = [T, E, N]
    fixture.update(source_family=family, evidence_kind=evidence,
        calendar_coverage={"verified": True, "exchanges": ["SSE", "SZSE"], "start_date": T, "end_date": N, "source": "explicit-calendar-fixture"})
    bars = []
    for row in fixture["bars"]:
        if row["date"] not in mapping:
            continue
        row = deepcopy(row); row["date"] = mapping[row["date"]]
        row.update(published_at=row["date"] + "T16:00:00+08:00", acquired_at=row["date"] + "T20:00:00+08:00", validated_at=row["date"] + "T21:00:00+08:00")
        terms = row.get("next_session")
        if terms and terms["execute_date"] in mapping:
            terms["execute_date"] = mapping[terms["execute_date"]]
            terms.update(known_at=row["published_at"], acquired_at=row["acquired_at"], validated_at=row["validated_at"])
        else:
            row.pop("next_session", None)
        bars.append(row)
    fixture["bars"] = bars[1:] if missing else bars
    return fixture


def setup_account(store, **binding_updates):
    strategy = service.save_strategy(store, service.templates()["momentum"])
    execution.create_account(store, account_id="account", initial_cash="10000", execution_config=execution_configuration(strategy["definition"]),
        strategy_family_id=strategy["definition"]["family_id"], mode="live", evidence="recorded")
    store.add_document("v04_account_binding", {"account_id": "account", "strategy_id": strategy["id"], "mode": "live", "initial_cash": "10000.00", **binding_updates}, "v04-binding-" + digest("account"))
    return strategy


def save_input(store, value=None, at="20:00:00"):
    with patch("lqw.store.utcnow", return_value=moment(value=at).isoformat()):
        return service.save_dataset(store, value or input_data())


def enable(store, **updates):
    return scheduler.configure_schedule(store, "account", {"enabled": True, "source_family": "declared-local-source", "reason": "明确启用本机已登记来源", **updates}, now=moment(value="21:00:00"))


def test_no_automatic_work_until_explicitly_enabled_and_2130(tmp_path):
    store = Store(tmp_path); setup_account(store); dataset = save_input(store); notify = Notifications()
    assert scheduler.tick(store, now=moment(), notification_runner=notify)["status"] == "disabled"
    enable(store)
    assert scheduler.tick(store, now=moment(value="21:29:59.999999"), notification_runner=notify)["enqueued"] == []
    result = scheduler.tick(store, now=moment(), notification_runner=notify)
    assert len(result["enqueued"]) == 1 and notify.calls == []
    task = store.task(result["enqueued"][0])
    assert task["kind"] == "v04_daily" and task["payload"]["dataset_id"] == dataset["id"]
    assert task["payload"]["late_computation_only"] is False


def test_linked_schedule_freezes_exact_macro_source_and_never_reselects(tmp_path):
    from lqw import v04_macro_gate as macro
    store = Store(tmp_path)
    definition = {"name": "explicit", "conditions": [{"series_id": "pmi", "operator": "gte", "threshold": "50", "expected_unit": "index"}],
        "combination": "all", "max_age_days": 60, "reason": "fixed-rule-test"}
    with patch("lqw.store.utcnow", return_value=moment(value="20:00:00").isoformat()):
        rule = macro.save_rule(store, definition)
    setup_account(store, micro_mode="linked", macro_rule_id=rule["id"]); save_input(store); enable(store)
    observation = {"series": "pmi", "period": "2026-09", "value": "50.1", "unit": "index",
        "published_at": "2026-09-30T10:00:00+08:00", "acquired_at": "2026-09-30T10:01:00+08:00",
        "source_url": "https://example.test/macro", "source_text": "original", "evidence_kind": "recorded", "revision": "1"}
    with patch("lqw.store.utcnow", return_value=moment(value="20:30:00").isoformat()):
        selected = macro.save_source(store, {"name": "first", "observations": [observation]})
    with patch("lqw.store.utcnow", return_value=moment(value="21:30:00.000001").isoformat()):
        macro.save_source(store, {"name": "too-late", "observations": [{**observation, "value": "49"}]})
    first = scheduler.tick(store, now=moment(), notification_runner=Notifications())
    assert len(first["enqueued"]) == 1
    task = store.task(first["enqueued"][0])
    assert task["payload"]["macro_source_id"] == selected["id"]
    # Even an eligible new input appearing after the dispatch is never swapped
    # into the already frozen selection; the old selection remains reviewable.
    with patch("lqw.store.utcnow", return_value=moment(value="21:00:00").isoformat()):
        macro.save_source(store, {"name": "newer", "observations": [{**observation, "value": "48"}]})
    assert scheduler.tick(store, now=moment(value="22:00:00"), notification_runner=Notifications())["enqueued"] == []
    assert store.task(task["id"])["payload"]["macro_source_id"] == selected["id"]
    assert len(store.documents("v04_schedule_dispatch")) == 1


def test_missing_macro_source_is_frozen_unknown_not_implicit_independent(tmp_path):
    store = Store(tmp_path); setup_account(store, micro_mode="linked", macro_rule_id="fixed-rule")
    save_input(store); enable(store)
    result = scheduler.tick(store, now=moment(), notification_runner=Notifications())
    assert len(result["enqueued"]) == 1
    payload = store.task(result["enqueued"][0])["payload"]
    assert "macro_source_id" in payload and payload["macro_source_id"] is None
    assert "macro" not in payload


def test_concurrent_ticks_and_restarts_keep_one_frozen_input_selection(tmp_path):
    store = Store(tmp_path); setup_account(store); first = save_input(store); enable(store)
    notify = Notifications()
    def one(_):
        return scheduler.tick(Store(tmp_path), now=moment(), notification_runner=notify)
    with ThreadPoolExecutor(max_workers=3) as pool:
        reports = list(pool.map(one, range(3)))
    assert sum(len(row["enqueued"]) for row in reports) == 1
    replacement = input_data(); replacement["name"] = "a newer registered revision"
    save_input(store, replacement, at="21:20:00")
    scheduler.tick(Store(tmp_path), now=moment(value="22:00:00"), notification_runner=notify)
    assert len(store.tasks()) == 1
    assert store.tasks()[0]["payload"]["dataset_id"] == first["id"]


@pytest.mark.parametrize("problem", ["synthetic", "wrong_source", "registered_late", "calendar_unverified"])
def test_missing_or_ineligible_input_waits_without_switching_source(tmp_path, problem):
    store = Store(tmp_path); setup_account(store); data = input_data(missing=problem == "missing")
    if problem == "synthetic":
        data["evidence_kind"] = "synthetic"
    if problem == "wrong_source":
        data["source_family"] = "another-source"
    if problem == "calendar_unverified":
        data["calendar_coverage"]["verified"] = False
    save_input(store, data, at="21:31:00" if problem == "registered_late" else "20:00:00")
    enable(store); notify = Notifications(code=1)
    first = scheduler.tick(store, now=moment(value="22:00:00"), notification_runner=notify)
    second = scheduler.tick(store, now=moment(value="22:00:30"), notification_runner=notify)
    assert first["status"] == second["status"] == "waiting" and store.tasks() == []
    assert len(store.documents("v04_schedule_alert")) == 1 and len(notify.calls) == 1
    receipt = store.documents("v04_notification_attempt")[0]
    assert receipt["status"] == "request_failed" and receipt["delivery_confirmed"] is False


def test_unrelated_missing_security_does_not_block_actual_strategy_dependencies(tmp_path):
    store = Store(tmp_path); setup_account(store); save_input(store, input_data(missing=True)); enable(store)
    result = scheduler.tick(store, now=moment(), notification_runner=Notifications())
    assert len(result["enqueued"]) == 1 and result["alerts"] == []


def test_no_input_after_deadline_also_records_missed_publication(tmp_path):
    store = Store(tmp_path); setup_account(store); enable(store); notify = Notifications()
    scheduler.tick(store, now=moment(), notification_runner=notify)
    scheduler.tick(store, now=moment(value="23:00:00.000001"), notification_runner=notify)
    assert {row["code"] for row in store.documents("v04_schedule_alert")} == {"input_before_freeze_missing", "publication_deadline_missed"}
    assert len(notify.calls) == 2 and store.tasks() == []


def test_notification_os_call_does_not_hold_account_publication_lock(tmp_path):
    store = Store(tmp_path); setup_account(store); enable(store)
    def lock_probe(*args, **kwargs):
        import fcntl, os
        descriptor = os.open(tmp_path / ".publish.lock", os.O_RDWR)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)
        return SimpleNamespace(returncode=0)
    scheduler.tick(store, now=moment(), notification_runner=lock_probe)
    assert len(store.documents("v04_notification_dispatch")) == len(store.documents("v04_notification_attempt")) == 1


def test_late_restore_only_enqueues_late_computation_and_does_not_claim_notification_delivery(tmp_path):
    store = Store(tmp_path); setup_account(store); save_input(store); enable(store); notify = Notifications()
    result = scheduler.tick(store, now=moment(value="23:00:00.000001"), notification_runner=notify)
    assert store.task(result["enqueued"][0])["payload"]["late_computation_only"] is True
    assert get_latest_cash(store) == "10000.00"
    receipt = store.documents("v04_notification_attempt")[0]
    assert receipt["status"] == "request_accepted_delivery_unknown" and receipt["delivery_confirmed"] is False


def test_zero_process_exit_without_native_reply_is_failure_and_is_not_repeated(tmp_path):
    store = Store(tmp_path); setup_account(store); enable(store)
    calls = []
    def no_reply(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(returncode=0)
    scheduler.tick(store, now=moment(), notification_runner=no_reply)
    scheduler.tick(store, now=moment(value="22:00:00"), notification_runner=no_reply)
    receipt, = store.documents("v04_notification_attempt")
    assert receipt["status"] == "request_failed" and receipt["notification_error"] == "helper_report_invalid"
    assert receipt["native_notification"] is None and receipt["delivery_confirmed"] is False
    assert len([args for args in calls if args[0] == "/usr/bin/open"]) == 1
    assert len(store.documents("v04_notification_dispatch")) == 1


def get_latest_cash(store):
    return execution.get_account(store, "account")["cash"]


def test_restored_instance_requires_explicit_schedule_reconfirmation(tmp_path):
    source = Store(tmp_path / "source"); setup_account(source); save_input(source); enable(source)
    target = Store(tmp_path / "target")
    with source.connect() as old, target.connect() as new:
        new.executemany("INSERT INTO documents VALUES(?,?,?,?,?)", old.execute("SELECT * FROM documents").fetchall())
    state = scheduler.schedule_state(target)
    assert state["schedules"][0]["requires_reconfirmation"] is True and state["schedules"][0]["enabled"] is False
    assert scheduler.tick(target, now=moment(), notification_runner=Notifications())["status"] == "disabled"


def test_task_failure_persists_an_in_app_alert_once(tmp_path):
    store = Store(tmp_path); setup_account(store); save_input(store); enable(store); notify = Notifications()
    first = scheduler.tick(store, now=moment(), notification_runner=notify)
    store.update_task(first["enqueued"][0], status="failed", error={"code": "fixture_failure"})
    for _ in range(2):
        scheduler.tick(store, now=moment(value="22:00:00"), notification_runner=notify)
    assert len(notify.calls) == 1
    assert store.documents("v04_schedule_alert")[0]["in_app_persisted"] is True


def technical_retry(store, parent, *, payload_changes=None, kind=None):
    payload = {**deepcopy(parent["payload"]), "technical_retry_of": parent["id"],
               "root_task_id": parent["payload"].get("root_task_id", parent["id"]), **(payload_changes or {})}
    return store.enqueue(kind or parent["kind"], payload)


def test_successful_retry_updates_schedule_state_without_replacing_history_or_requeue(tmp_path):
    store = Store(tmp_path); setup_account(store); save_input(store); enable(store); notify = Notifications()
    original = store.task(scheduler.tick(store, now=moment(), notification_runner=notify)["enqueued"][0])
    store.update_task(original["id"], status="failed", error={"code":"fixture_failure"})
    scheduler.tick(store, now=moment(value="22:00:00"), notification_runner=notify)
    alerts = store.documents("v04_schedule_alert"); dispatches = store.documents("v04_schedule_dispatch")
    first = technical_retry(store, original)
    store.update_task(first["id"], status="interrupted")
    second = technical_retry(store, first)
    store.update_task(second["id"], status="succeeded")
    # A new Store and simultaneous checks must select the same existing retry.
    def check(_):
        return scheduler.tick(Store(tmp_path), now=moment(value="22:30:00"), notification_runner=notify)
    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(check, range(2)))
    assert all(report["enqueued"] == [] and report["alerts"] == [] for report in reports)
    assert all(report["accounts"][-1]["task_id"] == second["id"] and report["accounts"][-1]["status"] == "succeeded" for report in reports)
    state = scheduler.schedule_state(store)
    assert state["dispatches"][0]["current_task"] == {"id":second["id"], "status":"succeeded", "root_task_id":original["id"],
        "verified_retry_chain":[original["id"],first["id"],second["id"]], "technical_retry_count":2}
    assert len(store.tasks()) == 3 and len(notify.calls) == 1
    assert store.documents("v04_schedule_alert") == alerts and store.documents("v04_schedule_dispatch") == dispatches
    assert store.task(original["id"])["status"] == "failed"


@pytest.mark.parametrize("changed",[
    {"root_task_id":"forged-root"}, {"technical_retry_of":"missing-parent"},
    {"technical_retry_of":{"not":"an identity"}}, {"date":E}, {"dataset_id":"changed-input"},
    {"late_computation_only":True}, {"extra_business_flag":True},
])
def test_retry_claim_cannot_change_root_ancestry_or_any_business_input(tmp_path,changed):
    store = Store(tmp_path)
    original = store.enqueue("v04_daily", {"account_id":"account", "dataset_id":"frozen", "date":T,
        "late_computation_only":False}, "fixed-schedule-task-key")
    store.update_task(original["id"], status="failed")
    forged = technical_retry(store,original,payload_changes=changed)
    store.update_task(forged["id"], status="succeeded")
    selected = scheduler._task_for_key(store,"fixed-schedule-task-key")
    assert selected["id"] == original["id"] and selected["status"] == "failed"
    assert selected["verified_retry_chain"] == [original["id"]]


def test_retry_cannot_bridge_unrelated_changed_or_successful_parent(tmp_path):
    store = Store(tmp_path)
    original = store.enqueue("v04_update", {"config_id":"configuration", "date":T,"purpose":"signal"}, "fixed")
    store.update_task(original["id"], status="blocked")
    unrelated = store.enqueue("v04_update",original["payload"])
    store.update_task(unrelated["id"],status="failed")
    forged = technical_retry(store,unrelated,payload_changes={"root_task_id":original["id"]})
    store.update_task(forged["id"],status="failed")
    wrong_kind = technical_retry(store,original,kind="v04_execute")
    store.update_task(wrong_kind["id"],status="succeeded")
    changed = technical_retry(store,original,payload_changes={"purpose":"opening"})
    store.update_task(changed["id"],status="failed")
    restored_payload = technical_retry(store,changed,payload_changes={"purpose":"signal"})
    store.update_task(restored_payload["id"],status="succeeded")
    assert scheduler._task_for_key(store,"fixed")["id"] == original["id"]
    accepted = technical_retry(store,original)
    store.update_task(accepted["id"],status="succeeded")
    impossible = technical_retry(store,accepted)
    store.update_task(impossible["id"],status="failed")
    assert scheduler._task_for_key(store,"fixed")["id"] == accepted["id"]


def test_retry_lookup_uses_full_ledger_and_dispatch_still_checks_original_request(tmp_path):
    store = Store(tmp_path)
    config = {"id":"schedule", "account_id":"account"}
    original,created = scheduler._dispatch(store,config,T,"v04_execute",{"account_id":"account","dataset_id":"one","date":E},
        moment(),identity_key="fixed")
    assert created
    store.update_task(original["id"],status="interrupted")
    accepted = technical_retry(store,original)
    store.update_task(accepted["id"],status="succeeded")
    # Store.tasks() returns only 500 recent tasks, which is not a retry proof.
    with store.connect() as db:
        db.executemany("INSERT INTO tasks(id,kind,payload,idempotency_key,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            [(f"unrelated-{i}","v04_execute","{}",f"unrelated-key-{i}","succeeded",moment(value="23:00:00").isoformat(),moment(value="23:00:00").isoformat()) for i in range(501)])
    returned,created = scheduler._dispatch(store,config,T,"v04_execute",{"account_id":"ignored-new-request","date":N},
        moment(value="22:00:00"),identity_key="fixed")
    assert not created and returned["id"] == accepted["id"]
    assert returned["payload"]["account_id"] == "account" and returned["payload"]["dataset_id"] == "one"
    assert len(store.documents("v04_schedule_dispatch")) == 1


def test_launchd_template_is_inert_and_install_remove_are_explicit(tmp_path):
    store = Store(tmp_path / "workspace"); setup_account(store); save_input(store)
    template = scheduler.launchd_template(store)
    config = plistlib.loads(__import__("pathlib").Path(template["path"]).read_bytes())
    assert template["installed"] is False and config["StartInterval"] == 30 and "--v04-tick" in config["ProgramArguments"]
    assert scheduler.schedule_state(store)["schedules"] == []
    runner = Launchctl(); directory = tmp_path / "fake-LaunchAgents"
    assert scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner)["status"] == "blocked"
    assert runner.calls == []
    enable(store)
    result = scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner)
    assert result["installed"] is True and result["label"].startswith("local.quant.workbench.v04.")
    assert scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner)["already_installed"] is True
    result = scheduler.deactivate_schedule(store, launch_agents_dir=directory, runner=runner)
    assert result["removal_confirmed"] is True and list(directory.iterdir()) == []
    assert scheduler.schedule_state(store)["schedules"][0]["enabled"] is False


def test_launchd_failed_install_and_external_conflict_are_not_reported_installed(tmp_path):
    from pathlib import Path
    store = Store(tmp_path / "workspace"); setup_account(store); save_input(store); enable(store)
    directory = tmp_path / "fake-LaunchAgents"
    result = scheduler.activate_schedule(store, launch_agents_dir=directory, runner=Launchctl(bootstrap_fails=True))
    assert result["installed"] is False and list(directory.iterdir()) == []
    config = scheduler._launchd_config(store); path = directory / (config["Label"] + ".plist"); path.write_text("unrelated-existing-file")
    runner = Launchctl()
    result = scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner)
    assert result["installed"] is False and path.read_text() == "unrelated-existing-file" and runner.calls == []


def test_existing_frozen_opening_is_queued_before_late_new_signal_computation(tmp_path):
    from lqw.v04_inputs import input_manifest
    store = Store(tmp_path); strategy = setup_account(store); record = save_input(store); enable(store)
    data = service.load_dataset(store, record["id"]); state = execution.get_account(store, "account")
    context = data.context(T, formal=True, account=state)
    prepared = execution.freeze_plan(state, signal_date=T, execute_date=E,
        buys=[{"security_id": "DEMO_01", "target_weight": "0.2", "reason": "explicit-fixture", "anchors": {}}], sells=[],
        market_by_sid=service.signal_market(data, context, strategy["definition"], E),
        strategy_version=strategy["version"], exit_version=strategy["version"], input_manifest=input_manifest(context), mode="live")
    class Clock(execution._Runtime):
        def now(self):
            return moment(value="22:00:00")
    plan = execution.publish_plan(store, prepared, business_event_id="valid-plan", _runtime=Clock())
    result = scheduler.tick(store, now=moment(E, "23:30:00"), notification_runner=Notifications())
    tasks = [store.task(identity) for identity in result["enqueued"]]
    assert tasks[0]["kind"] == "v04_execute" and tasks[0]["payload"]["date"] == E
    assert all(task["payload"]["late_computation_only"] for task in tasks if task["kind"] == "v04_daily")
    assert execution.get_account(store, "account")["active_plans"][plan["plan_id"]]["orders"][0]["quantity"] == plan["orders"][0]["quantity"]


def test_restart_cannot_resurrect_unproved_plan_after_deadline(tmp_path):
    from lqw.v04_inputs import input_manifest
    store = Store(tmp_path); strategy = setup_account(store); record = save_input(store); enable(store)
    data = service.load_dataset(store, record["id"]); state = execution.get_account(store, "account"); context = data.context(T, formal=True, account=state)
    prepared = execution.freeze_plan(state, signal_date=T, execute_date=E, buys=[], sells=[], market_by_sid={},
        strategy_version=strategy["version"], exit_version=strategy["version"], input_manifest=input_manifest(context), mode="live")
    class Clock(execution._Runtime):
        def now(self):
            return moment(value="22:00:00")
        def fault(self, phase):
            if phase == "after_plan_commit":
                raise RuntimeError("crash after commit before proof")
    with pytest.raises(RuntimeError):
        execution.publish_plan(store, prepared, business_event_id="unproved", _runtime=Clock())
    scheduler.tick(store, now=moment(E, "10:00:00"), notification_runner=Notifications())
    assert execution.get_account(store, "account")["active_plans"] == {}
    assert any(row["code"] == "commit_proof_unavailable" for row in store.documents("v04_schedule_alert"))


def test_actual_server_clock_saves_late_computation_without_publishing(tmp_path):
    from lqw.v04_inputs import ZONE
    assert datetime.now(ZONE) > moment(T, "23:00:00")
    store = Store(tmp_path); setup_account(store); record = save_input(store)
    before = execution.get_account(store, "account")
    # Explicit false is not authority to bypass the real server deadline.
    result = service.daily(store, {"account_id": "account", "dataset_id": record["id"], "date": T, "late_computation_only": False})
    assert result["status"] == "late_computed_not_published" and result["publication"] is None
    assert execution.get_account(store, "account") == before
    assert store.documents("v04_plan") == []


def test_schedule_monitor_uses_independent_thread_and_records_status(tmp_path, monkeypatch):
    import threading
    store = Store(tmp_path); stopped = threading.Event(); entered = threading.Event()
    def check(_):
        entered.set()
        return {"checked_at": moment().isoformat(), "status": "disabled"}
    monkeypatch.setattr(scheduler, "tick", check)
    thread = scheduler.start_monitor(store, stopped, interval_seconds=0.02)
    assert entered.wait(1)
    stopped.set(); thread.join(timeout=1)
    assert not thread.is_alive()
    assert store.meta("v04_scheduler_monitor_status")["last_result"] == "disabled"


def test_v04_tick_cli_invokes_scheduler_and_drains_worker_without_ui(tmp_path, monkeypatch):
    from lqw import launcher, worker
    calls = []
    monkeypatch.setattr("sys.argv", ["lqw", "--workspace", str(tmp_path), "--v04-tick"])
    monkeypatch.setattr(scheduler, "tick", lambda store: calls.append(("tick", store.root)) or {"status": "disabled"})
    monkeypatch.setattr(worker, "run_worker", lambda store, **kwargs: calls.append(("worker", kwargs)) or 0)
    with pytest.raises(SystemExit) as exited:
        launcher.main()
    assert exited.value.code == 0
    assert calls == [("tick", tmp_path.resolve()), ("worker", {"drain": True, "scheduled": False})]


def test_schedule_api_rejects_forged_time_and_has_no_implicit_install(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from lqw.app import create_app
    from lqw.security import SessionGuard, Keychain
    store = Store(tmp_path); setup_account(store); save_input(store)
    guard = SessionGuard("127.0.0.1:8765"); installs = []
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "mock"})
    monkeypatch.setattr(scheduler, "activate_schedule", lambda *args, **kwargs: installs.append(True) or {"status": "installed", "installed": True})
    with TestClient(create_app(store, guard), base_url=guard.origin) as api:
        response = api.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
        api.headers.update({"Origin": guard.origin, "X-CSRF-Token": response.json()["csrf"]})
        assert api.get("/api/v1/v04/schedule").json()["schedules"] == [] and installs == []
        assert api.post("/api/v1/v04/schedule/tick", json={"now": "2000-01-01T22:00:00+08:00"}).status_code == 400
        assert api.post("/api/v1/v04/accounts/account/schedule", json={"enabled": True, "source_family": "declared-local-source", "reason": "explicit-test"}).status_code == 200
        assert installs == []
        assert api.post("/api/v1/v04/schedule/template", json={}).json()["installed"] is False
        assert installs == []
        assert api.post("/api/v1/v04/schedule/activate", json={}).json()["installed"] is True
        assert installs == [True]


def test_csv_export_keeps_row_identity_and_adds_context_and_chart_version(tmp_path, monkeypatch):
    import csv, io
    from fastapi.testclient import TestClient
    from lqw.app import create_app
    from lqw.security import SessionGuard, Keychain
    store = Store(tmp_path); guard = SessionGuard("127.0.0.1:8765")
    store.add_document("v04_run", {"dataset_id": "registered-dataset", "request": {"study": {"scope": "declared_subset"}},
        "result": {"strategy_version": "run-version", "evidence_kind": "synthetic", "account": {"mode": "historical_replay"},
        "rows": [{"security_id": "A", "strategy_version": "row-version", "dataset_id": "row-dataset", "value": "1"}]}}, "fixture-run")
    seen = []
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "mock"})
    monkeypatch.setattr(service, "chart_data", lambda store, identity, sid, basis, **kwargs: seen.append((identity, sid, basis, kwargs)) or {"status": "fixture"}, raising=False)
    with TestClient(create_app(store, guard), base_url=guard.origin) as api:
        response = api.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
        api.headers.update({"Origin": guard.origin, "X-CSRF-Token": response.json()["csrf"]})
        response = api.get("/api/v1/v04/runs/fixture-run/export?table=rows")
        row = next(csv.DictReader(io.StringIO(response.text.lstrip("\ufeff"))))
        assert row["run_id"] == "fixture-run" and row["strategy_version"] == "row-version" and row["dataset_id"] == "row-dataset"
        assert row["evidence_kind"] == "synthetic" and row["mode"] == "historical_replay" and row["scope"] == "declared_subset"
        assert api.get("/api/v1/v04/runs/fixture-run/chart?security_id=A&basis=forward&strategy_version=chosen-version").status_code == 200
    assert seen == [("fixture-run", "A", "forward", {"strategy_version": "chosen-version"})]


def test_real_archive_preserves_schedule_history_but_disables_restored_automation(tmp_path):
    import hashlib, json
    from lqw import __version__
    from lqw.migration import export_workspace, import_workspace
    store = Store(tmp_path / "source"); setup_account(store); save_input(store); enable(store)
    scheduled = scheduler.tick(store, now=moment(), notification_runner=Notifications())
    store.set_meta("v04_launchd_registration", {"installed": True, "label": "source-only-fixture"})
    files = {"lqw/test_fixture.py": hashlib.sha256(b"same-build").hexdigest()}
    build = {"app_version": __version__, "files": files,
        "source_sha256": hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "python": "3.14.8", "sqlite": "3.53.4", "architecture": "arm64", "packaged": False}
    with patch("lqw.migration.build_identity", return_value=build):
        archive = export_workspace(store)
        imported = import_workspace(archive["path"], tmp_path / "destinations")
    restored = Store(imported["path"]); state = scheduler.schedule_state(restored)
    assert state["schedules"][0]["requires_reconfirmation"] is True and state["schedules"][0]["enabled"] is False
    assert state["launchd"]["installed"] is False
    assert restored.task(scheduled["enqueued"][0])["status"] == "interrupted"
    assert scheduler.tick(restored, now=moment(), notification_runner=Notifications())["status"] == "disabled"


def test_explicit_refresh_binding_dispatches_only_inside_window_and_does_not_inherit(tmp_path):
    from lqw.v04_ingestion import save_update_config
    store = Store(tmp_path); setup_account(store); seed = save_input(store)
    config = save_update_config(store, {"name":"更新测试", "source_family":"declared-local-source", "seed_dataset_id":seed["id"],
        "security_map":{"DEMO_01":"600001.SH"},"history_sessions":3,"max_requests":20,"refresh_time":"20:00"})
    enabled = enable(store, update_config_id=config["id"])
    assert enabled["automatic_download"] is True
    notify = Notifications()
    assert scheduler.tick(store,now=moment(value="19:59:59"),notification_runner=notify)["enqueued"] == []
    first = scheduler.tick(store,now=moment(value="20:00:00"),notification_runner=notify)
    assert len(first["enqueued"]) == 1
    task = store.task(first["enqueued"][0])
    assert task["kind"] == "v04_update" and task["payload"] == {"config_id":config["id"],"date":T,"purpose":"signal"}
    assert scheduler.tick(store,now=moment(value="20:01:00"),notification_runner=notify)["enqueued"] == []
    disabled = scheduler.configure_schedule(store,"account",{"enabled":False,"source_family":"declared-local-source","reason":"关闭","update_config_id":config["id"]},now=moment())
    assert scheduler.tick(store,now=moment(),notification_runner=notify)["status"] == "disabled"
    rebound = enable(store)
    assert rebound["update_config_id"] is None and rebound["automatic_download"] is False


def test_refresh_binding_rejects_other_source_and_cutoff_never_queues_refresh(tmp_path):
    from lqw.v04_ingestion import save_update_config
    store = Store(tmp_path); setup_account(store); seed = save_input(store)
    config = save_update_config(store, {"name":"更新测试", "source_family":"other", "seed_dataset_id":seed["id"],
        "security_map":{"DEMO_01":"600001.SH"},"history_sessions":3,"max_requests":20,"refresh_time":"20:00"})
    with pytest.raises(ResearchBlocked,match="资料来源"):
        enable(store,update_config_id=config["id"])
    config = save_update_config(store,{**config["definition"],"source_family":"declared-local-source"})
    enable(store,update_config_id=config["id"])
    result=scheduler.tick(store,now=moment(),notification_runner=Notifications())
    assert all(store.task(identity)["kind"] != "v04_update" for identity in result["enqueued"])


def test_legacy_calendar_loading_releases_actual_workspace_lock(tmp_path):
    import hashlib
    import threading
    from lqw.store import canonical
    store=Store(tmp_path); setup_account(store); dataset=save_input(store); enable(store)
    # Reproduce a pre-calendar-metadata document without altering data bytes.
    with store.connect() as db:
        payload=store.get_document(dataset["id"])
        for key in ("id","kind","created_at","trading_calendar"): payload.pop(key,None)
        raw=canonical(payload)
        db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?",(raw,hashlib.sha256(raw.encode()).hexdigest(),dataset["id"]))
    entered=threading.Event(); release=threading.Event(); original=service.load_dataset
    def slow(*args,**kwargs):
        entered.set(); assert release.wait(5); return original(*args,**kwargs)
    with patch("lqw.v04_service.load_dataset",side_effect=slow):
        with ThreadPoolExecutor(max_workers=2) as pool:
            future=pool.submit(scheduler.tick,store,now=moment(),notification_runner=Notifications())
            assert entered.wait(2)
            try:
                writer=pool.submit(Store(tmp_path).set_meta,"independent-lock-probe",True)
                writer.result(timeout=1)
            finally:
                release.set()
            assert future.result(timeout=5)["enqueued"]
    assert store.meta("independent-lock-probe") is True


def test_new_dataset_between_calendar_selection_and_lock_defers_stale_choice(tmp_path):
    store=Store(tmp_path); setup_account(store); save_input(store); enable(store)
    original=scheduler._datasets; saved=[]
    def concurrent_registration(*args,**kwargs):
        result=original(*args,**kwargs)
        value=input_data(); value["name"]="newer-observation"
        saved.append(save_input(store,value,at="20:01:00"))
        return result
    with patch("lqw.v04_scheduler._datasets",side_effect=concurrent_registration):
        result=scheduler.tick(store,now=moment(),notification_runner=Notifications())
    assert result["enqueued"]==[] and result["accounts"][0]["status"]=="new_input_registered_retry_next_pass"
    next_run=scheduler.tick(store,now=moment(),notification_runner=Notifications())
    assert store.task(next_run["enqueued"][0])["payload"]["dataset_id"]==saved[0]["id"]
