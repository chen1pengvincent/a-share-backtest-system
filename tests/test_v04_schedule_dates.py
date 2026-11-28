"""Bounded automatic dates preserve the separately authorized final opening day."""
from copy import deepcopy
import hashlib
import json
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from lqw import migration, v04_execution as execution, v04_scheduler as scheduler, v04_service as service
from lqw import v04_ingestion, worker
from lqw.app import create_app
from lqw.contracts import ResearchBlocked
from lqw.security import Keychain, SessionGuard
from lqw.store import Store, canonical
from lqw.v04_ingestion import save_update_config
from lqw.v04_inputs import input_manifest
from test_v04_scheduler import setup_account, input_data, save_input, moment, T, E, N
from test_v04_migration import fake_build

START, SIGNAL_END, END = "2026-10-26", "2026-10-29", "2026-10-30"


@pytest.fixture(autouse=True)
def no_desktop_notifications(monkeypatch):
    monkeypatch.setattr(scheduler, "_notify", lambda *args, **kwargs: None)


def configure(store, **changes):
    return scheduler.configure_schedule(store, "account", {
        "enabled": True, "source_family": "declared-local-source", "reason": "Bounded test authorization",
        "start_date": START, "signal_end_date": SIGNAL_END, "end_date": END, **changes}, now=moment())


def final_input(store):
    raw = json.dumps(input_data())
    for old, new in ((T, SIGNAL_END), (E, END), (N, "2026-11-02")):
        raw = raw.replace(old, new)
    return save_input(store, json.loads(raw))


def document_snapshot(store):
    with store.connect() as db:
        return [tuple(row) for row in db.execute("SELECT id,payload_sha256 FROM documents ORDER BY id")]


def pending_plan(store, strategy, record):
    data = service.load_dataset(store, record["id"])
    account = execution.get_account(store, "account")
    context = data.context(SIGNAL_END, formal=True, account=account)
    prepared = execution.freeze_plan(account, signal_date=SIGNAL_END, execute_date=END,
        buys=[{"security_id": "DEMO_01", "target_weight": "0.2", "reason": "Authorized final opening", "anchors": {}}], sells=[],
        market_by_sid=service.signal_market(data, context, strategy["definition"], END),
        strategy_version=strategy["version"], exit_version=strategy["version"], input_manifest=input_manifest(context), mode="live")
    class Clock(execution._Runtime):
        def now(self):
            return moment(SIGNAL_END, "22:00:00")
    return execution.publish_plan(store, prepared, business_event_id="final-opening-plan", _runtime=Clock())


def test_config_dates_are_immutable_preserved_on_omission_and_explicitly_clearable(tmp_path):
    store = Store(tmp_path); setup_account(store)
    original = configure(store)
    disabled = scheduler.configure_schedule(store, "account", {
        "enabled": False, "source_family": "declared-local-source", "reason": "Close after expiry"}, now=moment("2026-11-02"))
    assert [disabled[k] for k in ("start_date", "signal_end_date", "end_date")] == [START, SIGNAL_END, END]
    assert disabled["previous_event_id"] == original["id"]
    assert store.get_document(original["id"]) == original
    cleared = scheduler.configure_schedule(store, "account", {
        "enabled": False, "source_family": "declared-local-source", "reason": "Explicitly clear both dates",
        "signal_end_date": None, "end_date": None}, now=moment("2026-11-02"))
    assert "end_date" not in cleared and "signal_end_date" not in cleared


@pytest.mark.parametrize("changes", [
    {"end_date": "2026-10-25"}, {"signal_end_date": "2026-10-25"},
    {"signal_end_date": "2026-10-31"}, {"end_date": None},
    {"end_date": "2026-02-30"}, {"signal_end_date": "not-a-date"},
])
def test_invalid_date_contract_creates_no_schedule(tmp_path, changes):
    store = Store(tmp_path); setup_account(store)
    with pytest.raises(ResearchBlocked):
        configure(store, **changes)
    assert store.documents("v04_schedule") == []


def test_last_new_signal_day_dispatches_and_final_day_only_handles_old_plan(tmp_path):
    store = Store(tmp_path); strategy = setup_account(store); record = final_input(store)
    update = save_update_config(store, {"name": "Bounded update", "source_family": "declared-local-source",
        "seed_dataset_id": record["id"], "security_map": {"DEMO_01": "600001.SH"},
        "history_sessions": 3, "max_requests": 20, "refresh_time": "20:00"})
    configure(store, start_date=SIGNAL_END, update_config_id=update["id"])
    signal_refresh = scheduler.tick(store, now=moment(SIGNAL_END, "20:00:00"))
    assert any(store.task(t)["payload"].get("purpose") == "signal" for t in signal_refresh["enqueued"])
    last_signal = scheduler.tick(store, now=moment(SIGNAL_END))
    assert any(store.task(t)["kind"] == "v04_daily" and store.task(t)["payload"]["date"] == SIGNAL_END for t in last_signal["enqueued"])
    plan = pending_plan(store, strategy, record)
    before = deepcopy(execution.get_account(store, "account"))
    opening_refresh = scheduler.tick(store, now=moment(END, "20:00:00"))
    opening_task, = [store.task(t) for t in opening_refresh["enqueued"] if store.task(t)["kind"] == "v04_update"]
    assert opening_task["payload"] == {"config_id": update["id"], "date": END, "purpose": "opening"}
    store.update_task(opening_task["id"], status="succeeded")
    final_day = scheduler.tick(store, now=moment(END))
    assert any(store.task(t)["kind"] == "v04_execute" and store.task(t)["payload"]["date"] == END for t in final_day["enqueued"])
    assert not any(t["payload"].get("date") == END and (t["kind"] == "v04_daily" or t["payload"].get("purpose") == "signal") for t in store.tasks())
    assert execution.get_account(store, "account") == before
    assert before["active_plans"][plan["plan_id"]]["orders"]


@pytest.mark.parametrize("day,status", [("2026-10-25", "schedule_not_started"), ("2026-10-31", "schedule_expired"), ("2026-11-02", "schedule_expired")])
def test_outside_whole_window_stops_before_account_recovery_inputs_or_dispatch(tmp_path, monkeypatch, day, status):
    store = Store(tmp_path); strategy = setup_account(store); record = final_input(store)
    configure(store); pending_plan(store, strategy, record)
    before = deepcopy(execution.get_account(store, "account"))
    documents = document_snapshot(store)
    def forbidden(*args, **kwargs):
        raise AssertionError("An expired or not-yet-started schedule must not enter account processing")
    for name in ("get_account", "_datasets", "recover_publications", "_dispatch"):
        monkeypatch.setattr(scheduler, name, forbidden)
    report = scheduler.tick(store, now=moment(day))
    assert report["enqueued"] == [] and report["alerts"] == []
    assert report["accounts"][0]["status"] == status
    assert store.tasks() == [] and document_snapshot(store) == documents
    assert execution.get_account(store, "account") == before


@pytest.mark.parametrize("kind,purpose,day", [
    ("v04_daily", None, "2026-10-25"), ("v04_execute", None, "2026-11-02"),
    ("v04_update", "opening", "2026-11-02"), ("v04_update", "signal", END), ("v04_daily", None, END),
])
def test_dispatch_rejects_dates_before_writing_any_queue_or_selection(tmp_path, kind, purpose, day):
    store = Store(tmp_path); setup_account(store); config = configure(store)
    payload = {"date": day, **({"purpose": purpose} if purpose else {})}
    with pytest.raises(ResearchBlocked, match="日期"):
        scheduler._dispatch(store, config, day, kind, payload, moment(day), identity_key="outside-authorization")
    assert store.tasks() == [] and store.documents("v04_schedule_dispatch") == []


def test_only_final_date_and_legacy_omission_remain_supported(tmp_path):
    store = Store(tmp_path); setup_account(store); save_input(store)
    bounded = configure(store, start_date=T, signal_end_date=None, end_date=T)
    assert "signal_end_date" not in bounded
    assert scheduler.tick(store, now=moment())["enqueued"]
    legacy = scheduler.configure_schedule(store, "account", {"enabled": True, "source_family": "declared-local-source",
        "reason": "Explicit unbounded legacy choice", "start_date": T, "signal_end_date": None, "end_date": None}, now=moment())
    assert "end_date" not in legacy
    assert scheduler.tick(store, now=moment(E))["accounts"]
    assert all(row["status"] != "schedule_expired" for row in scheduler.tick(store, now=moment(N))["accounts"])


def test_authenticated_api_and_real_archive_preserve_both_dates(tmp_path, monkeypatch):
    store = Store(tmp_path / "source"); setup_account(store)
    guard = SessionGuard("127.0.0.1:8765")
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "mock"})
    with TestClient(create_app(store, guard), base_url=guard.origin) as api:
        session = api.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce})
        api.headers.update({"Origin": guard.origin, "X-CSRF-Token": session.json()["csrf"]})
        response = api.post("/api/v1/v04/accounts/account/schedule", json={"enabled": True,
            "source_family": "declared-local-source", "reason": "Explicit finite API scope",
            "start_date": START, "signal_end_date": SIGNAL_END, "end_date": END})
        assert response.status_code == 200
        original = response.json()
        assert api.get("/api/v1/v04/schedule").json()["schedules"][0]["signal_end_date"] == SIGNAL_END
    with patch("lqw.migration.build_identity", return_value=fake_build()):
        archive = migration.export_workspace(store)
        imported = migration.import_workspace(archive["path"], tmp_path / "restored")
    restored = Store(imported["path"])
    state = scheduler.schedule_state(restored)["schedules"][0]
    assert [state[k] for k in ("start_date", "signal_end_date", "end_date")] == [START, SIGNAL_END, END]
    assert state["requires_reconfirmation"] and not state["enabled"]
    assert restored.get_document(original["id"]) == original


@pytest.mark.parametrize("changes", [{"end_date": "2026-10-25"}, {"signal_end_date": "2026-10-31"}])
def test_rehashed_invalid_schedule_range_is_rejected_by_archive_validation(tmp_path, changes):
    store = Store(tmp_path); setup_account(store); config = configure(store)
    migration._validate_db(store.path.resolve())
    with store.connect() as db:
        original = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (config["id"],)).fetchone()[0])
        raw = canonical({**original, **changes})
        db.execute("UPDATE documents SET payload=?,payload_sha256=? WHERE id=?", (raw, hashlib.sha256(raw.encode()).hexdigest(), config["id"]))
    with pytest.raises(migration.MigrationError):
        migration._validate_db(store.path.resolve())


@pytest.mark.parametrize("kind,purpose", [("v04_daily", None), ("v04_execute", None), ("v04_update", "signal"), ("v04_update", "opening")])
def test_real_worker_records_expired_queued_automatic_task_as_blocked_without_business_effects(tmp_path, monkeypatch, kind, purpose):
    store = Store(tmp_path); setup_account(store); record = save_input(store)
    update = save_update_config(store, {"name": "Existing authorized updater", "source_family": "declared-local-source",
        "seed_dataset_id": record["id"], "security_map": {"DEMO_01": "600001.SH"},
        "history_sessions": 3, "max_requests": 20, "refresh_time": "20:00"})
    config = configure(store, start_date=T, signal_end_date=T, end_date=E, update_config_id=update["id"])
    day = T if kind == "v04_daily" or purpose == "signal" else E
    payload = ({"config_id": update["id"], "purpose": purpose, "date": day} if kind == "v04_update" else
        {"account_id": "account", "dataset_id": record["id"], "date": day})
    queued, _ = scheduler._dispatch(store, config, day, kind, payload, moment(day), identity_key="queued-before-shutdown")
    before = execution.get_account(store, "account"); documents = document_snapshot(store)
    def forbidden(*args, **kwargs):
        raise AssertionError("Expired automatic work reached a business entry point")
    monkeypatch.setattr(v04_ingestion, "run_update", forbidden)
    monkeypatch.setattr(service, "daily", forbidden)
    monkeypatch.setattr(service, "load_dataset", forbidden)
    monkeypatch.setattr(scheduler, "_now", lambda: moment(N))
    claimed = store.claim("restart-after-expiry")
    assert claimed["id"] == queued["id"]
    assert worker.execute_task(store, claimed["id"]) == 0
    result = store.task(claimed["id"])
    assert result["status"] == "blocked" and result["error"]["code"] == "v04_schedule_expired"
    assert execution.get_account(store, "account") == before and document_snapshot(store) == documents


def test_saved_worker_guard_accepts_each_valid_retry_branch_and_rejects_false_root_claim(tmp_path, monkeypatch):
    store = Store(tmp_path); setup_account(store); config = configure(store)
    payload = {"account_id": "account", "dataset_id": "frozen-data", "date": SIGNAL_END}
    original, _ = scheduler._dispatch(store, config, SIGNAL_END, "v04_daily", payload, moment(SIGNAL_END), identity_key="fixed")
    store.update_task(original["id"], status="failed")
    first = store.enqueue("v04_daily", {**payload, "root_task_id": original["id"], "technical_retry_of": original["id"]})
    second = store.enqueue("v04_daily", first["payload"])
    monkeypatch.setattr(scheduler, "_now", lambda: moment(SIGNAL_END))
    assert scheduler.guard_scheduled_task(store, first) is None
    assert scheduler.guard_scheduled_task(store, second) is None
    manual = store.enqueue("v04_daily", payload)
    forged = store.enqueue("v04_daily", {**first["payload"], "root_task_id": manual["id"]})
    with pytest.raises(ResearchBlocked, match="技术重试链"):
        scheduler.guard_scheduled_task(store, forged)
