from copy import deepcopy
from types import SimpleNamespace
from decimal import Decimal
import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw import v04_execution as execution
from lqw import v04_corporate as corporate
from test_v04_execution import config, lot, draft, sell, opening, T, E, NEXT


def source(day="2026-10-21"):
    return {"id": "raw-dividend", "published_at": day + "T12:00:00+08:00", "acquired_at": day + "T13:00:00+08:00",
            "validated_at": day + "T14:00:00+08:00", "evidence_kind": "synthetic"}


def row(**changes):
    return {"ts_code": "000001.SZ", "end_date": "20260630", "ann_date": "20261020", "imp_ann_date": "20261021",
            "div_proc": "实施", "record_date": "20261022", "ex_date": "20261023", "pay_date": "20261026",
            "cash_div_tax": "1", "cash_div": "1", "stk_div": "0", "stk_bo_rate": "0", "stk_co_rate": "0", "div_listdate": None, **changes}


def action(*, supplied=None, **changes):
    result = corporate.normalize_dividend_rows([row(**changes)], security_map={"A": "000001.SZ"}, source=supplied or source())
    assert result["issues"] == []
    return result["actions"][0]


def dataset(actions):
    return SimpleNamespace(data={"corporate_actions": actions}, securities={"A": {}}, calendar=[T, E, NEXT])


def account(store, *, lots=None, cash="0", policy="cn_individual_a_share"):
    return execution.create_account(store, account_id="account", initial_cash=cash, initial_lots=lots or [lot()],
        execution_config=config(), strategy_family_id="family", corporate_policy={"tax_profile": policy})


def check_journal(store):
    with store.connect() as db:
        return execution.validate_execution_documents(db)


def test_equivalent_report_periods_are_one_distribution_and_conflicts_are_not_selected():
    result = corporate.normalize_dividend_rows([row(), row(end_date="20261211")], security_map={"A": "000001.SZ"}, source=source())
    assert len(result["actions"]) == 1 and len(result["actions"][0]["raw_rows"]) == 2 and not result["issues"]
    result = corporate.normalize_dividend_rows([row(), row(cash_div_tax="2")], security_map={"A": "000001.SZ"}, source=source())
    assert not result["actions"] and result["issues"][0]["code"] == "corporate_terms_conflict"
    assert corporate.normalize_dividend_rows([row(div_proc="预案")], security_map={"A": "000001.SZ"}, source=source())["actions"] == []


@pytest.mark.parametrize("field",["cash_div_tax","stk_div"])
def test_missing_aggregate_distribution_field_stays_unknown(field):
    parsed=corporate.normalize_dividend_rows([row(**{field:None})],security_map={"A":"000001.SZ"},source=source())
    assert not parsed["actions"] and not parsed["no_distributions"]
    assert parsed["issues"][0]["code"]=="corporate_terms_unknown"
    assert parsed["issues"][0]["missing_fields"]==[field]
    assert parsed["issues"][0]["dates"]["ex_date"]=="20261023"


def test_explicit_zero_distribution_is_preserved_without_requiring_event_dates():
    parsed=corporate.normalize_dividend_rows([row(cash_div_tax="0",stk_div="0",record_date=None,ex_date=None,pay_date=None,
        stk_bo_rate=None,stk_co_rate=None)],security_map={"A":"000001.SZ"},source=source())
    assert not parsed["actions"] and not parsed["issues"]
    observation=parsed["no_distributions"][0]
    assert observation["source_refs"]==["raw-dividend"] and observation["raw_row"]["row_index"]==0


def test_known_stock_total_allows_unknown_components_but_rejects_conflicting_subtotals():
    parsed=corporate.normalize_dividend_rows([row(stk_div="0.8",stk_bo_rate=None,stk_co_rate="0.8",div_listdate="20261023")],
        security_map={"A":"000001.SZ"},source=source())
    assert len(parsed["actions"])==1 and not parsed["issues"]
    for components in ({"stk_bo_rate":"0","stk_co_rate":"0"},{"stk_bo_rate":None,"stk_co_rate":"0.9"}):
        parsed=corporate.normalize_dividend_rows([row(stk_div="0.8",div_listdate="20261023",**components)],
            security_map={"A":"000001.SZ"},source=source())
        assert not parsed["actions"] and parsed["issues"]


def test_late_cash_notice_reconstructs_record_day_after_all_shares_sold(tmp_path):
    store = Store(tmp_path)
    initial = account(store)
    execution.publish_plan(store, draft(initial, sells=[sell()]), business_event_id="exit")
    sold = execution.execute_open(store, "account", E, opening("A"), business_event_id="sale")
    assert sold["account"]["lots"] == []
    before = Decimal(sold["account"]["cash"])
    event = action(supplied=source(NEXT))
    data = dataset([event])
    corporate.process(store, data, "account", NEXT, phase="after_close")
    final = execution.get_account(store, "account")
    right = final["corporate_rights"][event["event_id"]]
    assert right["registration"]["quantity"] == 100
    assert final["lots"] == [] and Decimal(final["cash"]) == before + Decimal("80")
    assert right["tax_paid"] == "20.00" and right["paid"]
    assert event["event_id"] in final["valuation_reviews"]
    corporate.process(store, data, "account", NEXT, phase="after_close")
    assert execution.get_account(store, "account") == final
    assert check_journal(store)["status"] == "verified"


def test_record_then_entitlement_then_payment_does_not_make_cash_available_early(tmp_path):
    store = Store(tmp_path)
    account(store)
    item = action()
    data = dataset([item])
    corporate.process(store, data, "account", T, phase="after_close")
    corporate.process(store, data, "account", E, phase="before_open")
    before = execution.get_account(store, "account")
    assert before["cash"] == "0.00" and before["receivables"][item["event_id"]]["remaining_amount"] == "100.00"
    corporate.process(store, data, "account", NEXT, phase="before_open")
    assert execution.get_account(store, "account")["cash"] == "0.00"
    corporate.process(store, data, "account", NEXT, phase="after_close")
    assert execution.get_account(store, "account")["cash"] == "100.00"
    assert check_journal(store)["status"] == "verified"


def test_bonus_splits_cost_and_existing_exit_without_changing_frozen_plan(tmp_path):
    store = Store(tmp_path)
    initial = account(store, lots=[lot(quantity=200)])
    result = execution.publish_plan(store, draft(initial, sells=[sell(quantity=200)]), business_event_id="exit")
    plan = store.get_document(result["plan_id"])
    item = action(stk_div="0.5", stk_co_rate="0.5", div_listdate="20261026", cash_div_tax="0")
    item.update(taxable_stock_per_share="0", tax_treatment_source_refs=["raw-dividend"], bonus_tax_acquisition_date=E)
    item["revision_id"] = corporate._action_revision(item)
    data = dataset([item])
    corporate.process(store, data, "account", T, phase="after_close")
    corporate.process(store, data, "account", E, phase="before_open")
    changed = execution.get_account(store, "account")
    assert not changed["corporate_blocks"]
    assert [value["quantity"] for value in changed["lots"]] == [200, 100]
    assert sum(Decimal(value["cost"]) for value in changed["lots"]) == Decimal("2000")
    assert [value["cost"] for value in changed["lots"]] == ["1333.33", "666.67"]
    assert all(value["strategy_version"] == "v1" for value in changed["lots"])
    assert store.get_document(result["plan_id"]) == plan
    assert len(changed["active_plans"][result["plan_id"]]["orders"]) == 2
    sold = execution.execute_open(store, "account", E, opening("A"), business_event_id="sale")
    assert [fill["quantity"] for fill in sold["fills"]] == [200]
    assert len(sold["account"]["pending_sells"]) == 1
    next_market = opening("A")
    next_market["A"]["date"] = NEXT
    again = execution.execute_open(store, "account", NEXT, next_market, business_event_id="sale-bonus")
    assert [fill["quantity"] for fill in again["fills"]] == [100]
    assert check_journal(store)["status"] == "verified"


def test_explicit_review_repairs_tax_terms_and_fractional_account_allocation(tmp_path):
    store = Store(tmp_path)
    initial = account(store, lots=[lot(quantity=101)])
    item = action(stk_div="0.5", stk_co_rate="0.5", div_listdate="20261023", cash_div_tax="0")
    data = dataset([item])
    corporate.process(store, data, "account", T, phase="after_close")
    corporate.process(store, data, "account", E, phase="before_open")
    blocked = execution.get_account(store, "account")
    assert len(blocked["lots"]) == 1 and blocked["corporate_blocks"]
    tax_id = blocked["tax_lots"][0]["tax_lot_id"]
    repaired = corporate.enrich_action(item, {"taxable_stock_per_share":"0", "bonus_tax_acquisition_date":E}, source=source())
    allocation = {"lots": {"A-v1":{"retained":101,"bonus":51}}, "tax_lots":{tax_id:{"retained":101,"bonus":51}},
        "source_refs":["synthetic-account-allocation"], "evidence_kind":"simulation_assumption"}
    reviewed = corporate.review_action(store, "account", action=repaired, review_ids=list(blocked["corporate_blocks"]),
        evidence={"reason":"Fixture explicitly assigns the extra fractional share", "source_refs":["synthetic-account-allocation"]},
        effective_date=E, business_event_id="review-one", allocation=allocation)
    assert not reviewed["account"]["corporate_blocks"]
    corporate.process(store, data, "account", E, phase="before_open")
    final = execution.get_account(store, "account")
    assert [value["quantity"] for value in final["lots"]] == [101,51]
    assert sum(Decimal(value["cost"]) for value in final["lots"]) == Decimal("1010")
    assert check_journal(store)["status"] == "verified"


def test_known_ex_date_buy_is_frozen_in_new_units_and_never_adjusted_twice(tmp_path):
    from test_v04_execution import market, manifest, buy
    store = Store(tmp_path)
    initial = execution.create_account(store, account_id="account", initial_cash="10000", initial_lots=[],
        execution_config=config(), strategy_family_id="family", corporate_policy={"tax_profile":"cn_individual_a_share"})
    item = action(stk_div="1", stk_co_rate="1", div_listdate="20261023", cash_div_tax="0")
    data = dataset([item])
    prices = market("A")
    prices["A"].update(corporate.mechanical_reference([item],"10",tick="0.01",up_ratio="0.1",down_ratio="0.1"))
    prepared = execution.freeze_plan(initial, signal_date=T, execute_date=E, buys=[buy(weight="0.5")], sells=[], market_by_sid=prices,
        strategy_version="v2", exit_version="exit-v2", input_manifest=manifest())
    order = prepared["orders"][0]
    assert order["quantity"] == 1000 and order["upper_price"] == "5.50" and order["reserve"] == "5505.11"
    published = execution.publish_plan(store, prepared, business_event_id="known-ex-buy")
    corporate.process(store, data, "account", E, phase="before_open")
    changed = execution.get_account(store,"account")["active_plans"][published["plan_id"]]["orders"][0]
    assert changed["quantity"] == 1000 and changed["upper_price"] == "5.50" and changed["reserve"] == "5505.11"
    assert changed["corporate_adjustments"] and not execution.get_account(store,"account")["corporate_blocks"]
    result = execution.execute_open(store,"account",E,opening("A",open="5",limit_up="5.5",limit_down="4.5"),business_event_id="new-unit-buy")
    assert result["fills"][0]["quantity"] == 1000
    assert check_journal(store)["status"] == "verified"


def test_historical_announcement_date_is_not_an_invented_publication_timestamp(tmp_path):
    store = Store(tmp_path)
    account(store)
    supplied=source("2026-10-24")
    supplied.update(evidence_kind="latest_series",published_at=None,publication_time_status="unknown",
        availability_evidence={"kind":"observed_provider_response","available_no_later_than":supplied["acquired_at"],"source_ref":supplied["id"]})
    item=action(supplied=supplied)
    assert item["historical_availability"]["date"] == "2026-10-21" and item["sources"][0]["published_at"] is None
    corporate.process(store,dataset([item]),"account",T,phase="after_close")
    corporate.process(store,dataset([item]),"account",E,phase="before_open")
    final=execution.get_account(store,"account")
    assert final["receivables"][item["event_id"]]["remaining_amount"] == "100.00"
    assert check_journal(store)["status"] == "verified"
