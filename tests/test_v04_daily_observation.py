"""Offline counterexamples for fixed daily observations and unchanged budgets."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
import hashlib
from unittest.mock import patch

import httpx
import pytest

from lqw import historical_update, multiyear_provider as shared, v04_ingestion as ingestion
from lqw.akshare_provider import ProviderError
from lqw.contracts import ResearchBlocked
from lqw.store import Store, canonical, digest
from test_v04_ingestion import DAY, NOW, Provider, setup


@pytest.fixture
def wire(tmp_path, monkeypatch):
    state = {"at": NOW, "mutate": None, "fail": None}
    source = Provider(mutate=lambda api, params, value: state["mutate"](api, params, value) if state["mutate"] else None)
    captured = []
    source.factory(raw_sink=lambda raw, meta: captured.append(raw), field_contract=ingestion.FIELDS)
    monkeypatch.setattr(shared, "ledger_root", lambda: tmp_path / "global-ledger")
    monkeypatch.setattr(shared, "prior_usage", lambda: {"tushare": 0, "akshare": 0})
    monkeypatch.setattr(shared.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(shared, "now", lambda: state["at"].isoformat())
    monkeypatch.setattr(ingestion.Keychain, "get", lambda self: "offline-test-secret")
    sent = []
    def transport(request):
        request = json.loads(request.content)
        request["params"].pop("limit", None)
        sent.append(request)
        if state["fail"] and state["fail"](request):
            return httpx.Response(503, content=b"temporarily unavailable")
        source.request(request["api_name"], request["params"], limit=ingestion.LIMITS[request["api_name"]])
        return httpx.Response(200, content=captured[-1])
    original = shared.request_tushare
    monkeypatch.setattr(shared, "request_tushare", lambda token, request, output, **kwargs:
        original(token, request, output, transport=httpx.MockTransport(transport), **kwargs))
    def run(store, config, day=DAY):
        with patch("lqw.store.utcnow", return_value=state["at"].isoformat()):
            return ingestion.run_update(store, config["id"], day, _now=lambda: state["at"])
    return state, sent, run


def test_before_fixed_window_does_not_reserve_or_fetch(tmp_path, wire, monkeypatch):
    state, sent, run = wire; state["at"] = NOW - timedelta(seconds=1)
    monkeypatch.setattr(ingestion.Keychain, "get", lambda self: pytest.fail("No credential read before refresh time"))
    store = Store(tmp_path / "workspace"); config = setup(store)
    result = run(store, config)
    assert result["status"] == "blocked" and result["request_count"] == 0
    assert not sent and not store.documents("v04_update_attempt")
    assert any(gap["code"] == "refresh_window_not_reached" for gap in result["gaps"])


def _external_row(api, params, code):
    return {"ts_code": code, "trade_date": params.get("trade_date"), "name": "外部证券", "type": "ST",
            "type_name": "风险警示", "suspend_type": "S", "suspend_timing": None,
            "ann_date": params.get("ann_date", "20261022"), "imp_ann_date": params.get("imp_ann_date", "20261022"),
            "end_date": "20260630", "ex_date": "20261026", "div_proc": "预案"}


@pytest.mark.parametrize("api,date_key", [("stock_st", "trade_date"), ("suspend_d", "trade_date"),
                                         ("dividend", "ann_date"), ("dividend", "imp_ann_date")])
def test_nonempty_response_before_window_is_not_current_observation(tmp_path, wire, api, date_key):
    state, sent, run = wire
    request = {"api": api, "params": {date_key: "20261022"}, "limit": ingestion.LIMITS[api]}
    def mutate(current_api, params, value):
        if current_api == api and params == request["params"]:
            code = "600998.SH" if state["at"] < NOW else "600999.SH"
            row = _external_row(api, params, code)
            value["data"]["items"] = [[row.get(key) for key in value["data"]["fields"]]]
    state["mutate"] = mutate; state["at"] = NOW - timedelta(hours=1)
    old = shared.request_tushare("offline-test-secret", request, tmp_path / "old", fields=ingestion.FIELDS)
    assert old["result"]["rows"][0]["ts_code"] == "600998.SH"
    state["at"] = NOW
    store = Store(tmp_path / "workspace"); config = setup(store); run(store, config)
    new = next(r for r in store.documents("v04_update_receipt") if r["request"]["api"] == api and r["request"]["params"] == request["params"])
    assert new["accepted"] and new["rows"][0]["ts_code"] == "600999.SH"
    assert new["acquired_at"] == NOW.isoformat() and new["shared_provider_receipt"]["id"] != old["id"]
    assert sum(r["api_name"] == api and r["params"] == request["params"] for r in sent) == 2


def test_new_business_day_refreshes_old_announcement_query_and_keeps_original(tmp_path, wire):
    state, sent, run = wire
    def mutate(api, params, value):
        if api == "dividend" and params == {"ann_date": "20261022"}:
            row = _external_row(api, params, "600998.SH" if state["at"] == NOW else "600999.SH")
            value["data"]["items"] = [[row.get(key) for key in value["data"]["fields"]]]
    state["mutate"] = mutate
    store = Store(tmp_path / "workspace"); config = setup(store)
    first = run(store, config)
    old = next(r for r in store.documents("v04_update_receipt") if r["request"]["api"] == "dividend" and r["request"]["params"] == {"ann_date": "20261022"})
    old_bytes = (store.root / old["raw_path"]).read_bytes()
    state["at"] = NOW + timedelta(days=1)
    second = run(store, config, "2026-10-23")
    new = next(r for r in store.documents("v04_update_receipt") if r["session_id"] == second["session_id"] and r["request"]["api"] == "dividend" and r["request"]["params"] == {"ann_date": "20261022"})
    assert first["status"] == second["status"] == "completed"
    assert old["observation_id"] != new["observation_id"]
    assert new["rows"][0]["ts_code"] == "600999.SH" and new["acquired_at"] == state["at"].isoformat()
    assert (store.root / old["raw_path"]).read_bytes() == old_bytes
    assert sum(r["api_name"] == "dividend" and r["params"] == {"ann_date": "20261022"} for r in sent) == 2


def test_changing_refresh_time_same_day_cannot_create_another_observation(tmp_path, wire):
    state, sent, run = wire
    store = Store(tmp_path / "workspace"); config = setup(store)
    assert run(store, config)["status"] == "completed"
    count = len(sent)
    changed = ingestion.save_update_config(store, {**config["definition"], "refresh_time": "20:01"})
    state["at"] = NOW + timedelta(minutes=2)
    result = run(store, changed)
    assert result["status"] == "blocked" and len(sent) == count
    with shared.ledger() as (db, _):
        assert db.execute("SELECT COUNT(*) FROM historical_daily_observation_slots").fetchone()[0] == 12
        assert db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 12


def test_failed_observation_keeps_two_attempt_limit_and_blocks_next_day_bypass(tmp_path, wire):
    state, sent, run = wire
    state["fail"] = lambda request: request["api_name"] == "stock_basic" and request["params"]["list_status"] == "L"
    store = Store(tmp_path / "workspace"); config = setup(store)
    for _ in range(3):
        assert run(store, config)["status"] == "partial"
    state["at"] = NOW + timedelta(days=1)
    assert run(store, config, "2026-10-23")["status"] == "partial"
    assert sum(r["api_name"] == "stock_basic" and r["params"]["list_status"] == "L" for r in sent) == 2
    with shared.ledger() as (db, _):
        counts = db.execute("SELECT COUNT(*) FROM attempts WHERE endpoint='stock_basic' GROUP BY request_key").fetchall()
        assert max(row[0] for row in counts) == 2
        assert dict(db.execute("SELECT provider,cap FROM policy")) == shared.CAPS


def test_old_successful_cache_cannot_hide_later_failed_retry_for_new_day(tmp_path, wire):
    state, sent, run = wire
    request = {"api": "daily", "params": {"trade_date": "20261022"}, "limit": ingestion.LIMITS["daily"]}
    def register(day):
        observation = ingestion.observation_contract(day, "20:00", {**request, "fields": ingestion.FIELDS["daily"]})
        with shared.ledger() as (db, _):
            historical_update.register_plan(db, observation["plan"])
        return observation["id"]
    first_id = register(DAY)
    state["mutate"] = lambda api, params, value: value["data"].update(items=[])
    first = shared.request_tushare("offline-test-secret", request, tmp_path / "first", fields=ingestion.FIELDS,
                                  observation=first_id, cache_acceptable=lambda receipt: bool(receipt["result"]["rows"]))
    assert first["result"]["accepted"] and not first["result"]["rows"]
    state["fail"] = lambda request: True
    second = shared.request_tushare("offline-test-secret", request, tmp_path / "first", fields=ingestion.FIELDS,
                                   observation=first_id, cache_acceptable=lambda receipt: bool(receipt["result"]["rows"]))
    assert not second["result"]["accepted"] and len(sent) == 2
    # Historical successful replay stays available under its original identity.
    replay = shared.request_tushare("offline-test-secret", request, tmp_path / "first", fields=ingestion.FIELDS, observation=first_id)
    assert replay["id"] == first["id"] and len(sent) == 2
    state["at"] = NOW + timedelta(days=1)
    next_id = register("2026-10-23")
    with pytest.raises(ProviderError, match="PREVIOUS_OBSERVATION_UNRESOLVED"):
        shared.request_tushare("offline-test-secret", request, tmp_path / "next", fields=ingestion.FIELDS, observation=next_id)
    assert len(sent) == 2


@pytest.mark.parametrize("changed", ["day", "time", "fields", "early"])
def test_portable_proof_rejects_self_consistent_but_wrong_observation(tmp_path, wire, changed):
    state, sent, run = wire
    store = Store(tmp_path / "workspace"); config = setup(store); run(store, config)
    receipt = deepcopy(store.documents("v04_update_receipt")[0])
    attempt = deepcopy(store.get_document(receipt["attempt_id"]))
    if changed == "fields":
        attempt["request"]["fields"] += ",unrequested_field"
    day = "2026-10-21" if changed == "day" else DAY
    refresh_time = "19:00" if changed == "time" else "20:00"
    observation = ingestion.observation_contract(day, refresh_time, attempt["request"])
    attempt["observation"] = observation; receipt["observation_id"] = observation["id"]
    proof = receipt["shared_provider_receipt"]
    proof["call"] = {**attempt["request"], "provider": "tushare", "programme_sha256": shared.PROGRAMME, "observation_version": observation["id"]}
    if changed == "early":
        receipt["acquired_at"] = proof["started_at"] = proof["finished_at"] = (NOW-timedelta(seconds=1)).isoformat()
    proof["id"] = digest({key: value for key, value in proof.items() if key != "id"})
    with pytest.raises(ResearchBlocked):
        ingestion.validate_shared_receipt(receipt, attempt, expected_day=DAY, expected_refresh_time="20:00")


def test_explicit_fields_are_bound_and_default_spellings_cannot_duplicate(tmp_path, wire):
    request = {"api": "daily_basic", "params": {"trade_date": "20261022"}, "limit": 6000, "fields": ingestion.FIELDS["daily_basic"]}
    plan = ingestion.observation_contract(DAY, "20:00", request)["plan"]
    with shared.ledger() as (db, _):
        assert historical_update.register_plan(db, plan) == digest(plan)
        with pytest.raises(ProviderError, match="OBSERVATION_CALL_NOT_REGISTERED"):
            historical_update.bind_observation(db, digest(plan), "tushare", "changed-fields", "changed-key")
        default_request = {key: value for key, value in request.items() if key != "fields"}
        duplicate = deepcopy(plan)
        duplicate["requests"] = [{"provider": "tushare", "request": default_request, "refresh": True},
                                 {"provider": "tushare", "request": {**default_request, "fields": shared.API_FIELDS["daily_basic"]}, "refresh": True}]
        with pytest.raises(ProviderError, match="OBSERVATION_DUPLICATE_REQUEST"):
            historical_update.register_plan(db, duplicate)


def test_failed_shared_receipt_body_size_is_checked_against_original_on_import(tmp_path, wire):
    from lqw.migration import MigrationError, export_workspace, import_workspace
    from test_v04_migration import rewrite_archive
    state, sent, run = wire; state["fail"] = lambda request: True
    store = Store(tmp_path / "workspace"); config = setup(store)
    assert run(store, config)["status"] == "blocked"
    original = store.documents("v04_update_receipt")[0]
    assert not original["accepted"] and original["raw_path"]
    archive = export_workspace(store)
    def edit(db, members):
        def replace(identity, payload, prefix):
            raw = canonical(payload); new_id = prefix + digest(payload)
            db.execute("UPDATE documents SET id=?,payload=?,payload_sha256=? WHERE id=?",
                       (new_id, raw, hashlib.sha256(raw.encode()).hexdigest(), identity))
            return new_id
        receipt = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (original["id"],)).fetchone()[0])
        proof = receipt["shared_provider_receipt"]; proof["body_size"] += 1
        proof["id"] = digest({key: value for key, value in proof.items() if key != "id"})
        changed_id = replace(original["id"], receipt, "v04-update-receipt-")
        db.execute("UPDATE files SET owner_id=? WHERE owner_id=?", (changed_id, original["id"]))
        for identity, kind, raw in list(db.execute("SELECT id,kind,payload FROM documents WHERE kind IN ('v04_file_manifest','v04_update_run')")):
            value = json.loads(raw)
            if kind == "v04_file_manifest" and value["owner_id"] == original["id"]:
                value["owner_id"] = changed_id
                replace(identity, value, "v04-file-manifest-")
            elif kind == "v04_update_run":
                value["receipt_ids"] = [changed_id if item == original["id"] else item for item in value["receipt_ids"]]
                for gap in value["gaps"]:
                    if gap.get("receipt_id") == original["id"]:
                        gap["receipt_id"] = changed_id
                replace(identity, value, "v04-update-run-")
    poisoned = rewrite_archive(archive["path"], tmp_path / "changed-body-size.zip", edit)
    # All graph identities and outer hashes remain consistent: reproducing the
    # former metadata-only failure check admits this otherwise identical ZIP.
    actual_validate = ingestion.validate_shared_receipt
    def metadata_only(payload, attempt, **kwargs):
        if not payload["accepted"]:
            kwargs["raw"] = None
        return actual_validate(payload, attempt, **kwargs)
    with patch.object(ingestion, "validate_shared_receipt", side_effect=metadata_only):
        imported = import_workspace(poisoned, tmp_path / "former-metadata-only-check")
        assert Store(imported["path"]).documents("v04_update_receipt")[0]["shared_provider_receipt"]["body_size"] == len((store.root / original["raw_path"]).read_bytes()) + 1
    with pytest.raises(MigrationError):
        import_workspace(poisoned, tmp_path / "rejected")
