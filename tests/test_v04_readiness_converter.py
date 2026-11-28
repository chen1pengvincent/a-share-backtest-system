"""Adversarial facts for the offline original-to-partition conversion."""
import importlib.util
import io
import json
from decimal import Decimal
from copy import deepcopy
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from lqw.v04_inputs import Dataset, input_manifest, availability_time
from lqw.v04_partitioned import write_partitioned, open_partitioned

SPEC = importlib.util.spec_from_file_location("readiness_converter", Path(__file__).parents[1] / "scripts/v04_readiness_build_dataset.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def original(tmp_path, api, params, rows, fields=None):
    fields = fields or list(rows[0]) if rows else fields or ["ts_code", "trade_date"]
    n = len(list(tmp_path.glob("body-*")))
    body = tmp_path / f"body-{n}.bin"
    body.write_text(canonical({"request_id":str(n), "code":0,
        "data":{"fields":fields,"items":[[row.get(k) for k in fields] for row in rows]}}))
    receipt = tmp_path / f"receipt-{n}.json"
    receipt.write_text(canonical({"api":api,"params":params,"body_sha256":MODULE.sha(body)}))
    return {"id":MODULE.sha(receipt),"api":api,"params":params,"body_path":str(body),"body_sha256":MODULE.sha(body),
        "receipt_path":str(receipt),"receipt_sha256":MODULE.sha(receipt),"accepted":True,"selected_for_availability":True,
        "captured_at":"2026-10-10T12:00:00+00:00","row_count":len(rows),"at_limit":False,"wire_has_more":False,
        "availability_disposition":"selected_complete_request"}


def test_raw_pagination_cannot_be_overridden_by_complete_index_label(tmp_path):
    source = original(tmp_path, "daily", {"trade_date":"20230103"},
        [{"ts_code":"000001.SZ", "trade_date":"20230103", "close":"10"}])
    body = Path(source["body_path"])
    wire = json.loads(body.read_text()); wire["data"]["has_more"] = True
    body.write_text(canonical(wire)); source["body_sha256"] = MODULE.sha(body)
    receipt = Path(source["receipt_path"])
    receipt_value = json.loads(receipt.read_text()); receipt_value["body_sha256"] = source["body_sha256"]
    receipt.write_text(canonical(receipt_value)); source["receipt_sha256"] = MODULE.sha(receipt)
    index = tmp_path / "index.json"; index.write_text(canonical([source]))
    originals = MODULE.Originals([index])
    assert source["at_limit"] is False and source["wire_has_more"] is False
    with pytest.raises(ResearchBlocked) as error:
        originals.read(originals.sources[0])
    assert error.value.code == "readiness_response_incomplete"


def fixture(tmp_path, *, missing=()):
    code, on = "000001.SZ", "20230103"
    rows = {
        "daily":[{"ts_code":code,"trade_date":on,"open":10,"high":11,"low":9,"close":10,"vol":25,"amount":30}],
        "adj_factor":[{"ts_code":code,"trade_date":on,"adj_factor":2}],
        "daily_basic":[{"ts_code":code,"trade_date":on,"circ_mv":400}],
        "stk_limit":[{"ts_code":code,"trade_date":on,"pre_close":10,"up_limit":11,"down_limit":9}],
        "stock_st":[],"suspend_d":[],"dividend":[],
        "namechange":[{"ts_code":code,"name":"历史普通A股","start_date":"19910403","end_date":None,"ann_date":"19910402","change_reason":"其他"}],
    }
    index = [original(tmp_path,api,{"ts_code":code} if api in {"dividend","namechange"} else {"trade_date":on},value)
             for api,value in rows.items() if api not in missing]
    path = tmp_path / "index.json"; path.write_text(canonical(index))
    originals = MODULE.Originals([path])
    security = {"security_id":"stable-SZ-1","code":code,"market":"SZSE","board":"SZ_MAIN",
        "list_date":"1991-04-03","membership_status":"known","source_refs":["independent-qualification"]}
    rules = MODULE.compile_rules([{"id":"test-normal","board":"SZ_MAIN","effective_from":"2020-01-01","effective_to":"2024-12-31",
              "announced_date":"2019-12-01","price_limit_ratio":"0.10","initial_unrestricted_sessions":0,
              "cost_evidence":"test_original",
              "st_ratio":"0.05","delisting_ratio":"0.10","clauses":{"verified":"test fixture"},
              "rule":{"price_tick":"0.01","buy_min":100,"buy_step":100,"sell_step":100,
              "t_plus":1,"stamp_tax_sell":"0.001","transfer_fee":"0.00001","sell_odd_lot":True},"source_refs":["rule-original"]}],
              {"rule-original":{"sha256":"a"*64,"acquired_at":"2026-10-10T12:00:00+00:00","validated_at":"2026-10-10T12:00:00+00:00"}})
    return originals, security, rules, index


def rows(originals, security, rules):
    converter = MODULE.Converter(originals,[security],["2023-01-03","2023-01-04"],rules=rules,
                                 rule_calendar=["2022-12-23","2022-12-26","2022-12-27","2022-12-28","2022-12-29","2022-12-30","2023-01-03","2023-01-04"])
    gaps = io.StringIO()
    values = list(converter.rows(gaps))
    return values, [json.loads(line) for line in gaps.getvalue().splitlines()], converter


def test_units_exact_sources_and_future_execution_prices_are_not_read(tmp_path):
    originals, security, rules, _ = fixture(tmp_path)
    values, gaps, _ = rows(originals,security,rules)
    first = values[0]
    assert first["volume"] == "2500" and first["amount"] == "30000"
    assert first["circ_mv"] == "400" and first["circ_mv_unit"] == "wan_yuan"
    assert Decimal(first["next_session"]["reference_price"]) == Decimal("10.00")
    assert Decimal(first["next_session"]["upper_price"]) == Decimal("11.00")
    assert first["next_session"]["corporate_action_revisions"] == []
    assert first["next_session"]["planning_basis"] == "decision_time_rule_projection"
    assert "board" not in first["rule"] and "price_limit_ratio" not in first["rule"]
    assert "clauses" not in first["rule_evidence"]
    assert first["st"] is False and first["suspended"] is False and first["delisting"] is False
    assert first["published_at"] is None
    assert first["acquired_at"].startswith("2026-")
    assert values[1]["close"] is None  # no fabricated E observation
    assert {s["api"] for s in originals.sources if s["body_sha256"] in first["field_source_refs"]["circ_mv"]} == {"daily_basic"}


def test_missing_requests_stay_unknown_and_prevent_next_session_terms(tmp_path):
    originals, security, rules, _ = fixture(tmp_path,missing={"dividend","daily_basic","stock_st"})
    values, gaps, _ = rows(originals,security,rules)
    assert values[0]["circ_mv"] is None and values[0]["st"] is None
    assert "next_session" not in values[0]
    assert gaps[0]["issues"]["corporate_action"] == "complete_event_request_missing"
    assert gaps[0]["issues"]["st"] == "complete_request_missing"


def test_conflicting_complete_empty_and_positive_state_are_unknown(tmp_path):
    originals, security, rules, index = fixture(tmp_path)
    index.append(original(tmp_path,"stock_st",{"trade_date":"20230103"},
        [{"ts_code":"000001.SZ","trade_date":"20230103","type":"ST"}]))
    path = tmp_path / "conflict.json"; path.write_text(canonical(index))
    values, gaps, _ = rows(MODULE.Originals([path]),security,rules)
    assert values[0]["st"] is None
    assert gaps[0]["issues"]["st"] == "state_originals_conflict_or_interval_unresolved"


def test_numeric_representation_is_equal_but_value_revision_is_not_overwritten(tmp_path):
    originals, _, _, index = fixture(tmp_path)
    a, b = index[0], index[1]
    assert MODULE.consistent([({"v":1},a),({"v":1.0},b)],"v")[2] is None
    value, refs, issue = MODULE.consistent([({"v":1},a),({"v":2},b)],"v")
    assert value is None and set(refs) == {a["body_sha256"],b["body_sha256"]}
    assert issue == "original_values_conflict"


def test_alias_boundary_is_exclusive_and_annual_membership_does_not_grant_daily_eligibility(tmp_path):
    security = {"code":"302132.SZ","provider_addresses":[
        {"code":"300114.SZ","start":"2010-08-27","end":"2025-02-17"},
        {"code":"302132.SZ","start":"2025-02-17","end":None}]}
    assert MODULE.Converter.address(security,"2023-06-30") == "300114.SZ"
    assert MODULE.Converter.address(security,"2025-02-17") == "302132.SZ"
    addresses = {"000001.SZ":{"security_id":"S1","venue":"SZSE","provider_listing_interval":{"start":"1991-04-03"}}}
    assert MODULE.security_metadata(addresses)[0]["membership_status"] == "unknown"
    with pytest.raises(ResearchBlocked,match="资格升级"):
        MODULE.security_metadata(addresses,{"S1":{"membership_status":"known"}})


def test_independent_pre_window_candidate_is_retained_without_fabricated_prices(tmp_path):
    originals, security, rules, _ = fixture(tmp_path)
    addresses = {"000001.SZ":{"security_id":security["security_id"],"venue":"SZSE"}}
    window={"start":"2012-01-01","end_exclusive":"2026-10-10"}
    review={"reviewed_window":window,"securities":[
        {**security,"provider_addresses":[{"code":"000001.SZ","start":"1991-04-03","end":None}]},
        {"security_id":"old-predecessor","historical_provider_code":"T600018.SH","market":"SSE",
         "provider_addresses":[],"list_date":None,"delist_date":None,"source_refs":["official-old"],
         "membership_intervals":[{**window,"status":"excluded","source_refs":["official-old"]}]}]}
    metadata=MODULE.security_metadata(addresses,review)
    assert {s["security_id"]for s in metadata}=={security["security_id"],"old-predecessor"}
    converter=MODULE.Converter(originals,metadata,["2023-01-03","2023-01-04"],rules=rules)
    assert {r["security_id"]for r in converter.rows(io.StringIO())}=={security["security_id"]}


def test_field_origins_are_compacted_but_all_consumed_originals_enter_input_manifest(tmp_path):
    originals, security, rules, _ = fixture(tmp_path)
    values, _, _ = rows(originals,security,rules)
    manifest = [{**MODULE.source_proof(s),"body_sha256":s["body_sha256"]} for s in originals.sources]
    manifest.append({"id":"a"*64,"body_sha256":"a"*64,"acquired_at":"2026-10-10T12:00:00+00:00","validated_at":"2026-10-10T12:00:00+00:00"})
    raw = {"evidence_kind":"latest_series","calendar":["2023-01-03","2023-01-04"],"securities":[security],"bars":values,
           "source_manifest":manifest,"field_source_refs_contract":"v04-latest-field-origins-1"}
    memory = Dataset(raw)
    path = tmp_path / "partition.sqlite"
    saved = write_partitioned(path,raw,iter(memory.data["bars"]))
    disk = open_partitioned(path,expected_identity=memory.identity,expected_sha256=saved["file_sha256"])
    context = memory.context("2023-01-03")
    assert disk.context("2023-01-03") == context
    assert "field_source_refs" not in context["history"][security["security_id"]][0]
    used = {s["id"] for s in input_manifest(context)["sources"]}
    for api in ("daily","adj_factor","daily_basic","stock_st","suspend_d","stk_limit","namechange"):
        assert {s["body_sha256"] for s in originals.sources if s["api"]==api} <= used
    with pytest.raises(ResearchBlocked,match="不能冒充"):
        disk.context("2023-01-03",formal=True)
    changed = deepcopy(raw)
    changed["source_manifest"] = []
    with pytest.raises(ResearchBlocked,match="不在冻结来源"):
        Dataset(changed)
    changed = deepcopy(raw); changed["evidence_kind"]="recorded"
    with pytest.raises(ResearchBlocked,match="不能替代正式"):
        Dataset(changed)
    disk.close()


def test_rule_change_announced_after_signal_does_not_change_plan(tmp_path):
    originals, security, rules, _ = fixture(tmp_path)
    before = deepcopy(rules["entries"][0]); before["effective_to"] = "2023-08-27"
    after = deepcopy(before); after.update(effective_from="2023-08-28",effective_to="2024-12-31",announced_date="2023-08-27")
    after["rule"]["stamp_tax_sell"] = "0.0005"
    rules = MODULE.compile_rules([before,after],rules["sources"])
    calendar = ["2023-08-17","2023-08-18","2023-08-21","2023-08-22","2023-08-23","2023-08-24","2023-08-25","2023-08-28"]
    converter = MODULE.Converter(originals,[security],calendar,rules=rules)
    planned = converter.next_rule(security,"2023-08-25","2023-08-28",False,False)
    actual = converter.rule(security,"2023-08-28",False,False)
    assert planned["rule"]["stamp_tax_sell"] == "0.001"
    assert actual["rule"]["stamp_tax_sell"] == "0.0005"
    assert planned["planning_basis"] == "decision_time_rule_projection"


def test_frozen_catalog_keeps_identity_and_rejects_changed_terms(tmp_path):
    _, _, rules, _ = fixture(tmp_path)
    assert MODULE.frozen_rule_catalog(json.loads(canonical(rules)))["id"] == rules["id"]
    changed = deepcopy(rules); changed["entries"][0]["rule"]["stamp_tax_sell"] = "0.0005"
    with pytest.raises(ResearchBlocked,match="身份"):
        MODULE.frozen_rule_catalog(changed)


def test_mature_rule_cache_cannot_grant_ipo_first_day_or_unknown_risk(tmp_path):
    originals, security, rules, _ = fixture(tmp_path)
    calendar = ["2022-12-23","2022-12-26","2022-12-27","2022-12-28","2022-12-29","2022-12-30","2023-01-03","2023-01-04"]
    converter = MODULE.Converter(originals,[security],calendar,rules=rules)
    assert converter.rule(security,"2023-01-03",False,False)["status"] == "known"
    ipo = dict(security,list_date="2023-01-03")
    assert converter.rule(ipo,"2023-01-03",False,False)["status"] == "unknown"
    assert converter.rule(security,"2023-01-03",None,False)["status"] == "unknown"


def test_old_unfinished_entitlement_is_not_assumed_paid(tmp_path):
    originals, security, rules, _ = fixture(tmp_path)
    converter = MODULE.Converter(originals,[security],["2023-01-03","2023-01-04"],rules=rules)
    complete = {"record_date":"2022-01-03","ex_date":"2022-01-04","pay_date":"2022-01-04",
                "cash_gross_per_share":"1","bonus_ratio":"0"}
    assert not converter.affects_window(complete)
    assert converter.affects_window(dict(complete,pay_date=None))
    assert converter.affects_window({"code":"corporate_terms_unknown","dates":{"record_date":"20220103","ex_date":"20220104"}})
    assert not converter.affects_window({"code":"corporate_terms_unknown","dates":{"record_date":"20240103","ex_date":"20240104"}})
    converter.action_issues[security["security_id"]].append({"code":"corporate_terms_unknown",
        "dates":{"record_date":"20220103","ex_date":"20220104"}})
    assert not converter.event_problem(security["security_id"], "2023-01-03", "2023-01-04")
    assert converter.event_problem(security["security_id"], "2022-01-04", "2022-01-04")


def test_preflight_writes_only_small_report_not_dataset_or_original_copies(tmp_path):
    _, security, _, index = fixture(tmp_path)
    index.append(original(tmp_path,"trade_cal",{"start_date":"20230103","end_date":"20230104"},
        [{"exchange":market,"cal_date":on,"is_open":1} for market in ("SSE","SZSE") for on in ("20230103","20230104")]))
    source=tmp_path/"preflight-index.json";source.write_text(canonical(index))
    addresses=tmp_path/"addresses.json";addresses.write_text(canonical({security["code"]:{
        "security_id":security["security_id"],"venue":"SZSE","provider_listing_interval":{"start":security["list_date"]}}}))
    workspace=tmp_path/"workspace";output=tmp_path/"preflight-report"
    result=MODULE.main(["--source-index",str(source),"--address-map",str(addresses),"--start","2023-01-03",
        "--end","2023-01-04","--workspace",str(workspace),"--output",str(output),"--preflight-only"])
    assert result["preflight_only"] and result["status"]=="within_limit"
    assert sorted(p.name for p in output.iterdir())==["metadata-preflight.json"]
    assert not (workspace/"v04-originals").exists() and not (workspace/"v04-inputs").exists()
    assert not list(MODULE.Store(workspace).iter_documents("v04_dataset"))
    assert not list(MODULE.Store(workspace).iter_documents("v04_independent_evidence"))


def test_tampered_raw_body_stops_before_interpretation(tmp_path):
    originals, _, _, _ = fixture(tmp_path)
    Path(originals.sources[0]["body_path"]).write_text("{}")
    with pytest.raises(ResearchBlocked,match="摘要不一致"):
        originals.read(originals.sources[0])


def test_membership_interval_is_right_open_and_does_not_grant_warmup_year(tmp_path):
    originals, security, rules, _=fixture(tmp_path)
    security["membership_status"]="unknown"
    security["membership_intervals"]=[
        {"start":"2023-01-01","end_exclusive":"2023-01-04","status":"known","source_refs":["official-annual-and-boundaries"]},
        {"start":"2023-01-04","end_exclusive":"2024-01-01","status":"excluded","source_refs":["official-removal"]}]
    raw={"evidence_kind":"latest_series","calendar":["2022-12-30","2023-01-03","2023-01-04"],"securities":[security],"bars":[]}
    data=Dataset(raw)
    assert data.membership(security["security_id"],"2022-12-30")["status"]=="unknown"
    assert data.membership(security["security_id"],"2023-01-03")["status"]=="included"
    assert data.membership(security["security_id"],"2023-01-04")["status"]=="excluded"
    assert data.context("2022-12-30")["security_metadata"][security["security_id"]]["membership_status"]=="unknown"
    changed=deepcopy(raw);changed["securities"][0]["membership_intervals"][1]["start"]="2023-01-03"
    with pytest.raises(ResearchBlocked,match="不重叠"):
        Dataset(changed)


def test_uploaded_original_bound_cannot_be_backdated_or_claim_first_publication():
    proof={"source_ref":"pdf-sha","published_at":None,"publication_time_status":"unknown",
        "acquired_at":"2026-10-24T10:00:00+08:00","validated_at":"2026-10-24T10:00:01+08:00",
        "availability_evidence":{"kind":"observed_original_upload","source_ref":"pdf-sha",
            "available_no_later_than":"2026-10-24T10:00:00+08:00"}}
    assert availability_time(proof,source_ref="pdf-sha").year==2026
    changed=deepcopy(proof);changed["availability_evidence"]["available_no_later_than"]="2023-01-01T00:00:00+08:00"
    with pytest.raises(ResearchBlocked,match="不能向前回填"):
        availability_time(changed,source_ref="pdf-sha")
    changed=deepcopy(proof);changed["validated_at"]="2026-10-24T09:59:59+08:00"
    with pytest.raises(ResearchBlocked,match="不能早于"):
        availability_time(changed,source_ref="pdf-sha")


def test_rule_date_reconstruction_is_not_same_day_or_recorded_availability():
    raw={"evidence_kind":"latest_series","calendar":["2023-02-17","2023-02-20"],
         "securities":[{"security_id":"S","market":"SZSE","list_date":"1991-01-01","membership_status":"known"}],
         "bars":[{"security_id":"S","date":"2023-02-17","close":"10","source_ref":"price-original",
             "published_at":"2023-02-17T16:00:00+08:00","acquired_at":"2023-02-17T16:01:00+08:00","validated_at":"2023-02-17T16:02:00+08:00",
             "rule":{"identity":"reviewed-rule"},"rule_evidence":{"purpose":"historical_reconstruction","source_refs":["rule-pdf"],
             "known_at":None,"acquired_at":"2026-10-24T10:00:00+08:00","validated_at":"2026-10-24T10:00:01+08:00",
             "historical_availability":{"kind":"official_rule_date_reconstruction","announced_no_later_than_date":"2023-02-17","contemporaneous_capture":False}}}]}
    data=Dataset(raw)
    assert data.history("S","2023-02-17")[0]["rule"] is None
    assert data.history("S","2023-02-20")[0]["rule"]["identity"]=="reviewed-rule"
    recorded=deepcopy(raw);recorded["evidence_kind"]="recorded"
    assert Dataset(recorded).history("S","2023-02-20",formal=True)[0]["rule"] is None


def test_validation_time_is_observed_after_response_read_not_index_loading(tmp_path,monkeypatch):
    item=original(tmp_path,'dividend',{'ts_code':'000001.SZ'},[])
    item['captured_at']='2026-10-24T05:50:01+00:00'
    path=tmp_path/'concurrent-index.json';path.write_text(canonical([item]))
    times=iter(['2026-10-24T05:50:00+00:00','2026-10-24T05:50:02+00:00'])
    monkeypatch.setattr(MODULE,'utcnow',lambda:next(times))
    originals=MODULE.Originals([path])
    source=originals.sources[0]
    assert source['validated_at'] is None
    originals.read(source)
    assert source['validated_at']=='2026-10-24T05:50:02+00:00'
    assert availability_time(MODULE.source_proof(source))


def test_cached_body_still_checks_each_receipt_and_declared_row_count(tmp_path):
    first=original(tmp_path,'dividend',{'ts_code':'000001.SZ'},[])
    second=deepcopy(first);second['params']={'ts_code':'000002.SZ'}
    receipt=tmp_path/'other-receipt.json';receipt.write_text('{}')
    second.update(receipt_path=str(receipt),receipt_sha256=MODULE.sha(receipt))
    path=tmp_path/'shared-body-index.json';path.write_text(canonical([first,second]))
    originals=MODULE.Originals([path]);originals.read(originals.sources[0])
    receipt.write_text('{"tampered":true}')
    with pytest.raises(ResearchBlocked,match='回执摘要'):
        originals.read(originals.sources[1])
    receipt.write_text('{}')
    originals.sources[1]['row_count']=1
    with pytest.raises(ResearchBlocked,match='行数'):
        originals.read(originals.sources[1])


def test_warmup_observations_do_not_expand_research_dates(tmp_path):
    _, security, _, index = fixture(tmp_path)
    index.append(original(tmp_path,'trade_cal',{'start_date':'20230103','end_date':'20230104'},
        [{'exchange':market,'cal_date':on,'is_open':1} for market in ('SSE','SZSE') for on in ('20230103','20230104')]))
    source=tmp_path/'warmup-index.json';source.write_text(canonical(index))
    addresses=tmp_path/'warmup-addresses.json';addresses.write_text(canonical({security['code']:{
        'security_id':security['security_id'],'venue':'SZSE','provider_listing_interval':{'start':security['list_date']}}}))
    workspace=tmp_path/'warmup-workspace'
    result=MODULE.main(['--source-index',str(source),'--address-map',str(addresses),'--start','2023-01-04',
        '--warmup-start','2023-01-03','--end','2023-01-04','--workspace',str(workspace),
        '--output',str(tmp_path/'warmup-output'),'--max-file-bytes','1000000'])
    assert result['metadata_preflight']['research_range']==['2023-01-04','2023-01-04']
    assert result['metadata_preflight']['history_range']==['2023-01-03','2023-01-04']
    assert result['metadata_preflight']['warmup_calendar_days']==1
    from lqw.v04_service import load_dataset
    data=load_dataset(MODULE.Store(workspace),result['dataset']['id'])
    assert data.calendar==['2023-01-03','2023-01-04']
    assert data.data['calendar_coverage']['start_date']=='2023-01-03'
    assert data.data['research_calendar_coverage']['start_date']=='2023-01-04'
    assert data.at(security['security_id'],'2023-01-03')['close']=='10'
    assert data.membership(security['security_id'],'2023-01-03')['status']=='unknown'
    data.close()


def test_retiring_period_uses_explicit_original_start_and_does_not_restart_on_rename(tmp_path):
    originals,security,rules,_=fixture(tmp_path)
    rules['entries'][0]['delisting_first_unrestricted']=True
    converter=MODULE.Converter(originals,[security],['2023-01-03','2023-01-04'],rules=rules,
        rule_calendar=['2022-12-23','2022-12-26','2022-12-27','2022-12-28','2022-12-29','2022-12-30','2023-01-03','2023-01-04'])
    source=originals.by_api['namechange'][0]
    converter.names[security['security_id']]=[
        ({'name':'某某退','ann_date':'20221220','start_date':'20221230','end_date':'20221230','change_reason':'退市整理期'},source),
        ({'name':'退市某某','ann_date':'20221220','start_date':'20230103','end_date':None,'change_reason':'更名'},source)]
    state=converter.rule_state(security,False,True,'2023-01-03')
    assert state['delisting_start_date']=='2022-12-30'
    assert state['delisting_interval']['source_refs']==[source['body_sha256']]
    first=converter.rule(security,'2022-12-30',False,True)
    assert first['status']=='known_unrestricted'
    later=converter.rule(security,'2023-01-03',False,True)
    assert later['status']=='known'
    assert later['rule_evidence']['delisting_interval']['start_date']=='2022-12-30'
    assert source['body_sha256'] in later['rule_evidence']['source_refs']
    assert converter.next_rule(security,'2023-01-03','2023-01-04',False,True)['status']=='known'
    # Merely containing the glyph does not prove the special period's start.
    converter.names[security['security_id']][0][0]['change_reason']='其他'
    assert 'delisting_start_date' not in converter.rule_state(security,False,True,'2023-01-03')
    assert converter.rule(security,'2023-01-03',False,True)['status']=='unknown'


def test_retiring_period_does_not_bridge_an_unobserved_exchange_session_or_conflicting_normal_name(tmp_path):
    originals,security,rules,_=fixture(tmp_path)
    converter=MODULE.Converter(originals,[security],['2023-01-03','2023-01-04'],rules=rules,
        rule_calendar=['2022-12-29','2022-12-30','2023-01-03','2023-01-04'])
    source=originals.by_api['namechange'][0];sid=security['security_id']
    converter.names[sid]=[
        ({'name':'某某退','ann_date':'20221220','start_date':'20221229','end_date':'20221229','change_reason':'退市整理期'},source),
        ({'name':'某某退','ann_date':'20221220','start_date':'20230103','end_date':None,'change_reason':'更名'},source)]
    assert converter.delisting_period(sid,'2023-01-03') is None
    converter.names[sid][0][0]['end_date']='20221230'
    assert converter.delisting_period(sid,'2023-01-03')['start_date']=='2022-12-29'
    converter.names[sid].append(({'name':'普通股票','ann_date':'20221220','start_date':'20221230','end_date':'20221230','change_reason':'其他'},source))
    assert converter.delisting_period(sid,'2023-01-03') is None
