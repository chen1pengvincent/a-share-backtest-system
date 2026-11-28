"""Independent bounded-schedule checks; isolated stores and no OS/network calls."""
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from lqw import v04_scheduler as scheduler, v04_execution as execution, v04_service as service
from lqw.app import create_app
from lqw.contracts import ResearchBlocked
from lqw.migration import export_workspace, import_workspace
from lqw.security import Keychain, SessionGuard
from lqw.store import Store, digest
from lqw.v04_inputs import input_manifest
from lqw.v04_strategy import execution_configuration
from test_v04_execution import lot, Clock, opening
from test_v04_scheduler import setup_account, save_input, moment, T, E, N
from test_v04_migration import fake_build


@pytest.fixture(autouse=True)
def no_os_notification(monkeypatch):
    monkeypatch.setattr(scheduler, "_notify", lambda *args, **kwargs: None)


def bounded(store, **changes):
    return scheduler.configure_schedule(store, "account", {"enabled": True,
        "source_family": "declared-local-source", "reason": "independent finite authorization",
        "start_date": T, "signal_end_date": T, "end_date": E, **changes}, now=moment(value="20:00:00"))


def documents_snapshot(store):
    with store.connect() as db:
        return [tuple(row) for row in db.execute("SELECT * FROM documents ORDER BY id")]


@pytest.mark.parametrize("day", ["2026-10-21", N])
def test_entire_automatic_account_stops_outside_window_before_inputs_or_recovery(tmp_path, monkeypatch, day):
    store = Store(tmp_path); setup_account(store); save_input(store); bounded(store)
    before = execution.get_account(store, "account")
    documents = documents_snapshot(store)
    def forbidden(*args, **kwargs):
        raise AssertionError("outside authorization must not inspect inputs or mutate old obligations")
    monkeypatch.setattr(scheduler, "get_account", forbidden)
    monkeypatch.setattr(scheduler, "_datasets", forbidden)
    monkeypatch.setattr(scheduler, "recover_publications", forbidden)
    result = scheduler.tick(store, now=moment(day, "22:00:00"))
    assert result["enqueued"] == [] and store.tasks() == []
    assert documents_snapshot(store) == documents
    assert execution.get_account(store, "account") == before


@pytest.mark.parametrize("kind,purpose", [("v04_daily", None), ("v04_execute", None),
    ("v04_update", "signal"), ("v04_update", "opening")])
@pytest.mark.parametrize("day", ["2026-10-21", N])
def test_dispatch_date_guard_covers_every_automatic_task_before_any_write(tmp_path, kind, purpose, day):
    store = Store(tmp_path); setup_account(store); config = bounded(store)
    payload = {"account_id": "account", "date": day, "dataset_id": "test-data"}
    if purpose: payload = {"config_id": "test-update", "date": day, "purpose": purpose}
    with pytest.raises(ResearchBlocked):
        scheduler._dispatch(store, config, day, kind, payload, moment(E), identity_key="boundary")
    assert store.tasks() == [] and store.documents("v04_schedule_dispatch") == []


@pytest.mark.parametrize("kind,purpose", [("v04_daily", None), ("v04_update", "signal")])
def test_signal_end_stops_new_signals_but_execution_end_still_allows_opening(tmp_path, kind, purpose):
    store = Store(tmp_path); setup_account(store); config = bounded(store)
    payload = {"account_id": "account", "date": E, "dataset_id": "test-data"}
    if purpose: payload = {"config_id": "test-update", "date": E, "purpose": purpose}
    with pytest.raises(ResearchBlocked):
        scheduler._dispatch(store, config, E, kind, payload, moment(E), identity_key="after-last-signal")
    allowed, created = scheduler._dispatch(store, config, E, "v04_execute",
        {"account_id": "account", "dataset_id": "test-data", "date": E}, moment(E), identity_key="last-opening")
    assert created and allowed["payload"]["date"] == E


def test_bounded_dispatch_cannot_hide_out_of_range_payload_date_behind_in_range_day(tmp_path):
    store = Store(tmp_path); setup_account(store); config = bounded(store)
    with pytest.raises(ResearchBlocked):
        scheduler._dispatch(store, config, E, "v04_execute", {"account_id": "account", "dataset_id": "data", "date": N},
            moment(E), identity_key="mismatched-business-date")
    assert store.tasks() == [] and store.documents("v04_schedule_dispatch") == []


def test_signal_end_inclusive_and_later_day_does_not_create_signal_dispatch(tmp_path):
    store = Store(tmp_path); setup_account(store); save_input(store); bounded(store)
    first = scheduler.tick(store, now=moment(T, "21:30:00"))
    assert len(first["enqueued"]) == 1 and store.task(first["enqueued"][0])["kind"] == "v04_daily"
    scheduler.tick(store, now=moment(E, "21:30:00"))
    assert all(d["date"] <= T for d in store.documents("v04_schedule_dispatch") if d["task_kind"] == "v04_daily")


def test_signal_download_dispatch_stops_after_signal_end_while_window_stays_open(tmp_path):
    from lqw.v04_ingestion import save_update_config
    store = Store(tmp_path); setup_account(store); seed = save_input(store)
    update = save_update_config(store, {"name": "bounded update", "source_family": "declared-local-source",
        "seed_dataset_id": seed["id"], "security_map": {"DEMO_01": "600001.SH"},
        "history_sessions": 3, "max_requests": 20, "refresh_time": "20:00"})
    bounded(store, update_config_id=update["id"])
    last_signal = scheduler.tick(store, now=moment(T, "20:00:00"))
    assert len(last_signal["enqueued"]) == 1
    task = store.task(last_signal["enqueued"][0])
    assert task["kind"] == "v04_update" and task["payload"] == {"config_id": update["id"], "date": T, "purpose": "signal"}
    after_signal = scheduler.tick(store, now=moment(E, "20:00:00"))
    assert all(store.task(identity)["kind"] != "v04_update" for identity in after_signal["enqueued"])
    assert all(row["date"] <= T for row in store.documents("v04_schedule_dispatch")
        if row["task_kind"] == "v04_update" and row["payload"]["purpose"] == "signal")


def test_last_opening_dispatches_frozen_plan_then_expiry_preserves_pending_sell(tmp_path):
    store = Store(tmp_path)
    strategy = service.save_strategy(store, service.templates()["momentum"])
    execution.create_account(store, account_id="account", initial_cash="10000",
        execution_config=execution_configuration(strategy["definition"]),
        strategy_family_id=strategy["definition"]["family_id"], mode="live", evidence="recorded",
        initial_lots=[lot(sid="DEMO_01", version=strategy["version"])])
    store.add_document("v04_account_binding", {"account_id": "account", "strategy_id": strategy["id"],
        "mode": "live", "initial_cash": "10000.00"}, "v04-binding-" + digest("account"))
    record = save_input(store); bounded(store)
    data = service.load_dataset(store, record["id"])
    state = execution.get_account(store, "account")
    context = data.context(T, formal=True, account=state)
    prepared = execution.freeze_plan(state, signal_date=T, execute_date=E, buys=[],
        sells=[{"lot_id": "A-v1", "quantity": 100, "reason": "frozen-exit"}],
        market_by_sid=service.signal_market(data, context, strategy["definition"], E),
        strategy_version=strategy["version"], exit_version=strategy["version"],
        input_manifest=input_manifest(context), mode="live")
    plan = execution.publish_plan(store, prepared, business_event_id="last-valid-plan", _runtime=Clock())
    final_day = scheduler.tick(store, now=moment(E, "21:30:00"))
    assert any(store.task(identity)["kind"] == "v04_execute" and store.task(identity)["payload"]["date"] == E
        for identity in final_day["enqueued"])
    assert all(row["date"] <= T for row in store.documents("v04_schedule_dispatch") if row["task_kind"] == "v04_daily")
    rejected = execution.execute_open(store, "account", E, opening("DEMO_01", suspended=True),
        business_event_id="final-opening-halted", _runtime=Clock(E + "T21:31:00+08:00"))
    before = rejected["account"]
    assert before["pending_sells"] and before["lots"][0]["quantity"] == 100
    assert plan["orders"][0]["order_id"] in before["pending_sells"]
    documents = documents_snapshot(store); tasks = store.tasks()
    expired = scheduler.tick(store, now=moment(N, "21:30:00"))
    assert expired["enqueued"] == [] and store.tasks() == tasks
    assert documents_snapshot(store) == documents
    assert execution.get_account(store, "account") == before


def test_legacy_schedule_without_bound_retains_existing_behavior(tmp_path):
    store = Store(tmp_path); setup_account(store); save_input(store)
    config = scheduler.configure_schedule(store, "account", {"enabled": True, "source_family": "declared-local-source", "reason": "old unbounded"}, now=moment())
    assert config.get("end_date") is None and config.get("signal_end_date") is None
    assert scheduler.tick(store, now=moment())["enqueued"]


def test_omitted_bounds_do_not_silently_extend_existing_authorization(tmp_path):
    store = Store(tmp_path); setup_account(store); old = bounded(store)
    updated = scheduler.configure_schedule(store, "account", {"enabled": False,
        "source_family": "declared-local-source", "reason": "close after expiry"}, now=moment(N))
    assert updated["start_date"] == old["start_date"]
    assert updated["signal_end_date"] == T and updated["end_date"] == E
    assert updated["previous_event_id"] == old["id"]


@pytest.mark.parametrize("changes", [{"end_date": "2026-10-21"}, {"signal_end_date": N},
    {"signal_end_date": "2026-10-21"}, {"end_date": True}, {"signal_end_date": False}])
def test_reversed_or_type_confused_bounds_never_save(tmp_path, changes):
    store = Store(tmp_path); setup_account(store)
    with pytest.raises((ResearchBlocked, ValueError)):
        bounded(store, **changes)
    assert store.documents("v04_schedule") == []


def test_real_http_save_and_read_preserve_both_bounds(tmp_path, monkeypatch):
    store = Store(tmp_path); setup_account(store)
    guard = SessionGuard("127.0.0.1:8765")
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "mock"})
    with TestClient(create_app(store, guard), base_url=guard.origin) as api:
        response = api.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
        api.headers.update({"Origin": guard.origin, "X-CSRF-Token": response.json()["csrf"]})
        result = api.post("/api/v1/v04/accounts/account/schedule", json={"enabled": True,
            "source_family": "declared-local-source", "reason": "explicit API window",
            "start_date": T, "signal_end_date": T, "end_date": E})
        assert result.status_code == 200, result.text
        state = api.get("/api/v1/v04/schedule").json()["schedules"][0]
        assert state["signal_end_date"] == T and state["end_date"] == E


def test_full_export_restore_keeps_bounds_but_does_not_enable_new_machine(tmp_path):
    store = Store(tmp_path/"source"); setup_account(store); bounded(store)
    with patch("lqw.migration.build_identity", return_value=fake_build()):
        archive = export_workspace(store)
        moved = import_workspace(archive["path"], tmp_path/"restored")
    restored = Store(moved["path"])
    state = scheduler.schedule_state(restored)["schedules"][0]
    assert state["signal_end_date"] == T and state["end_date"] == E
    assert state["requires_reconfirmation"] is True and state["enabled"] is False
    assert scheduler.tick(restored, now=moment())["enqueued"] == []


class BusinessHandlerReached(Exception):
    pass


def forbid_business_handler(monkeypatch, kind):
    def reached(*args, **kwargs):
        raise BusinessHandlerReached("business handler reached before expired schedule was blocked")
    if kind == "v04_update":
        from lqw import v04_ingestion
        monkeypatch.setattr(v04_ingestion, "run_update", reached)
    elif kind == "v04_daily":
        monkeypatch.setattr(service, "daily", reached)
    else:
        monkeypatch.setattr(service, "load_dataset", reached)


def queued_case(store, purpose):
    setup_account(store); seed = save_input(store)
    if purpose:
        from lqw.v04_ingestion import save_update_config
        update = save_update_config(store, {"name": "queued bounded update", "source_family": "declared-local-source",
            "seed_dataset_id": seed["id"], "security_map": {"DEMO_01": "600001.SH"},
            "history_sessions": 3, "max_requests": 20, "refresh_time": "20:00"})
        return bounded(store, update_config_id=update["id"]), {"config_id": update["id"], "date": T, "purpose": purpose}
    return bounded(store), {"account_id": "account", "date": T, "dataset_id": seed["id"]}


@pytest.mark.parametrize("kind,purpose", [("v04_daily", None), ("v04_execute", None),
    ("v04_update", "signal"), ("v04_update", "opening")])
@pytest.mark.parametrize("technical_retry", [False, True])
def test_expired_automatic_queue_and_retry_stop_before_business_handler(tmp_path, monkeypatch, kind, purpose, technical_retry):
    from lqw import worker
    # These dates are already in the past at the real worker entry point; only
    # the earlier dispatch uses a deterministic simulated server clock.
    assert scheduler._now().date().isoformat() > E
    store = Store(tmp_path); config, payload = queued_case(store, purpose)
    task, created = scheduler._dispatch(store, config, T, kind, payload, moment(T), identity_key="pre-expiry-queued")
    assert created
    if technical_retry:
        original_id = task["id"]
        store.update_task(original_id, status="interrupted")
        parent = store.enqueue(kind, {**payload, "technical_retry_of": original_id, "root_task_id": original_id})
        store.update_task(parent["id"], status="interrupted")
        task = store.enqueue(kind, {**payload, "technical_retry_of": parent["id"], "root_task_id": original_id})
    claimed = store.claim("independent-after-expiry")
    assert claimed["id"] == task["id"]
    documents = documents_snapshot(store); account = execution.get_account(store, "account")
    forbid_business_handler(monkeypatch, kind)
    with pytest.raises(ResearchBlocked) as error:
        worker._dispatch(store, claimed)
    assert error.value.code == "v04_schedule_expired"
    assert documents_snapshot(store) == documents
    assert execution.get_account(store, "account") == account


@pytest.mark.parametrize("kind,purpose", [("v04_daily", None), ("v04_execute", None),
    ("v04_update", "signal"), ("v04_update", "opening")])
def test_manual_tasks_are_not_assigned_expired_automatic_schedule(tmp_path, monkeypatch, kind, purpose):
    from lqw import worker
    store = Store(tmp_path); _, payload = queued_case(store, purpose)
    task = store.enqueue(kind, payload)
    claimed = store.claim("independent-manual-entry")
    assert claimed["id"] == task["id"]
    forbid_business_handler(monkeypatch, kind)
    with pytest.raises(BusinessHandlerReached):
        worker._dispatch(store, claimed)
