"""Account settlement and refreshes must not materialize market-wide events."""
from copy import deepcopy
from decimal import Decimal
from unittest.mock import patch

import pytest

from lqw import v04_corporate as corporate, v04_execution as execution, v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw.v04_inputs import Dataset
from test_v04_corporate_actions import action, account, source, check_journal
from test_v04_execution import draft, sell, opening, T, E, NEXT


class QueryData(dict):
    def get(self, key, default=None):
        if key in {"corporate_actions", "corporate_action_issues", "corporate_no_distributions"}:
            raise AssertionError("Full company metadata access is forbidden: " + key)
        return super().get(key, default)


class QueryOnlyView:
    """Keep the real Dataset query semantics while trapping direct metadata IO."""
    def __init__(self, dataset):
        self.backing = dataset
        self.data = QueryData({key: value for key, value in dataset.data.items()
            if key not in {"corporate_actions", "corporate_action_issues", "corporate_no_distributions"}})
        self.securities = dataset.securities
        self.calendar = dataset.calendar
        self.calls = []

    def iter_corporate_actions(self, **kwargs):
        self.calls.append(("actions", deepcopy(kwargs)))
        yield from self.backing.iter_corporate_actions(**kwargs)

    def iter_corporate_issues(self, **kwargs):
        self.calls.append(("issues", deepcopy(kwargs)))
        yield from self.backing.iter_corporate_issues(**kwargs)

    def iter_corporate_no_distributions(self, **kwargs):
        self.calls.append(("no_distributions", deepcopy(kwargs)))
        yield from self.backing.iter_corporate_no_distributions(**kwargs)


def view(actions):
    # Unknown eligibility must not erase already acquired economic rights.
    return QueryOnlyView(Dataset({"evidence_kind": "synthetic", "calendar": [T, E, NEXT], "bars": [],
        "securities": [{"security_id": "A", "market": "SSE", "membership_status": "unknown"}],
        "corporate_actions": actions}))


def empty_exposure(**updates):
    return {"lots": [], "tax_sales": [], "pending_sells": {}, "active_plans": {}, "receivables": {},
            "corporate_rights": {}, "corporate_blocks": {}, **updates}


def right(item, *, paid=True):
    return {"action": deepcopy(item), "entitled": True, "paid": paid, "shares_applied": False, "prices_adjusted": True}


def test_late_notice_after_all_shares_sold_uses_queries_and_original_registration(tmp_path):
    store = Store(tmp_path); initial = account(store)
    execution.publish_plan(store, draft(initial, sells=[sell()]), business_event_id="exit")
    sold = execution.execute_open(store, "account", E, opening("A"), business_event_id="sale")
    before = Decimal(sold["account"]["cash"])
    item = action(supplied=source(NEXT)); data = view([item])
    corporate.process(store, data, "account", NEXT, phase="after_close")
    state = execution.get_account(store, "account")
    assert state["lots"] == [] and Decimal(state["cash"]) == before + Decimal("80")
    assert state["corporate_rights"][item["event_id"]]["registration"]["quantity"] == 100
    assert data.calls == [("issues", {"securities": ["A"], "through_date": NEXT}),
        ("actions", {"securities": ["A"], "event_ids": None, "through_date": NEXT})]
    assert check_journal(store)["status"] == "verified"


def test_unpaid_zero_holding_right_uses_retained_action_when_new_scope_omits_it(tmp_path):
    store = Store(tmp_path); initial = account(store)
    execution.publish_plan(store, draft(initial, sells=[sell()]), business_event_id="exit")
    item = action(); data = view([item])
    corporate.process(store, data, "account", T, phase="after_close")
    corporate.process(store, data, "account", E, phase="before_open")
    execution.execute_open(store, "account", E, opening("A"), business_event_id="sale")
    empty = view([])
    corporate.process(store, empty, "account", NEXT, phase="after_close")
    state = execution.get_account(store, "account")
    assert not state["lots"] and state["corporate_rights"][item["event_id"]]["paid"]
    assert state["receivables"][item["event_id"]]["remaining_amount"] == "0.00"
    exact_queries = [kwargs for _, kwargs in empty.calls if kwargs.get("event_ids")]
    assert exact_queries == [{"securities": None, "event_ids": [item["event_id"]], "through_date": NEXT}]
    assert check_journal(store)["status"] == "verified"


def test_completed_right_is_still_checked_for_a_conflicting_revision_without_exposure():
    old = action(); revised = action(cash_div_tax="2")
    state = empty_exposure(corporate_rights={old["event_id"]: right(old)})
    data = view([revised])
    selected = corporate._relevant_actions(data, state, NEXT)
    assert [item["revision_id"] for item in selected] == [revised["revision_id"]]
    assert data.calls == [("actions", {"securities": None, "event_ids": [old["event_id"]], "through_date": NEXT})]
    assert corporate._relevant_actions(view([old]), state, NEXT) == []


@pytest.mark.parametrize("state_key", ["receivables", "corporate_blocks"])
def test_unsettled_cash_or_review_keeps_security_and_event_identity_in_scope(state_key):
    item = action()
    value = {"security_id": "A", "remaining_amount": "100.00"} if state_key == "receivables" else {"security_id": "A", "event_id": item["event_id"]}
    state = empty_exposure(**{state_key: {item["event_id"]: value}})
    securities, identities = corporate._corporate_scope(state)
    assert securities == {"A"} and identities == {item["event_id"]}
    assert corporate._relevant_actions(view([item]), state, NEXT) == [item]


def test_multiple_versions_are_not_replaced_by_query_order():
    old = action(); revised = action(cash_div_tax="2")
    state = empty_exposure(corporate_rights={old["event_id"]: right(old)})
    for items in ([old, revised], [revised, old]):
        with pytest.raises(ResearchBlocked) as error:
            corporate._relevant_actions(view(items), state, NEXT)
        assert error.value.code == "v04_corporate_revision"


def test_query_economic_date_does_not_advance_actual_source_availability(tmp_path):
    store = Store(tmp_path); account(store)
    item = action(supplied=source(NEXT)); data = view([item])
    corporate.process(store, data, "account", T, phase="after_close")
    assert not execution.get_account(store, "account")["corporate_rights"]
    assert data.calls and not store.documents("v04_entitlement_registration")


def test_refresh_keeps_seed_issues_and_zero_distributions_in_only_configured_scope(tmp_path):
    from test_v04_ingestion import setup, run, Provider
    store = Store(tmp_path); configuration = setup(store)
    seed = service.load_dataset(store, configuration["definition"]["seed_dataset_id"])
    seed.data["corporate_action_issues"] = [
        {"code": "unresolved_seed_event", "security_id": "DEMO_01", "dates": {}},
        {"code": "global_unresolved_seed_event", "dates": {}},
        {"code": "unrelated_seed_event", "security_id": "OTHER", "dates": {}}]
    seed.data["corporate_no_distributions"] = [
        {"security_id": "DEMO_01", "status": "no_distribution", "dates": {}, "source_refs": ["retained-zero-original"]},
        {"security_id": "OTHER", "status": "no_distribution", "dates": {}, "source_refs": ["unrelated-original"]}]
    data = QueryOnlyView(seed)
    with patch("lqw.v04_service.load_dataset", return_value=data):
        result = run(store, configuration, Provider())
    assert result["status"] == "partial" and not result["formal_signal_eligible"]
    saved = service.load_dataset(store, result["dataset_id"])
    assert {item["code"] for item in saved.iter_corporate_issues()} == {"unresolved_seed_event", "global_unresolved_seed_event"}
    assert [item["security_id"] for item in saved.iter_corporate_no_distributions()] == ["DEMO_01"]
    assert data.calls == [(kind, {"securities": ["DEMO_01"]}) for kind in ("actions", "issues", "no_distributions")]
