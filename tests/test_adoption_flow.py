"""Daily threshold evidence survives an explicit human choice to adopt."""
from copy import deepcopy

from lqw.data import make_demo_snapshot
from lqw.scheduler import execute_daily
from tests.test_app import client


def test_daily_plan_evaluates_thresholds_and_manual_adoption_preserves_failure(client):
    api, store, _ = client
    snapshot = store.publish_snapshot(make_demo_snapshot())
    baseline = store.add_document("strategy", {"name": "基线", "spec": {"strategy": {"kind": "buy_hold", "weights": {"DEMO_SH": ".5"}}}})
    candidate = store.add_document("strategy", {"name": "候选", "spec": {"strategy": {"kind": "moving_average", "lookback": 5, "weights": {"DEMO_SH": ".5"}}}})
    plan = {"baseline_strategy_id": baseline["id"], "candidate_strategy_ids": [candidate["id"]],
            "parameters": {}, "family_id": "adoption-flow", "confirmed": True,
            "adoption_criteria": {"min_total_return": "100", "min_incremental_total_return": ".01"}}
    response = api.post("/api/v1/settings", json={"daily_plan": plan})
    assert response.status_code == 200, response.text
    frozen = response.json()["daily_plan"]
    result = execute_daily(store, {"snapshot_id": snapshot["id"], "date": "2012-01-31", "development_mode": True, "plan": frozen})
    assert result["status"] == "completed" and result["confirmatory_test"] is False
    assert result["adoption_assessment"]["significance_used"] is False
    record = store.get_document(result["candidate_ids"][0])
    before = deepcopy(record)
    assert record["adoption_assessment"]["status"] == "failed"
    assert record["adoption_assessment"]["meets_criteria"] is False
    chosen = api.post(f"/api/v1/candidates/{record['id']}/adopt", json={})
    assert chosen.status_code == 200, chosen.text
    adopted = chosen.json()
    assert adopted["manual_choice"] is True and adopted["automatic_adoption"] is False
    assert adopted["criteria_passed"] is False
    assert adopted["adoption_assessment"] == before["adoption_assessment"]
    assert store.get_document(record["id"]) == before
    assert adopted["spec"] == candidate["spec"]


def test_legacy_candidate_can_be_chosen_without_fabricating_a_pass(client):
    api, store, _ = client
    strategy = store.add_document("strategy", {"spec": {"strategy": {"kind": "buy_hold", "weights": {"A": ".5"}}}})
    candidate = store.add_document("candidate", {"strategy_id": strategy["id"], "status": "completed"})
    response = api.post(f"/api/v1/candidates/{candidate['id']}/adopt", json={})
    assert response.status_code == 200
    assert response.json()["criteria_passed"] is None
    assert response.json()["adoption_assessment"]["status"] == "not_registered"


def test_daily_unknown_threshold_is_rejected_before_work(client):
    api, store, _ = client
    baseline = store.add_document("strategy", {"spec": {"strategy": {"kind": "buy_hold", "weights": {"A": ".5"}}}})
    candidate = store.add_document("strategy", {"spec": {"strategy": {"kind": "buy_hold", "weights": {"A": ".6"}}}})
    plan = {"baseline_strategy_id": baseline["id"], "candidate_strategy_ids": [candidate["id"]],
            "parameters": {}, "family_id": "bad-adoption-flow", "confirmed": True,
            "adoption_criteria": {"require_significance": True}}
    response = api.post("/api/v1/settings", json={"daily_plan": plan})
    assert response.status_code == 400 and response.json()["error"]["code"] == "DAILY_ADOPTION_CRITERIA_INVALID"
    assert not store.tasks()
