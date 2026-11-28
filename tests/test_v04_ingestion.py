from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
import hashlib
import json
from unittest.mock import patch

import pytest

from lqw import v04_ingestion as ingestion, v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.store import Store, canonical
from lqw.migration import export_workspace, import_workspace

DAY = "2026-10-22"
NOW = datetime.fromisoformat(DAY + "T20:00:00+08:00")


class Provider:
    def __init__(self, *, mutate=None, stop_after=None):
        self.calls = []; self.mutate = mutate; self.sink = None; self.stop_after = stop_after
    def factory(self, *, raw_sink, field_contract):
        self.sink = raw_sink; self.fields = field_contract; return self
    def close(self):
        pass
    def request(self, api, params, *, limit):
        self.calls.append((api, deepcopy(params)))
        rows = []
        if api == "trade_cal":
            start = datetime.strptime(params["start_date"], "%Y%m%d").date(); end = datetime.strptime(params["end_date"], "%Y%m%d").date()
            rows = [{"exchange": params["exchange"], "cal_date": (start + timedelta(days=i)).strftime("%Y%m%d"),
                "is_open": int((start + timedelta(days=i)).weekday() < 5), "pretrade_date": None} for i in range((end-start).days+1)]
        elif api in {"daily", "adj_factor"}:
            if "trade_date" in params:
                days = [params["trade_date"]]
            else:
                start = datetime.strptime(params["start_date"], "%Y%m%d").date(); end = datetime.strptime(params["end_date"], "%Y%m%d").date()
                days = [(start+timedelta(days=i)).strftime("%Y%m%d") for i in range((end-start).days+1) if (start+timedelta(days=i)).weekday()<5]
            for day in days:
                for code in ([params["ts_code"]] if "ts_code" in params else ["600001.SH", "600002.SH", "600003.SH"]):
                    rows.append({"ts_code": code, "trade_date": day, **({"open": "10", "high": "11", "low": "9", "close": "10", "pre_close": "10", "vol": "100", "amount": "1000"} if api == "daily" else {"adj_factor": "2"})})
        elif api == "stock_basic" and params["list_status"] == "L":
            rows = [{"ts_code": code, "symbol": code[:6], "name": "测试", "market": "主板", "exchange": "SSE", "list_status": "L", "list_date": "20200101", "delist_date": None} for code in ("600001.SH", "600002.SH", "600003.SH")]
        elif api == "daily_basic":
            rows = [{"ts_code": code, "trade_date": params["trade_date"], "close": "10", "circ_mv": "100000"} for code in ("600001.SH", "600002.SH", "600003.SH")]
        elif api == "stk_limit":
            rows = [{"ts_code": code, "trade_date": params["trade_date"], "pre_close": "10", "up_limit": "11", "down_limit": "9"} for code in ("600001.SH", "600002.SH", "600003.SH")]
        fields = self.fields[api].split(",")
        value = {"code": 0, "data": {"fields": fields, "items": [[r.get(k) for k in fields] for r in rows]}}
        if self.mutate:
            self.mutate(api, params, value)
        raw = canonical(value).encode(); self.sink(raw, {"api": api, "params": params, "limit": limit, "fields": self.fields[api], "http_status": 200})
        return {"accepted": True, "rows": [dict(zip(value["data"]["fields"], row)) for row in value["data"]["items"]],
            "response_sha256": hashlib.sha256(raw).hexdigest(), "at_limit": False}


def setup(store, *, count=1, history=3, budget=20, contracts=True):
    data = service.demo_dataset(); data["securities"] = data["securities"][:count]
    for item in data["securities"]: item["market"] = "SSE"
    ids = [r["security_id"] for r in data["securities"]]; data["bars"] = [r for r in data["bars"] if r["security_id"] in ids]
    rule = data["bars"][0]["rule"]
    proof = {"known_at": DAY+"T15:00:00+08:00", "acquired_at": DAY+"T15:00:00+08:00", "validated_at": DAY+"T15:01:00+08:00", "source_refs": ["explicit-fixture-contract"]}
    if contracts:
        data["refresh_contracts"] = {sid: [{"effective_from": DAY, "effective_to": "2026-10-31", "rule": rule, "rule_evidence": proof,
            "price_limits": {"up_ratio": "0.1", "down_ratio": "0.1", "rounding": "ROUND_HALF_UP"},
            "corporate_coverage": {**proof, "start_date": DAY, "end_date": "2026-10-31", "events": [{"ex_date": "2026-10-23", "cash_per_share": "0.2"}]}}] for sid in ids}
    seed = service.save_dataset(store, data)
    value = {"name": "明确小范围更新", "source_family": "tushare-explicit", "seed_dataset_id": seed["id"],
        "security_map": {sid: f"60000{i+1}.SH" for i,sid in enumerate(ids)}, "history_sessions": history, "max_requests": budget, "refresh_time": "20:00"}
    config = ingestion.save_update_config(store, value)
    return config


def run(store, config, provider, *, clock=NOW, purpose="signal", cancelled=None):
    with patch("lqw.store.utcnow", return_value=clock.isoformat()):
        return ingestion.run_update(store, config["id"], DAY, purpose=purpose, _client_factory=provider.factory, _now=lambda: clock, cancelled=cancelled)


def test_complete_observed_response_does_not_invent_publication_and_freezes_future_terms(tmp_path):
    store = Store(tmp_path); config = setup(store); provider = Provider()
    result = run(store, config, provider)
    assert result["status"] == "completed", result["gaps"]
    assert result["request_count"] == 12 and result["formal_signal_eligible"] is True
    dataset = service.load_dataset(store, result["dataset_id"]); row = dataset.at("DEMO_01", DAY, formal=True)
    assert row["published_at"] is None and row["publication_time_status"] == "unknown"
    assert row["availability_evidence"]["available_no_later_than"] == NOW.isoformat()
    assert row["next_session"]["reference_price"] == "9.8" and row["next_session"]["upper_price"] == "10.78"
    assert row["adj_factor"] == "2" and row["circ_mv_unit"] == "wan_yuan"
    from lqw.research_fields import DAILY_BASIC_FIELDS
    assert set(row["field_times"]) == {"adj_factor", "circ_mv", "st", "suspended", "opening_blocked", "delisting", "limit_up", "limit_down",
        "corporate_action_pending", "share_unit_changed", "corporate_action_check"} | set(DAILY_BASIC_FIELDS)
    assert row["pe_ttm"] is None and row["daily_basic_observed"] is True
    assert row["volume"] == "10000" and row["amount"] == "1000000"
    before = len(provider.calls); again = run(store, config, provider)
    assert len(provider.calls) == before and again["dataset_id"] == result["dataset_id"]
    assert again["request_count"] == 12


def test_production_updates_share_global_count_cache_and_portable_receipt(tmp_path, monkeypatch):
    import httpx
    from lqw import multiyear_provider as shared
    from lqw.store import digest
    root = tmp_path / "global-ledger"
    monkeypatch.setattr(shared, "ledger_root", lambda: root)
    monkeypatch.setattr(shared, "prior_usage", lambda: {"tushare": 0, "akshare": 0})
    monkeypatch.setattr(shared.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(shared, "now", lambda: NOW.isoformat())
    monkeypatch.setattr(ingestion.Keychain, "get", lambda self: "offline-test-secret")
    source = Provider()
    captured = []
    source.factory(raw_sink=lambda raw, meta: captured.append(raw), field_contract=ingestion.FIELDS)
    def wire(request):
        request = json.loads(request.content)
        source.request(request["api_name"], request["params"], limit=ingestion.LIMITS[request["api_name"]])
        return httpx.Response(200, content=captured[-1])
    request_tushare = shared.request_tushare
    monkeypatch.setattr(shared, "request_tushare", lambda token, request, output, **kwargs:
        request_tushare(token, request, output, transport=httpx.MockTransport(wire), **kwargs))
    stores = [Store(tmp_path / name) for name in ("first", "second")]
    for number, store in enumerate(stores):
        config = setup(store)
        current = NOW + timedelta(minutes=number)
        with patch("lqw.store.utcnow", return_value=current.isoformat()):
            result = ingestion.run_update(store, config["id"], DAY, _now=lambda: current)
        assert result["status"] == "completed", result["gaps"]
        for receipt in store.iter_documents("v04_update_receipt"):
            proof = receipt["shared_provider_receipt"]
            assert proof["call"]["programme_sha256"] == shared.PROGRAMME
            assert proof["id"] == digest({key:value for key,value in proof.items() if key != "id"})
            assert receipt["acquired_at"] == NOW.isoformat()
            assert receipt["validated_at"] == current.isoformat()
    with shared.ledger() as (db, _):
        assert db.execute("SELECT COUNT(*) FROM attempts WHERE provider='tushare'").fetchone()[0] == 12
    assert len(source.calls) == 12
    exported = export_workspace(stores[1])
    restored = Store(import_workspace(exported["path"], tmp_path / "restored")["path"])
    assert len(list(restored.iter_documents("v04_update_receipt"))) == 12


def test_late_acquisition_never_becomes_past_formal_input(tmp_path):
    store = Store(tmp_path); config = setup(store)
    result = run(store, config, Provider(), clock=datetime.fromisoformat("2026-10-23T20:00:00+08:00"))
    assert result["status"] == "completed" and result["formal_signal_eligible"] is False
    data = service.load_dataset(store, result["dataset_id"])
    assert data.at("DEMO_01", DAY, formal=True) is None
    assert data.membership("DEMO_01", DAY)["status"] == "unknown"


def test_missing_effective_contract_is_partial_not_inferred_from_old_rule(tmp_path):
    store = Store(tmp_path); config = setup(store, contracts=False)
    result = run(store, config, Provider()); assert result["status"] == "partial"
    row = service.load_dataset(store, result["dataset_id"]).at("DEMO_01", DAY)
    assert "rule" not in row and "next_session" not in row
    assert result["formal_signal_eligible"] is False


def test_failed_and_interrupted_attempts_consume_logical_job_budget(tmp_path):
    store = Store(tmp_path); config = setup(store, budget=1)
    provider = Provider(mutate=lambda api, params, value: value["data"].update(items=[]))
    first = run(store, config, provider); second = run(store, config, provider)
    assert first["status"] == second["status"] == "blocked"
    assert first["request_count"] == second["request_count"] == 1 and len(provider.calls) == 1


def test_large_scope_partitions_by_date_and_retains_missing_securities(tmp_path):
    store = Store(tmp_path); config = setup(store, count=3, history=2)
    def omit(api, params, value):
        if api == "adj_factor":
            value["data"]["items"] = [r for r in value["data"]["items"] if r[0] != "600002.SH"]
    provider = Provider(mutate=omit); result = run(store, config, provider)
    assert result["status"] == "partial" and result["coverage"]["expected_daily_rows"] == 6
    assert len([r for r in provider.calls if r[0] == "daily"]) == 2
    assert all("trade_date" in params for api, params in provider.calls if api in {"daily", "adj_factor"})
    data = service.load_dataset(store, result["dataset_id"])
    assert len(data.securities) == 3 and data.at("DEMO_02", DAY).get("adj_factor") is None


@pytest.mark.parametrize("issue", ["duplicate", "wrong_date", "continuation"])
def test_unusable_responses_are_retained_without_becoming_observations(tmp_path, issue):
    store = Store(tmp_path); config = setup(store)
    def corrupt(api, params, value):
        if api == "daily":
            if issue == "duplicate": value["data"]["items"].append(value["data"]["items"][0])
            elif issue == "wrong_date": value["data"]["items"][0][1] = "20990101"
            else: value["has_more"] = True
    result = run(store, config, Provider(mutate=corrupt))
    assert result["status"] == "partial" and result["coverage"]["daily_rows"] == 0
    assert any(r["accepted"] is False and r["raw_path"] for r in store.documents("v04_update_receipt"))


def test_cancelled_update_retains_receipts_and_scope_without_more_network(tmp_path):
    store = Store(tmp_path); config = setup(store); provider = Provider()
    result = run(store, config, provider, cancelled=lambda: len(provider.calls) >= 2)
    assert result["status"] == "cancelled" and len(provider.calls) == 2
    assert len(result["receipt_ids"]) == 2


def test_same_job_lock_excludes_different_task_ids(tmp_path):
    store = Store(tmp_path); config = setup(store)
    session = {"schema_version":"v04-update-session-1","config_id":config["id"],"date":DAY,"purpose":"signal","request_limit":20}
    with ingestion._job_lock(store,"v04-update-session-"+ingestion.digest(session)):
        with pytest.raises(ResearchBlocked, match="仍在运行"):
            run(store, config, Provider())


def test_raw_receipts_and_budget_roundtrip_then_reuse_without_network(tmp_path):
    store = Store(tmp_path / "source"); config = setup(store); first = run(store, config, Provider())
    archive = export_workspace(store)
    imported = import_workspace(archive["path"], tmp_path / "imported")
    restored = Store(imported["path"])
    provider = Provider(); second = run(restored, config, provider)
    assert provider.calls == [] and second["dataset_id"] == first["dataset_id"] and second["request_count"] == 12
    assert {r["raw_sha256"] for r in restored.documents("v04_update_receipt")} == {r["raw_sha256"] for r in store.documents("v04_update_receipt")}


@pytest.mark.parametrize("issue", ["partial_open", "partial_afternoon", "resumption", "unknown"])
def test_intraday_halt_does_not_become_whole_day_suspension(tmp_path, issue):
    store = Store(tmp_path); config = setup(store)
    def response(api, params, value):
        if api == "suspend_d":
            timing, kind = {"partial_open": ("09:30-10:00", "S"), "partial_afternoon": ("14:00-15:00", "S"), "resumption": (None, "R"), "unknown": ("不明确时段", "S")}[issue]
            value["data"]["items"] = [["600001.SH", params["trade_date"], timing, kind]]
    result = run(store, config, Provider(mutate=response)); row = service.load_dataset(store,result["dataset_id"]).at("DEMO_01",DAY)
    assert row["suspended"] is (None if issue == "unknown" else False)
    assert row["opening_blocked"] is (issue in {"partial_open", "unknown"})


def test_new_stock_dividend_invalidates_previous_future_contract(tmp_path):
    store = Store(tmp_path); config = setup(store)
    def response(api, params, value):
        if api == "dividend":
            row = {"ts_code":"600001.SH","ann_date":"20261022","end_date":"20260630","ex_date":"20261023","stk_div":"0.2","div_proc":"实施"}
            value["data"]["items"] = [[row.get(key) for key in value["data"]["fields"]]]
    result = run(store,config,Provider(mutate=response)); row = service.load_dataset(store,result["dataset_id"]).at("DEMO_01",DAY)
    assert result["status"] == "partial" and "next_session" not in row
    assert any(g["code"] == "new_corporate_announcement_requires_review" for g in result["gaps"])


def test_missing_daily_with_explicit_halt_is_state_only_row(tmp_path):
    store = Store(tmp_path); config = setup(store)
    def response(api, params, value):
        if api == "daily":
            value["data"]["items"] = [r for r in value["data"]["items"] if r[1] != "20261021"]
        elif api == "suspend_d" and params["trade_date"] == "20261021":
            value["data"]["items"] = [["600001.SH","20261021",None,"S"]]
    result = run(store,config,Provider(mutate=response)); data = service.load_dataset(store,result["dataset_id"])
    assert result["status"] == "completed", result["gaps"]
    row = data.at("DEMO_01","2026-10-21")
    # Observed today, so it is visible in today's history only.
    assert row is None
    assert any(r["date"] == "2026-10-21" and r["suspended"] is True and "close" not in r for r in data.history("DEMO_01",DAY))


def test_provider_code_conflict_rejected(tmp_path):
    store = Store(tmp_path); config = setup(store)
    seed = service.load_dataset(store,config["definition"]["seed_dataset_id"]).data
    seed["securities"][0]["provider_code"]="600009.SH"
    value = {**config["definition"],"seed_dataset_id":service.save_dataset(store,seed)["id"]}
    with pytest.raises(ResearchBlocked,match="冲突"):
        ingestion.save_update_config(store,value)


def test_complete_refresh_to_formal_freeze_and_delayed_opening_fill(tmp_path):
    from lqw import v04_execution as execution
    from lqw.v04_inputs import input_manifest
    store = Store(tmp_path); config = setup(store)
    signal = run(store, config, Provider()); data = service.load_dataset(store,signal["dataset_id"])
    context = data.context(DAY,formal=True)
    strategy = service.templates()["momentum"]
    prices = service.signal_market(data,context,strategy,"2026-10-23")
    settings = {"model":"strict_b","cash_policy":"shrink_before_publish","commission_rate":"0.0001","minimum_commission":"5","slippage_bps":"0","max_positions":10,"max_buy_securities":5,"max_single_weight":"1"}
    account = execution.create_account(store,account_id="refresh-account",initial_cash="10000",execution_config=settings,strategy_family_id="fixture",mode="live",evidence="recorded")
    draft = execution.freeze_plan(account,signal_date=DAY,execute_date="2026-10-23",buys=[{"security_id":"DEMO_01","target_weight":"0.5","reason":"fixture","anchors":{"signal_low":"9","signal_close":"10","signal_adj_factor":"2"}}],sells=[],market_by_sid=prices,strategy_version="v1",exit_version="v1",input_manifest=input_manifest(context),mode="live")
    class Clock(execution._Runtime):
        def __init__(self,value): self.value=datetime.fromisoformat(value)
        def now(self): return self.value
    plan = execution.publish_plan(store,draft,business_event_id="refresh-freeze",_runtime=Clock(DAY+"T21:30:01+08:00"))
    assert plan["status"] == "effective" and plan["orders"][0]["quantity"] == 500
    later = datetime.fromisoformat("2026-10-23T20:00:00+08:00")
    with patch("lqw.store.utcnow",return_value=later.isoformat()):
        opened = ingestion.run_update(store,config["id"],"2026-10-23",purpose="opening",_client_factory=Provider().factory,_now=lambda:later)
    assert opened["status"] == "completed", opened["gaps"]
    opening = service.opening_market(service.load_dataset(store,opened["dataset_id"]),"2026-10-23",formal=False)
    result = execution.execute_open(store,"refresh-account","2026-10-23",opening,business_event_id="refresh-open",_runtime=Clock("2026-10-23T20:01:00+08:00"))
    assert len(result["fills"]) == 1, result
    assert result["fills"][0]["quantity"] == 500 and result["account"]["cash"] == "4994.95"
    assert result["real_time_execution_claimed"] is False


def test_crash_after_attempt_claim_keeps_consumed_budget_and_prior_original(tmp_path):
    store = Store(tmp_path); config = setup(store,budget=13)
    class Crash(Provider):
        def request(self,api,params,*,limit):
            if api == "daily": raise KeyboardInterrupt()
            return super().request(api,params,limit=limit)
    with pytest.raises(KeyboardInterrupt): run(store,config,Crash())
    assert len(store.documents("v04_update_attempt")) == 2
    assert len(store.documents("v04_update_receipt")) == 1
    recovered = run(store,config,Provider())
    assert recovered["status"] == "completed" and recovered["request_count"] == 13


@pytest.mark.parametrize("mutation", ["negative_circ_mv", "close_conflict", "bad_ohlc", "negative_factor"])
def test_bad_number_is_local_unknown_with_durable_run(tmp_path,mutation):
    store = Store(tmp_path); config = setup(store)
    def response(api,params,value):
        if api == "daily_basic" and mutation in {"negative_circ_mv","close_conflict"}:
            value["data"]["items"][0][3 if mutation=="negative_circ_mv" else 2] = "-2" if mutation=="negative_circ_mv" else "99"
        if api == "daily" and mutation == "bad_ohlc": value["data"]["items"][0][3] = "1"
        if api == "adj_factor" and mutation == "negative_factor": value["data"]["items"][0][2] = "-1"
    result = run(store,config,Provider(mutate=response))
    assert result["status"] == "partial" and result["dataset_id"] is not None
    assert result["formal_signal_eligible"] is False and result["gaps"]


def test_overlapping_execution_contracts_are_unknown(tmp_path):
    store = Store(tmp_path); config = setup(store)
    seed = service.load_dataset(store,config["definition"]["seed_dataset_id"]).data
    seed["refresh_contracts"]["DEMO_01"].append(deepcopy(seed["refresh_contracts"]["DEMO_01"][0]))
    config = ingestion.save_update_config(store,{**config["definition"],"seed_dataset_id":service.save_dataset(store,seed)["id"]})
    result=run(store,config,Provider())
    assert result["status"] == "partial" and any(g["code"] == "effective_rule_or_corporate_coverage_missing" for g in result["gaps"])


def test_prior_day_new_stock_dividend_remains_blocking_on_effective_day(tmp_path):
    store = Store(tmp_path); config = setup(store)
    def response(api,params,value):
        if api == "dividend" and params.get("ann_date") == "20261022":
            row={"ts_code":"600001.SH","ann_date":"20261022","end_date":"20260630","ex_date":"20261023","stk_div":"0.2","div_proc":"实施"}
            value["data"]["items"]=[[row.get(key) for key in value["data"]["fields"]]]
    provider=Provider(mutate=response)
    first=run(store,config,provider)
    later=datetime.fromisoformat("2026-10-23T20:00:00+08:00")
    with patch("lqw.store.utcnow",return_value=later.isoformat()):
        result=ingestion.run_update(store,config["id"],"2026-10-23",purpose="opening",_client_factory=provider.factory,_now=lambda:later)
    assert result["status"] == "partial"
    row=service.load_dataset(store,result["dataset_id"]).at("DEMO_01","2026-10-23")
    assert row["corporate_action_pending"] is True
    assert len([1 for api,params in provider.calls if api=="dividend" and params.get("ann_date")=="20261022"]) == 2


def test_all_source_responses_before_cutoff_but_conversion_finished_late_is_not_formal(tmp_path):
    store=Store(tmp_path); config=setup(store); provider=Provider()
    def clock():
        return datetime.fromisoformat(DAY+("T21:30:00.000001" if len(provider.calls)>=11 else "T21:29:59")+"+08:00")
    with patch("lqw.store.utcnow",return_value=DAY+"T21:30:00.000001+08:00"):
        result=ingestion.run_update(store,config["id"],DAY,_client_factory=provider.factory,_now=clock)
    assert result["formal_signal_eligible"] is False


def test_rejected_clock_rollback_receipt_is_portable_as_failure(tmp_path):
    store=Store(tmp_path / "source"); config=setup(store); count=0
    def clock():
        nonlocal count
        count+=1
        return datetime.fromisoformat(DAY+("T19:59:00" if count==3 else "T20:00:00")+"+08:00")
    with patch("lqw.store.utcnow",return_value=NOW.isoformat()):
        result=ingestion.run_update(store,config["id"],DAY,_client_factory=Provider().factory,_now=clock)
    assert result["status"] == "blocked"
    moved=import_workspace(export_workspace(store)["path"],tmp_path / "imported")
    receipt=Store(moved["path"]).documents("v04_update_receipt")[0]
    assert receipt["status"] == "clock_invalid" and receipt["accepted"] is False and receipt["raw_path"]


@pytest.mark.parametrize("broken", ["attempt", "manifest", "receipt"])
def test_update_graph_tampering_is_rejected_with_recomputed_outer_hash(tmp_path,broken):
    from test_v04_migration import rewrite_archive
    from lqw.migration import MigrationError
    store=Store(tmp_path / "source"); config=setup(store); run(store,config,Provider())
    archive=export_workspace(store)
    kind={"attempt":"v04_update_attempt","manifest":"v04_file_manifest","receipt":"v04_update_receipt"}[broken]
    def edit(db,members):
        db.execute("DELETE FROM documents WHERE id=(SELECT id FROM documents WHERE kind=? LIMIT 1)",(kind,))
    poisoned=rewrite_archive(archive["path"],tmp_path / (broken+".zip"),edit)
    with pytest.raises(MigrationError): import_workspace(poisoned,tmp_path / "rejected")
    assert len(store.documents("v04_update_attempt"))==12


def test_implementation_announcement_scan_creates_normalized_event_and_adjusted_future_units(tmp_path):
    store=Store(tmp_path); configuration=setup(store)
    def response(api,params,value):
        if api == "dividend" and params.get("imp_ann_date") == "20261022":
            row={"ts_code":"600001.SH","ann_date":"20260901","imp_ann_date":"20261022","end_date":"20260630",
                 "record_date":"20261022","ex_date":"20261023","pay_date":"20261023","div_listdate":"20261023",
                 "cash_div_tax":"0.2","stk_div":"0.5","stk_co_rate":"0.5","stk_bo_rate":"0","div_proc":"实施"}
            value["data"]["items"]=[[row.get(key) for key in value["data"]["fields"]]]
    result=run(store,configuration,Provider(mutate=response))
    assert result["status"] == "completed", result["gaps"]
    data=service.load_dataset(store,result["dataset_id"])
    event=data.data["corporate_actions"][0]
    assert event["bonus_ratio"]=="0.5" and event["cash_gross_per_share"]=="0.2"
    assert event["taxable_stock_per_share"] is None
    terms=data.at("DEMO_01",DAY)["next_session"]
    assert Decimal(terms["reference_price"]) == Decimal("6.53")
    assert terms["corporate_action_revisions"] == [event["revision_id"]]
    assert terms["corporate_quantity_factor"] == "1.5"
    assert data.data["corporate_scan_coverage"]["complete"] is True


def test_nonempty_response_without_requested_day_can_be_retried(tmp_path):
    store = Store(tmp_path); config = setup(store, budget=30)
    delayed = {'value': True}
    def omit_today(api, params, value):
        if api == 'daily' and delayed['value']:
            fields = value['data']['fields']; date_index = fields.index('trade_date')
            value['data']['items'] = [row for row in value['data']['items'] if row[date_index] != DAY.replace('-', '')]
    provider = Provider(mutate=omit_today)
    first = run(store, config, provider)
    assert first['status'] == 'partial'
    assert any(r['request']['api'] == 'daily' and not r['reusable'] and r['rows'] for r in store.iter_documents('v04_update_receipt'))
    delayed['value'] = False
    second = run(store, config, provider, clock=NOW + timedelta(minutes=5))
    assert second['status'] == 'completed', second['gaps']
    assert len([call for call in provider.calls if call[0] == 'daily']) == 2
    assert store.get_document(first['id'])['status'] == 'partial'
