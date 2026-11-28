"""Old distributions without account exposure must not grow every snapshot."""
from copy import deepcopy

from lqw import v04_corporate as corporate, v04_execution as execution
from lqw.store import Store
from test_v04_execution import E, buy, config, draft, opening
from test_v04_corporate_actions import dataset, check_journal
from test_v04_corporate_order_dates import event


def test_old_zero_right_is_rechecked_without_persistent_state_or_documents(tmp_path):
    store = Store(tmp_path)
    initial = execution.create_account(store, account_id="account", initial_cash="10000", initial_lots=[],
        execution_config=config(), strategy_family_id="family", corporate_policy={"tax_profile":"cn_individual_a_share"})
    published = execution.publish_plan(store, draft(initial, buys=[buy()]), business_event_id="new-buy")
    before = execution.get_account(store, "account")
    with store.connect() as db:
        count = db.execute("SELECT count(*) FROM documents").fetchone()[0]
    item = event("2026-10-21")
    for _ in range(2):
        result = corporate.process(store, dataset([item]), "account", E, phase="before_open")
        assert result[-1]["status"] == "no_account_effect"
        assert result[-1]["revision_id"] == item["revision_id"]
        assert result[-1]["reconstruction_tip_event_id"] == before["last_event_id"]
        assert execution.get_account(store, "account") == before
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM documents").fetchone()[0] == count
    # A new source revision must be reconsidered, not hidden by a cached skip.
    revised = deepcopy(item)
    revised["cash_gross_per_share"] = "2"
    revised["revision_id"] = corporate._action_revision(revised)
    result = corporate.process(store, dataset([revised]), "account", E, phase="before_open")
    assert result[-1]["revision_id"] == revised["revision_id"]
    assert execution.get_account(store, "account")["active_plans"][published["plan_id"]] == before["active_plans"][published["plan_id"]]
    filled = execution.execute_open(store, "account", E, opening("A"), business_event_id="open")
    assert filled["account"]["cash"] == "4994.90"
    assert check_journal(store)["status"] == "verified"
