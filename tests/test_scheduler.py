from datetime import datetime
import plistlib
from types import SimpleNamespace

import pytest

from lqw import scheduler
from lqw.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "workspace")


def plan_fixture(store):
    baseline = store.add_document("strategy", {"spec": {"strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": "1"}}}})
    candidate = store.add_document("strategy", {"spec": {"strategy": {"kind": "moving_average", "lookback": 5, "weights": {"DEMO_SH": "1"}}}})
    return {"baseline_strategy_id": baseline["id"], "candidate_strategy_ids": [candidate["id"]], "parameters": {},
            "family_id": "calendar-test-family", "confirmed": True}


def verified_calendar(store, monkeypatch):
    store.add_document("snapshot", {"evidence": "verified"}, "calendar-fixture")
    value = {"id": "calendar-fixture", "evidence": "verified", "quality": {"complete": True, "validated_contracts": ["calendar"]},
             "calendar": ["2026-09-28", "2026-09-29", "2026-09-30"],
             "calendar_coverage": {"start_date": "2026-09-28", "end_date": "2026-10-04", "verified": True,
                                   "exchanges": ["SSE", "SZSE", "BSE"], "source": "official fixture"}}
    monkeypatch.setattr(scheduler, "open_snapshot", lambda *_: SimpleNamespace(metadata=value, verify=lambda: {"rows": {"bars": 0}}))
    monkeypatch.setattr(scheduler, "system_timezone", lambda: "Asia/Shanghai")
    settings = store.meta("settings")
    settings["schedule_enabled"] = True
    settings["daily_plan"] = plan_fixture(store)
    store.set_meta("settings", settings)
    return value


def test_schedule_default_off_and_no_unattended_calls(store):
    result = scheduler.enqueue_daily(store)
    assert result["status"] == "disabled"
    assert not store.tasks()
    assert store.meta("settings")["ai_enabled"] is False


def test_template_uses_beijing_system_timezone_and_never_installs(store, monkeypatch):
    monkeypatch.setattr(scheduler, "system_timezone", lambda: "America/Los_Angeles")
    assert scheduler.launchd_template(store)["status"] == "blocked"
    monkeypatch.setattr(scheduler, "system_timezone", lambda: "Asia/Shanghai")
    result = scheduler.launchd_template(store, executable="/Applications/Workbench.app/Contents/MacOS/Workbench")
    assert result["status"] == "template_only"
    assert result["installed"] is False
    assert store.meta("settings")["schedule_enabled"] is False
    with open(result["path"], "rb") as stream:
        config = plistlib.load(stream)
    assert config["StartCalendarInterval"] == {"Hour": 21, "Minute": 30}
    assert config["ProgramArguments"][-1] == "--daily"
    assert not config["RunAtLoad"]


def test_no_fake_weekday_calendar(store, monkeypatch):
    settings = store.meta("settings")
    settings["schedule_enabled"] = True
    settings["daily_plan"] = plan_fixture(store)
    store.set_meta("settings", settings)
    monkeypatch.setattr(scheduler, "system_timezone", lambda: "Asia/Shanghai")
    store.add_document("snapshot", {"evidence": "synthetic"}, "synthetic")
    assert scheduler.enqueue_daily(store)["code"] == "VERIFIED_CALENDAR_REQUIRED"
    assert not store.tasks()


def test_catchup_freezes_per_day_and_does_not_replay_interruption(store, monkeypatch):
    value = verified_calendar(store, monkeypatch)
    now = datetime.fromisoformat("2026-10-04T22:00:00+08:00")
    result = scheduler.enqueue_daily(store, now=now, limit=2)
    assert len(result["task_ids"]) == 2
    assert result["remaining_dates"] == 1
    store.claim("worker")
    store.recover()
    value["id"] = "other-updated-source"
    result = scheduler.enqueue_daily(store, now=now)
    assert len(result["task_ids"]) == 1
    assert sorted(task["payload"]["date"] for task in store.tasks()) == ["2026-09-28", "2026-09-29", "2026-09-30"]
    assert scheduler.enqueue_daily(store, now=now)["status"] == "up_to_date"
    assert any(task["status"] == "interrupted" for task in store.tasks())


def test_before_trigger_only_previous_day_is_due(store, monkeypatch):
    verified_calendar(store, monkeypatch)
    result = scheduler.enqueue_daily(store, now=datetime.fromisoformat("2026-09-29T21:29:59+08:00"))
    assert len(result["task_ids"]) == 1
    assert store.tasks()[0]["payload"]["date"] == "2026-09-28"


def test_current_date_and_start_must_be_calendar_covered(store, monkeypatch):
    verified_calendar(store, monkeypatch)
    assert scheduler.enqueue_daily(store, now=datetime.fromisoformat("2026-10-05T22:00:00+08:00"))["code"] == "CALENDAR_NOT_CURRENT"
    store.set_meta("daily_start_date", "2026-01-01")
    assert scheduler.enqueue_daily(store, now=datetime.fromisoformat("2026-10-04T22:00:00+08:00"))["code"] == "CALENDAR_START_UNCOVERED"
    assert not store.tasks()


def test_missing_daily_plan_never_claims_success(store, monkeypatch):
    verified_calendar(store, monkeypatch)
    settings = store.meta("settings")
    settings.pop("daily_plan")
    store.set_meta("settings", settings)
    result = scheduler.execute_daily(store, {"snapshot_id": "calendar-fixture", "date": "2026-09-30"})
    assert result["task_status"] == "blocked"
    assert result["code"] == "DAILY_PLAN_REQUIRED"
    result = scheduler.execute_daily(store, {"snapshot_id": "calendar-fixture", "date": "2026-10-01"})
    assert result["status"] == "no_trading"
    assert result["task_status"] == "succeeded"


def test_finite_daily_family_and_maturity_on_explicit_development_path(store):
    from lqw.data import make_demo_snapshot
    snapshot = store.publish_snapshot(make_demo_snapshot())
    baseline = store.add_document("strategy", {"spec": {"strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": "1"}}}})
    candidate = store.add_document("strategy", {"spec": {"strategy": {"kind": "moving_average", "lookback": 5, "weights": {"DEMO_SH": "1"}}}})
    broken = store.add_document("strategy", {"spec": {"strategy": {"kind": "unknown"}}})
    settings = store.meta("settings")
    settings["daily_plan"] = {"baseline_strategy_id": baseline["id"], "candidate_strategy_ids": [candidate["id"], broken["id"]],
                              "parameters": {"start_date": "2012-01-02"}, "family_id": "fixture-family", "confirmed": True}
    store.set_meta("settings", settings)
    payload = {"snapshot_id": snapshot["id"], "date": "2012-01-31"}
    assert scheduler.execute_daily(store, payload)["code"] == "VERIFIED_CALENDAR_REQUIRED"
    result = scheduler.execute_daily(store, {**payload, "development_mode": True})
    assert result["status"] == "partial"
    assert result["task_status"] == "blocked"
    assert len(result["run_ids"]) == 3
    assert len(result["candidate_ids"]) == 2
    assert [row["status"] for row in result["observations"]] == ["completed", "completed", "blocked"]
    assert result["evidence"] == "synthetic"
    assert result["automatic_adoption"] is False
    assert result["confirmatory_test"] is False
    assert result["data_update"]["incremental_fetch_executed"] is False
    assert result["label_maturity"]["security_return_labels_computed"] is False
    labels = result["label_maturity"]["horizons"]
    assert [row["immature_anchor_dates"] for row in labels] == [1, 3, 5, 7, 10]
    for identity in result["run_ids"]:
        run = store.get_document(identity)
        assert run["parameters"]["end_date"] == "2012-01-31"
        assert run["evidence"] == "synthetic"
    assert len(store.documents("daily_report")) == 1
    assert store.meta("active_strategy_id") is None


def test_daily_zero_trade_success_is_preserved(store):
    from lqw.data import make_demo_snapshot
    snapshot = store.publish_snapshot(make_demo_snapshot())
    baseline = store.add_document("strategy", {"spec": {"strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": "0"}}}})
    candidate = store.add_document("strategy", {"spec": {"strategy": {"kind": "moving_average", "lookback": 5, "weights": {"DEMO_SH": "0"}}}})
    plan = {"baseline_strategy_id": baseline["id"], "candidate_strategy_ids": [candidate["id"]], "parameters": {},
            "family_id": "cash-only-fixture", "confirmed": True}
    result = scheduler.execute_daily(store, {"snapshot_id": snapshot["id"], "date": "2012-01-31", "development_mode": True, "plan": plan})
    assert result["task_status"] == "succeeded"
    assert all(row["zero_trades"] for row in result["observations"])
    assert len(store.documents("candidate")) == 1


def test_cancel_during_last_account_preserves_trials_without_success_report(store, monkeypatch):
    from lqw.data import make_demo_snapshot
    from lqw.worker import execute_task
    from lqw import engine
    snapshot = store.publish_snapshot(make_demo_snapshot())
    strategies = [store.add_document("strategy", {"spec": {"strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": weight}}}})
                  for weight in ("0.5", "0.6")]
    plan = {"baseline_strategy_id": strategies[0]["id"], "candidate_strategy_ids": [strategies[1]["id"]],
            "parameters": {}, "family_id": "cancel-fixture", "confirmed": True}
    task = store.enqueue("daily", {"snapshot_id": snapshot["id"], "date": "2012-01-31", "development_mode": True, "plan": plan})
    store.claim("test-worker")
    calls = []
    def calculation(*_):
        calls.append(True)
        if len(calls) == 2:
            store.cancel(task["id"])
        return {"status": "completed", "evidence": "synthetic", "accounting_validated": True, "metrics": {}, "fills": [],
                "equity_curve": [{"date": "2012-01-31", "return": 0.0}]}
    monkeypatch.setattr(engine, "run_backtest", calculation)
    execute_task(store, task["id"])
    assert store.task(task["id"])["status"] == "cancelled"
    assert len(store.documents("run")) == 2
    assert store.documents("candidate") == []
    assert store.documents("daily_report") == []


class LaunchctlFixture:
    def __init__(self, *, bootstrap_fails=False, bootout_fails=False):
        self.loaded = False
        self.bootstrap_fails = bootstrap_fails
        self.bootout_fails = bootout_fails
        self.calls = []

    def __call__(self, command, **kwargs):
        self.calls.append(command)
        operation = command[1]
        if operation == "print":
            return SimpleNamespace(returncode=0 if self.loaded else 113)
        if operation == "bootstrap":
            if self.bootstrap_fails:
                return SimpleNamespace(returncode=5)
            self.loaded = True
        elif operation == "bootout":
            if self.bootout_fails:
                return SimpleNamespace(returncode=5)
            self.loaded = False
        return SimpleNamespace(returncode=0)


def test_activation_requires_real_inputs_without_touching_launchd(store, tmp_path, monkeypatch):
    from lqw.data import make_demo_snapshot
    monkeypatch.setattr(scheduler, "system_timezone", lambda: "Asia/Shanghai")
    snapshot = store.publish_snapshot(make_demo_snapshot())
    settings = store.meta("settings")
    settings.update(daily_plan=plan_fixture(store), daily_snapshot_id=snapshot["id"])
    store.set_meta("settings", settings)
    runner = LaunchctlFixture()
    destination = tmp_path / "LaunchAgents"
    result = scheduler.activate_schedule(store, launch_agents_dir=destination, runner=runner)
    assert result["status"] == "blocked"
    assert result["code"] == "VERIFIED_CALENDAR_REQUIRED"
    assert runner.calls == []
    assert not destination.exists()
    assert not store.meta("settings")["schedule_enabled"]


def test_explicit_activation_and_removal_only_own_instance(store, tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "_activation_ready", lambda *_: None)
    directory = tmp_path / "LaunchAgents"
    directory.mkdir()
    foreign = directory / "other.application.plist"
    foreign.write_bytes(b"another app's unchanged file")
    runner = LaunchctlFixture()
    result = scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner,
                                         now=datetime.fromisoformat("2026-10-04T22:00:00+08:00"))
    assert result["status"] == "enabled"
    assert store.meta("settings")["schedule_enabled"] is True
    assert store.meta("daily_start_date") == "2026-10-04"
    assert scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner)["already_enabled"] is True
    assert sum(command[1] == "bootstrap" for command in runner.calls) == 1
    assert scheduler.deactivate_schedule(store, launch_agents_dir=directory, runner=runner)["status"] == "disabled"
    assert store.meta("settings")["schedule_enabled"] is False
    assert not runner.loaded
    assert list(directory.iterdir()) == [foreign]
    assert foreign.read_bytes() == b"another app's unchanged file"
    for command in runner.calls:
        assert command[0] == "/bin/launchctl"
        assert "other.application" not in " ".join(command)


def test_bootstrap_failure_rolls_back_and_keeps_gate_disabled(store, tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "_activation_ready", lambda *_: None)
    directory = tmp_path / "LaunchAgents"
    runner = LaunchctlFixture(bootstrap_fails=True)
    result = scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner)
    assert result["code"] == "LAUNCHD_BOOTSTRAP_FAILED"
    assert store.meta("settings")["schedule_enabled"] is False
    assert list(directory.iterdir()) == []


def test_conflicting_plist_never_overwritten_or_removed(store, tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "_activation_ready", lambda *_: None)
    _, directory, destination, _, _ = scheduler._schedule_paths(store, tmp_path / "LaunchAgents")
    directory.mkdir()
    destination.write_bytes(b"preexisting different content")
    runner = LaunchctlFixture()
    assert scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner)["code"] == "LAUNCHD_FILE_CONFLICT"
    assert scheduler.deactivate_schedule(store, launch_agents_dir=directory, runner=runner)["code"] == "LAUNCHD_FILE_CONFLICT"
    assert destination.read_bytes() == b"preexisting different content"
    assert runner.calls == []


def test_unverified_stop_keeps_enabled_status_and_own_file(store, tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "_activation_ready", lambda *_: None)
    directory = tmp_path / "LaunchAgents"
    runner = LaunchctlFixture(bootout_fails=True)
    result = scheduler.activate_schedule(store, launch_agents_dir=directory, runner=runner)
    stopped = scheduler.deactivate_schedule(store, launch_agents_dir=directory, runner=runner)
    assert stopped["code"] == "LAUNCHD_BOOTOUT_FAILED"
    assert store.meta("settings")["schedule_enabled"] is True
    assert runner.loaded
    assert len(list(directory.iterdir())) == 1


def raw_update_fixture(monkeypatch):
    """Actual collector/HTTPX mock transport; never reads the real Keychain."""
    import json
    import httpx
    from lqw import data, security
    original_client = data.TushareClient
    calls, credentials = [], []
    current = {"token": "daily-test-secret-first-token"}
    codes = {"SSE": "600000.SH", "SZSE": "000001.SZ", "BSE": "430047.BJ"}
    def get(_):
        credentials.append(current["token"])
        return current["token"]
    def handler(request):
        payload = json.loads(request.content)
        calls.append(payload)
        api, params = payload["api_name"], payload["params"]
        if current.get("deny_api") == api:
            return httpx.Response(200, json={"code": 2002, "msg": "抱歉没有访问该接口的权限", "data": None})
        if api == "trade_cal":
            rows = [{"exchange": params["exchange"], "cal_date": params["start_date"], "is_open": 1, "pretrade_date": "20231229"}]
        elif api == "stock_basic":
            code = codes[params["exchange"]]
            rows = [{"ts_code": code, "symbol": code[:6], "name": "mock", "exchange": params["exchange"],
                     "market": "主板", "list_status": "L", "list_date": "20000101", "delist_date": None}] if params["list_status"] == "L" else []
        elif api == "suspend_d":
            rows = []
        else:
            selected = [params["ts_code"]] if "ts_code" in params else codes.values()
            rows = [{"ts_code": code, "trade_date": params.get("trade_date", params.get("start_date")),
                     "open": 10, "high": 11, "low": 9, "close": 10, "pre_close": 10, "vol": 100,
                     "amount": 1000, "adj_factor": 1, "up_limit": 11, "down_limit": 9} for code in selected]
        fields = data.API_FIELDS[api].split(",")
        return httpx.Response(200, json={"code": 0, "msg": None, "data": {"fields": fields, "items": [[row.get(field) for field in fields] for row in rows]}})
    def factory(token, **kwargs):
        assert kwargs == {"max_attempts": 1}
        return original_client(token, max_attempts=1, min_interval=0, transport=httpx.MockTransport(handler))
    monkeypatch.setattr(security.Keychain, "get", get)
    monkeypatch.setattr(data, "TushareClient", factory)
    return calls, credentials, current


def update_plan(store, budget=100):
    plan = plan_fixture(store)
    plan["data_update"] = {"enabled": True, "benchmark_codes": ["000300.SH"], "max_requests": budget}
    return plan


@pytest.mark.parametrize("update", [None, True, {"enabled": 1}, {"enabled": True},
    {"enabled": True, "benchmark_codes": ["000300.SH"], "max_requests": 0},
    {"enabled": True, "benchmark_codes": ["000300.SH"], "max_requests": 501},
    {"enabled": True, "benchmark_codes": ["000300.SH"], "max_requests": True},
    {"enabled": True, "benchmark_codes": ["000300.SH", "000300.SH"], "max_requests": 1},
    {"enabled": True, "benchmark_codes": ["unexpected"], "max_requests": 1},
    {"enabled": False, "unknown": 1}])
def test_daily_update_config_is_explicit_and_bounded(store, update):
    plan = plan_fixture(store)
    plan["data_update"] = update
    assert scheduler.validate_daily_plan(store, plan)[1]["code"] == "DAILY_DATA_UPDATE_INVALID"
    assert store.meta("settings")["schedule_enabled"] is False


def test_development_rejects_enabled_update_before_keychain_or_network(store, monkeypatch):
    calls, credentials, _ = raw_update_fixture(monkeypatch)
    result = scheduler.execute_daily(store, {"date": "2024-01-02", "development_mode": True, "plan": update_plan(store)})
    assert result["code"] == "DEVELOPMENT_NETWORK_UPDATE_FORBIDDEN"
    assert calls == credentials == []
    assert not store.documents("data_collection")
    assert not store.documents("candidate")


def test_partial_daily_update_is_persisted_without_snapshot_or_candidates(store, monkeypatch):
    from lqw.worker import execute_task
    calls, credentials, _ = raw_update_fixture(monkeypatch)
    plan = update_plan(store, 3)
    task = store.enqueue("daily", {"date": "2024-01-02", "plan": plan})
    store.claim("daily-fixture")
    execute_task(store, task["id"])
    stored = store.task(task["id"])
    assert stored["status"] == "blocked"
    result = stored["result"]
    assert result["code"] == "DAILY_RAW_UPDATE_INCOMPLETE"
    assert result["progress"]["pending"] > 0
    assert len(calls) == 3 and len(credentials) == 1
    assert store.get_document(result["collection_id"])["evidence"] == "real_unverified"
    assert result["data_update"]["converted_to_verified_snapshot"] is False
    assert not store.documents("run") and not store.documents("candidate")
    assert not store.documents("daily_report")


def test_daily_retry_same_job_resumes_with_new_current_credential(store, monkeypatch):
    calls, credentials, current = raw_update_fixture(monkeypatch)
    plan = update_plan(store, 3)
    payload = {"date": "2024-01-02", "plan": plan}
    first = scheduler.execute_daily(store, payload)
    first_requests = [{key: value for key, value in call.items() if key != "token"} for call in calls]
    current["token"] = "daily-test-secret-second-token"
    # A per-attempt budget change does not rename the frozen data request plan.
    plan["data_update"]["max_requests"] = 100
    second = scheduler.execute_daily(store, payload)
    assert second["job_id"] == first["job_id"]
    assert second["task_status"] == "blocked"  # raw complete is not a verified snapshot
    assert second["data_update"]["collection_status"] == "completed"
    assert len(credentials) == 2 and credentials[0] != credentials[1]
    assert len(calls) == 22
    all_requests = [{key: value for key, value in call.items() if key != "token"} for call in calls]
    assert all(all_requests.count(item) == 1 for item in first_requests)
    assert {call["token"] for call in calls[3:]} == {current["token"]}
    assert not store.documents("run") and not store.documents("candidate")
    for document in store.documents("data_collection"):
        assert all(token not in str(document) for token in credentials)


def test_complete_raw_update_does_not_certify_synthetic_snapshot(store, monkeypatch):
    from lqw.data import make_demo_snapshot
    raw_update_fixture(monkeypatch)
    snapshot = store.publish_snapshot(make_demo_snapshot())
    result = scheduler.execute_daily(store, {"date": "2012-01-31", "snapshot_id": snapshot["id"], "plan": update_plan(store)})
    assert result["code"] == "DAILY_NORMALIZATION_BLOCKED"
    assert result["data_update"]["collection_status"] == "completed"
    assert store.get_document(result["normalization_id"])["status"] == "blocked"
    assert result["data_update"]["used_snapshot_id"] is None
    assert not store.documents("run") and not store.documents("candidate")


def verified_research_snapshot(store):
    from lqw.data import make_demo_snapshot
    snapshot = make_demo_snapshot()
    snapshot["evidence"] = "verified"
    snapshot["quality"]["validated_contracts"] = ["identity", "calendar", "raw_prices", "corporate_actions", "historical_rules", "point_in_time"]
    snapshot["benchmark_kind"] = "price_index"
    snapshot["calendar_coverage"] = {"verified": True, "start_date": snapshot["calendar"][0], "end_date": snapshot["calendar"][-1],
                                     "exchanges": ["SSE", "SZSE", "BSE"], "source": "mock fixture only"}
    for rule in snapshot["rules"]:
        rule.update(state="normal", source="mock independent rule fixture", evidence="verified", price_tick="0.01", sell_odd_lot=True)
    for row in snapshot["bars"]:
        row.update(state="normal", price_limit_status="unrestricted", known_at=row["date"] + "T15:00:00+08:00")
    return store.publish_snapshot(snapshot)


def test_complete_update_never_falls_back_to_separate_preexisting_snapshot(store, monkeypatch):
    calls, _, _ = raw_update_fixture(monkeypatch)
    snapshot = verified_research_snapshot(store)
    plan = update_plan(store)
    plan["parameters"]["start_date"] = "2012-01-02"
    result = scheduler.execute_daily(store, {"date": "2012-01-31", "snapshot_id": snapshot["id"], "plan": plan})
    assert result["status"] == "blocked" and result["code"] == "DAILY_NORMALIZATION_BLOCKED"
    update = result["data_update"]
    assert update["collection_status"] == "completed" and len(calls) == 22
    assert update["raw_evidence"] == "real_unverified"
    assert update["used_snapshot_id"] is None
    assert update["converted_to_verified_snapshot"] is False
    assert store.get_document(update["collection_id"])["quality"]["complete"] is False
    report = store.get_document(result["normalization_id"])
    assert report["status"] == "blocked"
    assert not result["run_ids"] and not store.documents("run")
    assert not store.meta("settings")["schedule_enabled"]
    # Re-observation does not re-fetch complete raw blocks or overwrite trials.
    for _ in range(2):
        repeated = scheduler.execute_daily(store, {"date": "2012-01-31", "snapshot_id": snapshot["id"], "plan": plan})
        assert repeated["status"] == "blocked"
        assert repeated["data_update"]["job_id"] == update["job_id"]
        assert repeated["data_update"]["http_attempts_this_run"] == 0
    assert len(calls) == 22
    assert not store.documents("daily_report")


def test_daily_credential_failure_stays_sanitized_and_never_starts_research(store, monkeypatch):
    from lqw.security import CredentialError, Keychain
    def missing(_):
        raise CredentialError("TOKEN_MISSING", "sensitive-private-exception-text")
    monkeypatch.setattr(Keychain, "get", missing)
    result = scheduler.execute_daily(store, {"date": "2024-01-02", "plan": update_plan(store)})
    assert result["code"] == "DAILY_RAW_CREDENTIAL_REQUIRED"
    assert result["data_update"]["reason"]["code"] == "TOKEN_MISSING"
    assert "sensitive" not in str(result)
    assert not store.documents("run") and not store.documents("candidate")


def test_blocked_raw_update_cannot_research_even_with_verified_snapshot(store, monkeypatch):
    _, _, current = raw_update_fixture(monkeypatch)
    current["deny_api"] = "daily"
    snapshot = verified_research_snapshot(store)
    result = scheduler.execute_daily(store, {"date": "2012-01-31", "snapshot_id": snapshot["id"], "plan": update_plan(store)})
    assert result["code"] == "DAILY_RAW_UPDATE_INCOMPLETE"
    assert result["data_update"]["collection_status"] == "blocked"
    assert result["data_update"]["progress"]["blocked"] == 1
    assert "PERMISSION_DENIED" in result["data_update"]["quality"]["issues"]
    assert not store.documents("run") and not store.documents("candidate")


def test_raw_completion_cannot_bypass_actual_snapshot_contract_checks(store, monkeypatch):
    from lqw.data import read_snapshot
    raw_update_fixture(monkeypatch)
    original = verified_research_snapshot(store)
    value = read_snapshot(store.root / "snapshots", original["id"])
    value["bars"][0].pop("known_at")
    broken = store.publish_snapshot(value)
    result = scheduler.execute_daily(store, {"date": "2012-01-31", "snapshot_id": broken["id"], "plan": update_plan(store)})
    assert result["code"] == "DAILY_NORMALIZATION_BLOCKED"
    assert result["data_update"]["collection_status"] == "completed"
    assert not store.documents("run") and not store.documents("candidate")


def test_absent_or_disabled_daily_update_never_reads_keychain(store, monkeypatch):
    from lqw.data import make_demo_snapshot
    calls, credentials, _ = raw_update_fixture(monkeypatch)
    snapshot = store.publish_snapshot(make_demo_snapshot())
    plan = plan_fixture(store)
    for update in (None, {"enabled": False}):
        if update is not None:
            plan["data_update"] = update
        result = scheduler.execute_daily(store, {"date": "2012-01-31", "snapshot_id": snapshot["id"],
                                                  "development_mode": True, "plan": plan})
        assert result["status"] == "completed"
        assert result["data_update"]["incremental_fetch_executed"] is False
    assert calls == credentials == []


def test_daily_normalizes_this_collection_before_research_with_local_review(tmp_path, monkeypatch):
    from lqw.data import canonical
    from lqw.evidence import import_pack, review_pack
    from lqw.normalization import CONTRACTS
    from test_normalization import raw_collection, evidence_pack
    store, collection_id = raw_collection(tmp_path / 'normalized-daily')
    pack = evidence_pack(store)
    source = store.root / 'synthetic-test-pack.json'
    source.write_bytes(canonical(pack))
    imported = import_pack(store, source)
    review_pack(store, imported['id'], {'contracts': {name: True for name in CONTRACTS}, 'source_review_confirmed': True,
        'review_note': 'Synthetic fixture only: exercises local review plumbing and does not certify actual market facts.'})
    strategies = [store.add_document('strategy', {'spec': {'strategy': {'kind': 'buy_hold', 'weights': {'TEST-SSE': weight}}}})
                  for weight in ('0.5', '0.6')]
    plan = {'baseline_strategy_id': strategies[0]['id'], 'candidate_strategy_ids': [strategies[1]['id']],
            'parameters': {}, 'family_id': 'synthetic-normalization-integration', 'confirmed': True,
            'data_update': {'enabled': True, 'benchmark_codes': ['000300.SH'], 'max_requests': 100,
                            'evidence_pack_id': imported['id'], 'base_collection_ids': []}}
    def collected(*_, **__):
        return {'enabled': True, 'job_id': 'collect-fixture', 'collection_id': collection_id, 'collection_status': 'completed',
                'incremental_fetch_executed': True, 'http_attempts_this_run': 22, 'raw_evidence': 'real_unverified',
                'converted_to_verified_snapshot': False, 'used_snapshot_id': None}, None
    monkeypatch.setattr(scheduler, '_daily_raw_update', collected)
    output = scheduler.execute_daily(store, {'date': '2024-01-03', 'plan': plan})
    assert output['status'] == 'completed', output
    update = output['data_update']
    assert update['converted_to_verified_snapshot'] is True
    assert update['normalized_collection_ids'] == [collection_id]
    assert update['used_snapshot_id'] == output['snapshot_id']
    assert store.get_document(update['normalization_id'])['status'] == 'completed'
    assert all(store.get_document(identity)['snapshot_id'] == output['snapshot_id'] for identity in output['run_ids'])
    assert output['snapshot_id'] in store.meta('normalized_snapshots')
    store.set_meta('evidence_reviews', {})
    blocked = scheduler.execute_daily(store, {'date': '2024-01-03', 'plan': plan})
    assert blocked['code'] == 'DAILY_NORMALIZATION_BLOCKED'
    assert blocked['run_ids'] == []


def test_daily_reuses_one_streaming_view_and_registers_large_details(store, monkeypatch):
    from lqw import data, engine
    from lqw.detail_store import DetailReader
    snapshot = data.make_demo_snapshot()
    # Real row count crosses the external-detail threshold. Extra identities
    # are explicitly synthetic copies and remain outside strategy weights.
    originals = list(snapshot['bars'])
    security = snapshot['securities'][0]
    for i in range(5):
        sid = 'SYNTHETIC-DETAIL-' + str(i)
        snapshot['securities'].append({**security, 'security_id': sid})
        snapshot['bars'].extend({**row, 'security_id': sid} for row in originals if row['security_id'] == security['security_id'])
    for row in snapshot['bars']:
        row.update(open='10', high='11', low='9', close='10', limit_up='11', limit_down='9')
    published = store.publish_snapshot(snapshot)
    calls, original = [], engine.make_view
    def tracked(value):
        if hasattr(value, 'iter_rows'):
            calls.append(value.identity)
        return original(value)
    monkeypatch.setattr(engine, 'make_view', tracked)
    monkeypatch.setattr(data, 'read_snapshot', lambda *_: (_ for _ in ()).throw(AssertionError('eager snapshot prohibited')))
    plan = plan_fixture(store)
    active = store.add_document('strategy', {'spec': {'strategy': {'kind': 'buy_hold', 'weights': {'DEMO_SH': '0.5'}}}})
    plan['baseline_strategy_id'] = active['id']
    plan['parameters']['max_participation'] = '0.1'
    output = scheduler.execute_daily(store, {'snapshot_id': published['id'], 'date': '2012-01-31',
                                             'development_mode': True, 'plan': plan})
    assert output['status'] == 'completed', output
    assert calls == [published['id']]
    assert any(store.get_document(identity)['result']['detail_counts']['fills'] > 0 for identity in output['run_ids'])
    for identity, observation in zip(output['run_ids'], output['observations']):
        result = store.get_document(identity)['result']
        assert 'fills' not in result
        assert observation['zero_trades'] is (result['detail_counts']['fills'] == 0)
        detail_id = result['detail_refs']['detail_id']
        assert store.get_document(detail_id)['kind'] == 'research_detail'
        assert DetailReader(store.root / 'research-details', detail_id).verify()['detail_id'] == detail_id
