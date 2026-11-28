"""Independent synthetic counterexamples, never evidence of real event coverage."""
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store, digest
from lqw import v04_corporate as corporate
from lqw import v04_execution as execution
from test_v04_execution import config, lot, draft, sell, opening, market, manifest, T, E, NEXT


def _action(*, bonus="0", cash="1"):
    item = {"schema_version": "v04-corporate-action-1", "security_id": "A", "kind": "distribution",
            "record_date": T, "ex_date": E, "pay_date": NEXT if Decimal(cash) else None,
            "share_available_date": NEXT if Decimal(bonus) else None,
            "retained_ratio": "1", "bonus_ratio": bonus, "cash_gross_per_share": cash,
            "cash_net_per_share": None, "taxable_stock_per_share": "0",
            "source_refs": ["synthetic-announcement"],
            "sources": [{"id": "synthetic-announcement", "published_at": "2026-10-21T12:00:00+08:00",
                         "acquired_at": "2026-10-21T13:00:00+08:00", "validated_at": "2026-10-21T14:00:00+08:00",
                         "evidence_kind": "synthetic"}]}
    item["event_id"] = "v04-ca-" + digest(["A", T, E, "distribution"])
    if Decimal(bonus):
        item.update(tax_treatment_source_refs=["synthetic-announcement"], bonus_tax_acquisition_date=E)
    item["revision_id"] = corporate._action_revision(item)
    return item


def _dataset(action):
    return SimpleNamespace(data={"corporate_actions": [action]}, securities={"A": {}}, calendar=[T, E, NEXT])


def _account(store, lots=None):
    return execution.create_account(store, account_id="account", initial_cash="10000", initial_lots=lots or [lot()],
                                    execution_config=config(), strategy_family_id="family",
                                    corporate_policy={"tax_profile": "cn_individual_a_share"})


def test_register_stage_cannot_mint_entitlement_using_self_consistent_fake_snapshot(tmp_path):
    store = Store(tmp_path)
    initial = _account(store)
    item = _action()
    registration = corporate.registration_snapshot(store, "account", "A", T)
    registration["lots"][0]["quantity"] = 200
    registration["tax_lots"][0]["quantity"] = 200
    registration["quantity"] = 200
    event = {"kind": "corporate_action_stage", "event_id": item["event_id"] + ":register",
             "security_id": "A", "date": T, "source_refs": item["source_refs"], "stage": "register",
             "action": item, "registration": registration, "registration_id": "fabricated-registration"}
    with pytest.raises(ResearchBlocked):
        execution.record_account_event(store, "account", event, business_event_id="forged-registration")
    assert execution.get_account(store, "account") == initial


def test_tax_acquisition_date_cannot_change_without_new_economic_revision():
    item = _action(bonus="1", cash="0")
    changed = deepcopy(item)
    changed["bonus_tax_acquisition_date"] = "2020-01-01"
    with pytest.raises(ResearchBlocked):
        corporate.validate_actions([changed], {"A": {}})


def test_strategy_sale_of_younger_lot_uses_independent_account_tax_fifo(tmp_path):
    store = Store(tmp_path)
    oldest, youngest = lot("old", version="v1"), lot("young", version="v2")
    oldest.update(buy_date="2024-01-01", sellable_date="2024-01-02")
    state = _account(store, [oldest, youngest])
    action = _action()
    data = _dataset(action)
    execution.publish_plan(store, draft(state, sells=[sell("young")]), business_event_id="young-strategy-exit")
    corporate.process(store, data, "account", T, phase="after_close")
    corporate.process(store, data, "account", E, phase="before_open")
    result = execution.execute_open(store, "account", E, opening("A"), business_event_id="sell-young")
    assert [value["lot_id"] for value in result["account"]["lots"]] == ["old"]
    corporate.process(store, data, "account", E, phase="after_close")
    state = execution.get_account(store, "account")
    assert state["tax_sales"][0]["acquisition_date"] == "2024-01-01"
    assert state["corporate_rights"][action["event_id"]]["tax_paid"] == "0.00"
    plan = execution.freeze_plan(state, signal_date=E, execute_date=NEXT, buys=[], sells=[sell("old")],
                                 market_by_sid=market("A"), strategy_version="v2", exit_version="exit-v2",
                                 input_manifest=manifest(), mode="historical_replay")
    execution.publish_plan(store, plan, business_event_id="old-strategy-exit")
    next_market = opening("A")
    next_market["A"]["date"] = NEXT
    execution.execute_open(store, "account", NEXT, next_market, business_event_id="sell-old")
    corporate.process(store, data, "account", NEXT, phase="after_close")
    state = execution.get_account(store, "account")
    assert state["corporate_rights"][action["event_id"]]["tax_paid"] == "20.00"
    assert [r["acquisition_date"] for r in state["tax_sales"]] == ["2024-01-01", "2026-10-20"]
    assert state["lots"] == state["tax_lots"] == []
    with store.connect() as db:
        assert execution.validate_execution_documents(db)["status"] == "verified"


def test_daily_tax_fifo_keeps_acquisition_when_same_day_sales_and_buys_net_to_zero():
    from lqw.v04_corporate_ledger import initial_tax_lots, _tax_close
    from lqw.v04_corporate_policy import normalize_policy
    original = lot("old")
    original["buy_date"] = "2024-01-01"
    state = {"account_id": "synthetic-netting", "corporate_policy": normalize_policy({"tax_profile": "cn_individual_a_share"}),
             "tax_lots": initial_tax_lots([original]), "corporate_rights": {}, "tax_days": {}, "tax_payables": {}, "cash": "0.00"}
    before = deepcopy(state["tax_lots"])
    fills = [{"date": E, "security_id": "A", "side": "sell", "quantity": 100},
             {"date": E, "security_id": "A", "side": "buy", "quantity": 100}]
    result = _tax_close(state, {"date": E, "fills": fills})
    assert result["tax_lots"] == before and not result.get("tax_sales")
