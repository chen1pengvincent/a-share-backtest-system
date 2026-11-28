"""Known special listing notices cannot be mistaken for a generic IPO."""
from copy import deepcopy
from pathlib import Path
from datetime import date, timedelta

import pytest

from lqw.contracts import ResearchBlocked
from lqw import v04_historical_rules as rules


@pytest.fixture(scope="module")
def catalog():
    archive = Path(__file__).resolve().parents[1] / "evidence/v04-readiness/official-rule-review"
    if not archive.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/official-rule-review")
    return rules.load_reviewed_catalog()


def case(catalog, code):
    entry = next(row for row in catalog["special_listing_rules"] if row["provider_code"] == code)
    first = date.fromisoformat(entry["event_date"])
    days = [(first + timedelta(days=index)).isoformat() for index in range(16)
            if (first + timedelta(days=index)).weekday() < 5]
    security = {key:entry[key] for key in ("security_id","provider_code","board")}
    security.update(market=rules.BOARDS[entry["board"]],list_date=entry["event_date"])
    state = {"st":entry["board"] == "SH_MAIN", "delisting":False,
             "special_state":entry["kind"],entry["kind"]+"_date":entry["event_date"]}
    return entry, security, state, days


@pytest.mark.parametrize("code",["688287.SH","301192.SZ","301321.SZ"])
def test_transfer_uses_its_explicit_five_sessions_not_an_ipo_assumption(catalog,code):
    entry,security,state,days = case(catalog,code)
    for day in days[:5]:
        result = rules.resolve_rule(catalog,security,day,days,state=state)
        assert result["status"] == "known_unrestricted"
        assert result["price_limits"]["up_ratio"] is None and result["price_limits"]["reason"] == "transfer_initial_exchange_sessions"
        assert result["rule_evidence"]["special_listing"]["entry_id"] == entry["id"]
        assert result["rule_evidence"]["known_at"] is None
    sixth = rules.resolve_rule(catalog,security,days[5],days,state=state)
    assert sixth["status"] == "known" and sixth["price_limits"]["up_ratio"] == "0.20"
    # T+1 planning preserves the actual sixth-session boundary too.
    projected = rules.resolve_next_session_rule(catalog,security,days[4],days[5],days,state=state)
    assert projected["status"] == "known" and projected["price_limits"]["up_ratio"] == "0.20"
    assert projected["rule_evidence"]["special_listing"]["entry_id"] == entry["id"]


@pytest.mark.parametrize("code",["601975.SH","601399.SH","001267.SZ"])
def test_relisting_first_session_is_checked_before_legacy_ipo_or_unknown_st_limit(catalog,code):
    entry,security,state,days = case(catalog,code)
    first = rules.resolve_rule(catalog,security,days[0],days,state=state)
    assert first["status"] == "known_unrestricted"
    assert first["price_limits"]["reason"] == "relisting_initial_exchange_sessions"
    second = rules.resolve_rule(catalog,security,days[1],days,state=state)
    assert second["status"] == "known"
    assert second["price_limits"]["up_ratio"] == ("0.05" if state["st"] else "0.10")


def test_special_terms_require_matching_identity_date_and_actual_source_availability(catalog):
    _,security,state,days = case(catalog,"301192.SZ")
    wrong = {**security,"security_id":"a-different-security"}
    assert rules.resolve_rule(catalog,wrong,days[0],days,state=state)["gaps"][0]["code"] == "transfer_rule_not_reviewed"
    changed = {**state,"transfer_date":days[1]}
    assert rules.resolve_rule(catalog,security,days[1],days,state=changed)["gaps"][0]["code"] == "transfer_rule_not_reviewed"
    missing = {key:value for key,value in state.items() if key != "transfer_date"}
    assert rules.resolve_rule(catalog,security,days[0],days,state=missing)["gaps"][0]["code"] == "transfer_date_unknown"
    recorded = rules.resolve_rule(catalog,security,days[0],days,state=state,purpose="recorded",as_of=days[0]+"T21:30:00+08:00")
    assert recorded["gaps"][0]["code"] == "rule_originals_not_available_at_cutoff"


def test_unreviewed_relisting_is_unknown_for_its_own_reason_instead_of_ipo(catalog):
    security={"security_id":"unknown-relisting","provider_code":"609999.SH","board":"SH_MAIN","market":"SSE","list_date":"2019-01-08"}
    result=rules.resolve_rule(catalog,security,"2019-01-08",["2019-01-08","2019-01-09"],
        state={"st":False,"delisting":False,"special_state":"relisting","relisting_date":"2019-01-08"})
    assert result["gaps"][0]["code"] == "relisting_rule_not_reviewed"


def test_special_contracts_survive_frozen_catalog_recompile_and_bind_its_identity(catalog):
    normal=deepcopy(catalog["entries"])
    for entry in normal:
        entry.pop("id");entry["rule"].pop("identity")
    restored=rules.compile_rules(normal,catalog["sources"],special_listing_rules=catalog["special_listing_rules"],risk_rules=catalog.get("risk_rules",[]),
                                 delisting_rules=catalog.get("delisting_rules",[]))
    assert restored["id"] == catalog["id"] and restored["special_listing_rules"] == catalog["special_listing_rules"]
    altered=deepcopy(catalog["special_listing_rules"])
    altered[0]["initial_unrestricted_exchange_sessions"]=1
    with pytest.raises(ResearchBlocked,match="身份"):
        rules.compile_rules(normal,catalog["sources"],special_listing_rules=altered)
    altered[0].pop("id")
    assert rules.compile_rules(normal,catalog["sources"],special_listing_rules=altered)["id"] != catalog["id"]
