"""An old distribution must not rebase a later closing-price buy order."""
from copy import deepcopy

import pytest

from lqw import v04_corporate as corporate, v04_execution as execution
from lqw.store import Store
from test_v04_corporate_actions import action, source, dataset, check_journal
from test_v04_execution import T, E, buy, sell, config, draft, lot, opening


def event(ex_date, shares=False):
    item = action(supplied=source("2026-10-19"), ann_date="20261018", imp_ann_date="20261019",
        record_date="20261020", ex_date=ex_date.replace("-", ""), pay_date="20261026",
        cash_div_tax="0" if shares else "1", stk_div="0.5" if shares else "0",
        stk_co_rate="0.5" if shares else "0", div_listdate=ex_date.replace("-", "") if shares else None)
    if shares:
        item.update(taxable_stock_per_share="0", tax_treatment_source_refs=["raw-dividend"], bonus_tax_acquisition_date=ex_date)
        item["revision_id"] = corporate._action_revision(item)
    return item


@pytest.mark.parametrize("ex_date", ["2026-10-21", T])
@pytest.mark.parametrize("shares", [False, True])
def test_buy_frozen_on_or_after_ex_date_is_not_adjusted_again(tmp_path, ex_date, shares):
    store = Store(tmp_path)
    initial = execution.create_account(store, account_id="account", initial_cash="10000", initial_lots=[],
        execution_config=config(), strategy_family_id="family", corporate_policy={"tax_profile":"cn_individual_a_share"})
    published = execution.publish_plan(store, draft(initial, buys=[buy()]), business_event_id="post-ex-buy")
    before = deepcopy(execution.get_account(store, "account")["active_plans"][published["plan_id"]]["orders"])
    item = event(ex_date, shares)
    corporate.process(store, dataset([item]), "account", E, phase="before_open")
    current = execution.get_account(store, "account")
    assert item["event_id"] not in current["corporate_rights"]
    assert current["active_plans"][published["plan_id"]]["orders"] == before
    corporate.process(store, dataset([item]), "account", E, phase="before_open")
    assert execution.get_account(store, "account") == current
    executed = execution.execute_open(store, "account", E, opening("A"), business_event_id="post-ex-open")
    assert executed["fills"][0]["quantity"] == 500
    assert executed["account"]["cash"] == "4994.90"
    assert check_journal(store)["status"] == "verified"


def test_buy_crossing_ex_date_still_requires_frozen_event_terms(tmp_path):
    store = Store(tmp_path)
    initial = execution.create_account(store, account_id="account", initial_cash="10000", initial_lots=[],
        execution_config=config(), strategy_family_id="family", corporate_policy={"tax_profile":"cn_individual_a_share"})
    published = execution.publish_plan(store, draft(initial, buys=[buy()]), business_event_id="cross-ex-buy")
    corporate.process(store, dataset([event(E)]), "account", E, phase="before_open")
    order = execution.get_account(store, "account")["active_plans"][published["plan_id"]]["orders"][0]
    assert order["status"] == "cancelled" and order["execution_reason"] == "corporate_event_not_in_frozen_inputs"
    assert check_journal(store)["status"] == "verified"


def test_late_share_event_still_changes_post_ex_sell_of_unadjusted_old_lot(tmp_path):
    store = Store(tmp_path)
    initial = execution.create_account(store, account_id="account", initial_cash="0", initial_lots=[lot()],
        execution_config=config(), strategy_family_id="family", corporate_policy={"tax_profile":"cn_individual_a_share"})
    published = execution.publish_plan(store, draft(initial, sells=[sell()]), business_event_id="post-ex-old-lot-sell")
    item = event("2026-10-21", shares=True)
    corporate.process(store, dataset([item]), "account", E, phase="before_open")
    current = execution.get_account(store, "account")
    assert current["corporate_rights"][item["event_id"]]["registration"]["quantity"] == 100
    assert sorted(order["quantity"] for order in current["active_plans"][published["plan_id"]]["orders"]) == [50, 100]
    assert sum(held["quantity"] for held in current["lots"]) == 150
    assert check_journal(store)["status"] == "verified"
