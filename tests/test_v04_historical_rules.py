from copy import deepcopy
from datetime import date,timedelta
from pathlib import Path
import pytest
from lqw.contracts import ResearchBlocked
from lqw import v04_historical_rules as rules

@pytest.fixture(scope="module")
def catalog():
    archive = Path(__file__).resolve().parents[1] / "evidence/v04-readiness/official-rule-review"
    if not archive.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/official-rule-review")
    return rules.load_reviewed_catalog()

def calendar(first,last):
    start,end=date.fromisoformat(first),date.fromisoformat(last)
    return [(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1) if (start+timedelta(days=i)).weekday()<5]

def security(board,listed="2010-01-01",**other):
    return {"security_id":"fixture", "board":board,"market":rules.BOARDS[board],"list_date":listed,**other}

def resolve(catalog,board,day,*,listed="2010-01-01",state=None,**extra):
    return rules.resolve_rule(catalog,security(board,listed),day,calendar("2011-12-01","2026-12-31"),state=state or {"st":False,"delisting":False},**extra)

@pytest.mark.parametrize("board",["SH_MAIN","SZ_MAIN","CHINEXT","STAR"])
def test_ipo_counts_own_exchange_sessions_and_unlimited_is_not_invented_cap(catalog,board):
    dates=calendar("2023-09-01","2023-09-30")
    stock=security(board,"2023-09-11")
    first=rules.resolve_rule(catalog,stock,"2023-09-11",dates,state={"st":False,"delisting":False})
    fifth=rules.resolve_rule(catalog,stock,"2023-09-15",dates,state={"st":False,"delisting":False})
    sixth=rules.resolve_rule(catalog,stock,"2023-09-18",dates,state={"st":False,"delisting":False})
    assert first["status"]==fifth["status"]=="known_unrestricted"
    assert first["price_limits"]["up_ratio"] is None and not first["price_limits"]["limited"]
    assert sixth["status"]=="known" and sixth["listing_exchange_session"]==6


def test_star_per_share_above_200_and_chinext_300k_limit_are_not_mainboard_defaults(catalog):
    star=resolve(catalog,"STAR","2023-09-18")
    chi=resolve(catalog,"CHINEXT","2023-09-18")
    main=resolve(catalog,"SZ_MAIN","2023-09-18")
    assert (star["rule"]["buy_min"],star["rule"]["buy_step"],star["rule"]["sell_min"],star["rule"]["max_order_quantity"]) == (200,1,200,100000)
    assert chi["rule"]["max_order_quantity"]==300000 and main["rule"]["max_order_quantity"]==1000000
    assert chi["price_limits"]["up_ratio"]=="0.20"


def test_st_2026_transition_and_historical_fee_boundaries(catalog):
    before=resolve(catalog,"SZ_MAIN","2026-07-03",state={"st":True,"delisting":False})
    after=resolve(catalog,"SZ_MAIN","2026-07-06",state={"st":True,"delisting":False})
    assert before["price_limits"]["up_ratio"]=="0.05" and after["price_limits"]["up_ratio"]=="0.10"
    old=resolve(catalog,"STAR","2023-08-25");new=resolve(catalog,"STAR","2023-08-28")
    assert old["rule"]["stamp_tax_sell"]=="0.001" and new["rule"]["stamp_tax_sell"]=="0.0005"
    old=resolve(catalog,"CHINEXT","2022-04-28");new=resolve(catalog,"CHINEXT","2022-04-29")
    assert old["rule"]["transfer_fee"]=="0.00002" and new["rule"]["transfer_fee"]=="0.00001"


@pytest.mark.parametrize("day,inclusive,floor", [
    ("2012-12-28",None,False),("2013-01-04",False,False),
    ("2015-02-02",False,False),("2017-07-03",False,False),
    ("2018-08-20",False,False),("2020-06-11",False,False),
    ("2020-06-15",True,True),("2021-01-04",True,True),
    ("2023-04-07",True,True),
])
def test_sse_risk_chain_uses_dated_low_price_terms(catalog,day,inclusive,floor):
    result=resolve(catalog,"SH_MAIN",day,state={"st":True,"delisting":False})
    assert result["status"]=="known" and result["price_limits"]["up_ratio"]=="0.05"
    policy=result["price_limits"].get("low_price_policy")
    if inclusive is None:
        assert policy is None
        assert result["rule_evidence"]["risk_rule"]["source_refs"]==[catalog["sources"]["sse2006"]["sha256"]]
    else:
        assert policy["threshold"]=="0.1" and policy["inclusive"] is inclusive
        assert ("minimum_price" in policy) is floor


def test_risk_only_announcement_does_not_block_normal_stock(catalog):
    normal=resolve(catalog,"SH_MAIN","2020-06-12")
    risk=resolve(catalog,"SH_MAIN","2020-06-12",state={"st":True,"delisting":False})
    assert normal["status"]=="known" and "risk_rule" not in normal["rule_evidence"]
    assert risk["gaps"][0]["code"]=="rule_announcement_date_precision"


def test_unannounced_risk_change_does_not_enter_planned_terms(catalog):
    dates=calendar("2020-05-01","2020-06-30");stock=security("SH_MAIN")
    kwargs={"state":{"st":True,"delisting":False}}
    planned=rules.resolve_next_session_rule(catalog,stock,"2020-06-11","2020-06-12",dates,**kwargs)
    assert planned["status"]=="known" and planned["price_limits"]["low_price_policy"]["inclusive"] is False
    visible=[deepcopy(item) for item in catalog["risk_rules"] if item["announced_date"]<"2020-06-11"]
    for item in visible:item.pop("id")
    visible[-1]["effective_to"]="9999-12-31"
    prior=rules.compile_rules(catalog["entries"],catalog["sources"],risk_rules=visible)
    assert rules.resolve_next_session_rule(prior,stock,"2020-06-11","2020-06-12",dates,**kwargs)==planned
    after=rules.resolve_rule(catalog,stock,"2020-06-15",dates,**kwargs)
    assert after["price_limits"]["low_price_policy"]["inclusive"] is True


def test_2021_delisting_first_session_cannot_ignore_transition_exceptions(catalog):
    result=resolve(catalog,"SH_MAIN","2021-06-01",state={"st":False,"delisting":True,"delisting_start_date":"2021-06-01"})
    assert result["gaps"][0]["code"]=="delisting_transition_rule_not_reviewed"


def test_missing_required_risk_directory_does_not_borrow_default_delisting_ratio(catalog):
    incomplete=rules.compile_rules(catalog["entries"],catalog["sources"])
    result=resolve(incomplete,"SH_MAIN","2021-06-02",state={"st":False,"delisting":True,"delisting_start_date":"2021-06-01"})
    assert result["gaps"][0]["code"]=="risk_rule_not_reviewed"


def test_each_reviewed_delisting_episode_keeps_its_own_first_session_terms(catalog):
    dates=calendar("2020-12-01","2023-04-10")
    counts={True:0,False:0}
    for entry in catalog["delisting_rules"]:
        counts[entry["first_session_unrestricted"]]+=1
        stock=security("SH_MAIN",security_id=entry["security_id"],provider_code=entry["provider_code"])
        first=entry["delisting_start_date"];following=dates[dates.index(first)+1]
        state={"st":False,"delisting":True,"delisting_start_date":first}
        one=rules.resolve_rule(catalog,stock,first,dates,state=state)
        later=rules.resolve_rule(catalog,stock,following,dates,state=state)
        assert one["status"]==("known_unrestricted" if entry["first_session_unrestricted"] else "known")
        assert one["price_limits"]["up_ratio"]==entry["first_session_ratio"]
        assert later["status"]=="known" and later["price_limits"]["up_ratio"]=="0.10"
        assert later["price_limits"]["low_price_policy"]==entry["low_price_policy"]
        assert later["rule_evidence"]["delisting_rule"]["id"]==entry["id"]
    assert counts=={True:18,False:6}


def test_delisting_episode_cannot_be_borrowed_by_another_identity_or_start(catalog):
    entry=next(item for item in catalog["delisting_rules"] if item["first_session_unrestricted"])
    dates=calendar("2021-01-01","2023-04-10")
    stock=security("SH_MAIN",security_id="other",provider_code=entry["provider_code"])
    result=rules.resolve_rule(catalog,stock,entry["delisting_start_date"],dates,
        state={"st":False,"delisting":True,"delisting_start_date":entry["delisting_start_date"]})
    assert result["gaps"][0]["code"]=="delisting_transition_rule_not_reviewed"


def test_transition_exceptions_require_specific_consolidation_period(catalog):
    stock=security("CHINEXT",provider_code="300216.SZ")
    days=calendar("2020-08-01","2020-09-30")
    old=rules.resolve_rule(catalog,stock,"2020-08-25",days,state={"st":False,"delisting":True,"delisting_start_date":"2020-08-01"})
    later=rules.resolve_rule(catalog,stock,"2020-08-25",days,state={"st":False,"delisting":True,"delisting_start_date":"2020-08-25"})
    assert old["price_limits"]["up_ratio"]=="0.10" and later["price_limits"]["up_ratio"]=="0.20"


def test_missing_or_inconsistent_identity_cannot_borrow_another_board_rule(catalog):
    days=calendar("2023-09-01","2023-09-30")
    bad=security("STAR");bad["market"]="SZSE"
    assert rules.resolve_rule(catalog,bad,"2023-09-18",days,state={"st":False,"delisting":False})["status"]=="unknown"
    assert rules.resolve_rule(catalog,security("STAR"),"2023-09-18",days,state={"st":None,"delisting":False})["status"]=="unknown"
    ended=security("STAR",delist_date="2023-09-18")
    assert rules.resolve_rule(catalog,ended,"2023-09-18",days,state={"st":False,"delisting":False})["gaps"][0]["code"]=="official_delisting_date_reached"


def test_original_acquisition_is_not_falsely_moved_into_the_past(catalog):
    historic=resolve(catalog,"CHINEXT","2023-09-18")
    assert historic["rule_evidence"]["known_at"] is None
    assert historic["rule_evidence"]["historical_availability"]["contemporaneous_capture"] is False
    recorded=resolve(catalog,"CHINEXT","2023-09-18",purpose="recorded",as_of="2023-09-17T21:30:00+08:00")
    assert recorded["status"]=="unknown"


def test_compile_rejects_self_consistent_overlapping_segments(catalog):
    one=deepcopy(catalog["entries"][0])
    with pytest.raises(ResearchBlocked):rules.compile_rules([one,deepcopy(one)],catalog["sources"])


def test_selected_root_never_borrows_original_machine_evidence(tmp_path):
    import hashlib
    original={"id":"source", "resolved_path":"/another-machine/project/evidence/official.txt",
              "sha256":hashlib.sha256(b"retained original").hexdigest()}
    with pytest.raises(ResearchBlocked,match="原件缺失"):
        rules._source_file(original,checked_at="2026-10-24T12:00:00+08:00",root=tmp_path)
    destination=tmp_path / "evidence/official.txt"
    destination.parent.mkdir();destination.write_bytes(b"retained original")
    loaded=rules._source_file(original,checked_at="2026-10-24T12:00:00+08:00",root=tmp_path)
    assert loaded["path"]==str(destination)


def test_future_special_state_and_announcement_day_cannot_become_known(catalog):
    invalid=resolve(catalog,"CHINEXT","2023-09-18",state={"st":False,"delisting":True,"delisting_start_date":"2023-09-19"})
    assert invalid["gaps"][0]["code"]=="special_state_date_after_session"
    # 16:30 UTC is already the next business date in Shanghai. The source
    # has date precision; the same calendar day in Shanghai is still unknown.
    same_day=resolve(catalog,"CHINEXT","2020-08-24",as_of="2020-08-21T15:59:00Z")
    next_day=resolve(catalog,"CHINEXT","2020-08-24",as_of="2020-08-21T16:30:00Z")
    assert same_day["status"]=="unknown" and next_day["status"]=="known"


def test_unannounced_weekend_fee_cut_cannot_remove_or_reveal_friday_opportunity(catalog):
    dates=calendar("2023-08-01","2023-08-31")
    stock=security("SZ_MAIN")
    kwargs={"state":{"st":False,"delisting":False}}
    planned=rules.resolve_next_session_rule(catalog,stock,"2023-08-25","2023-08-28",dates,**kwargs)
    actual=rules.resolve_rule(catalog,stock,"2023-08-28",dates,**kwargs)
    assert planned["status"]=="known" and planned["rule"]["stamp_tax_sell"]=="0.001"
    assert actual["rule"]["stamp_tax_sell"]=="0.0005"
    # Remove every not-yet-announced clause and erase future-derived segment
    # ends. The complete decision result, including identities, must match.
    visible=[deepcopy(entry) for entry in catalog["entries"] if entry["announced_date"]<"2023-08-25"]
    for board in rules.BOARDS:
        items=[entry for entry in visible if entry["board"]==board]
        if items:max(items,key=lambda entry:entry["effective_from"])["effective_to"]="9999-12-31"
    prior=rules.compile_rules(visible,catalog["sources"])
    assert rules.resolve_next_session_rule(prior,stock,"2023-08-25","2023-08-28",dates,**kwargs)==planned
    assert planned["rule_evidence"]["applicability"]["legal_applicability_at_execution_certified"] is False


def test_announced_future_rule_is_selected_and_projection_is_only_next_session(catalog):
    dates=calendar("2026-06-01","2026-07-31");stock=security("SZ_MAIN")
    planned=rules.resolve_next_session_rule(catalog,stock,"2026-07-03","2026-07-06",dates,state={"st":True,"delisting":False})
    assert planned["price_limits"]["up_ratio"]=="0.10"
    invalid=rules.resolve_next_session_rule(catalog,stock,"2026-07-03","2026-07-07",dates,state={"st":True,"delisting":False})
    assert invalid["gaps"][0]["code"]=="projection_requires_immediate_next_exchange_session"
    late=rules.resolve_next_session_rule(catalog,stock,"2026-07-03","2026-07-06",dates,
        state={"st":False,"delisting":False},as_of="2026-07-03T21:30:01+08:00")
    assert late["gaps"][0]["code"]=="decision_cutoff_outside_signal_freeze"


@pytest.mark.parametrize("fee,expected",[("0.00001","filled"),("0.20","rejected")])
def test_execution_rechecks_fee_without_changing_frozen_quantity_or_budget(tmp_path,catalog,fee,expected):
    from lqw import v04_execution as execution
    from lqw.store import Store
    from test_v04_execution import config
    signal,execute="2022-04-28","2022-04-29"
    dates=calendar("2022-04-01","2022-05-31")
    projected=rules.resolve_next_session_rule(catalog,security("SZ_MAIN"),signal,execute,dates,state={"st":False,"delisting":False})
    actual=rules.resolve_rule(catalog,security("SZ_MAIN"),execute,dates,state={"st":False,"delisting":False})
    assert projected["rule"]["transfer_fee"]=="0.00002" and actual["rule"]["transfer_fee"]=="0.00001"
    store=Store(tmp_path)
    account=execution.create_account(store,account_id="fee-change",initial_cash="10000",initial_lots=[],
        execution_config=config(commission_rate="0",minimum_commission="0"),strategy_family_id="fixture")
    times={"known_at":signal+"T16:00:00+08:00","acquired_at":signal+"T17:00:00+08:00","validated_at":signal+"T18:00:00+08:00"}
    market={"fixture":{"close":"10","reference_price":"10","upper_price":"11","lower_price":"9","eligible":True,
        "rule":projected["rule"],**times}}
    plan=execution.freeze_plan(account,signal_date=signal,execute_date=execute,buys=[{"security_id":"fixture","target_weight":"0.5",
        "reason":"fixed-quantity-check","anchors":{}}],sells=[],market_by_sid=market,strategy_version="v1",exit_version="v1",
        input_manifest={"id":"fixture","evidence_type":"synthetic","sources":[{"id":"fixture", "published_at":times["known_at"],**times}]})
    original=deepcopy(plan["orders"][0])
    published=execution.publish_plan(store,plan,business_event_id="freeze")
    # The larger rate is a synthetic counterexample, not a historical claim.
    current=deepcopy(actual["rule"]);current["transfer_fee"]=fee
    opened=execution.execute_open(store,"fee-change",execute,{"fixture":{"date":execute,"open":"10.99","suspended":False,
        "limit_up":"11","limit_down":"9","sellable_date":"2022-05-05","rule":current,"rule_evidence":actual["rule_evidence"]}},business_event_id="open")
    assert opened["outcomes"][0]["status"]==expected
    frozen=store.get_document(published["plan_id"])["orders"][0]
    assert frozen["quantity"]==original["quantity"]==500 and frozen["reserve"]==original["reserve"]
    if expected=="filled":assert opened["fills"][0]["quantity"]==500
    else:
        assert opened["outcomes"][0]["reason"]=="frozen_reserve_insufficient" and not opened["fills"]
        assert opened["account"]["cash"]=="10000.00" and not opened["account"]["lots"]
