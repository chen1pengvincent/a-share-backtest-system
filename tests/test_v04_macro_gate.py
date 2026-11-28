"""Macro gates: adversarial vintage, unit, period, persistence and API checks."""
from copy import deepcopy
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from lqw import v04_macro_gate as macro
from lqw import v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.security import Keychain, SessionGuard
from lqw.store import Store, canonical, digest

DAY = "2026-10-22"
CREATED = DAY + "T20:00:00+08:00"


def rule(**updates):
    return {"name": "明确设置的采购经理指数观察门", "conditions": [{"series_id": "pmi", "operator": "gte", "threshold": "50", "expected_unit": "index"}],
        "combination": "all", "max_age_days": 60, "reason": "人工决定用于联动样例，并非研究自动采用", **updates}


def observation(**updates):
    return {"series": "pmi", "period": "2026-09", "value": "50.1", "unit": "index", "published_at": "2026-09-30T10:00:00+08:00",
        "acquired_at": "2026-09-30T10:01:00+08:00", "source_url": "https://example.test/macro-release", "source_text": "可核验的原始发布文本", "evidence_kind": "recorded", "revision": "initial", **updates}


def source(*observations):
    return {"name": "已保存宏观原件", "observations": list(observations or [observation()])}


def evaluate(definition=None, originals=None, **kwargs):
    return macro.evaluate(definition or rule(), originals or source(), DAY, mode=kwargs.pop("mode", "historical_replay"), **kwargs)


@pytest.mark.parametrize("op,value,expected", [("gt", "50", False), ("gte", "50", True), ("lt", "49.9", True), ("lte", "50", True), ("eq", "50.00", True)])
def test_exact_decimal_thresholds(op, value, expected):
    definition = rule(); definition["conditions"][0]["operator"] = op
    result = evaluate(definition, source(observation(value=value)))
    assert result["status"] == ("allow" if expected else "deny")
    assert result["conditions"][0]["satisfied"] is expected


def test_revision_published_after_cutoff_does_not_replace_known_original():
    old = observation(value="49")
    future = observation(value="51", revision="revised", published_at=DAY + "T21:30:00.000001+08:00", acquired_at=DAY + "T21:30:01+08:00")
    result = evaluate(originals=source(future, old))
    assert result["status"] == "deny" and result["conditions"][0]["revision"] == "initial"


def test_live_requires_registered_recorded_and_acquired_by_cutoff():
    for update in ({"evidence_kind": "reconstructed"}, {"acquired_at": DAY + "T21:30:00.000001+08:00"}):
        result = evaluate(originals=source(observation(**update)), mode="live", rule_created_at=CREATED, source_created_at=CREATED)
        assert result["status"] == "unknown"
    for key in ("rule_created_at", "source_created_at"):
        times = {"rule_created_at": CREATED, "source_created_at": CREATED}; times[key] = DAY + "T21:30:00.000001+08:00"
        result = evaluate(mode="live", **times)
        assert result["status"] == "unknown"
    assert evaluate(mode="live", rule_created_at=CREATED, source_created_at=CREATED)["status"] == "allow"


def test_history_can_reconstruct_publication_but_latest_series_cannot_claim_old_vintage():
    reconstruction = observation(evidence_kind="reconstructed", acquired_at="2026-10-23T10:00:00+08:00")
    assert evaluate(originals=source(reconstruction))["status"] == "allow"
    latest = {**reconstruction, "evidence_kind": "latest_series"}
    assert evaluate(originals=source(latest))["status"] == "unknown"


def test_late_revision_of_old_period_does_not_look_like_fresh_economic_observation():
    old = observation(period="2026-01", published_at=DAY + "T20:00:00+08:00", acquired_at=DAY + "T20:01:00+08:00")
    result = evaluate(originals=source(old))
    assert result["status"] == "unknown" and result["conditions"][0]["reason"] == "macro_observation_stale"
    # A revision for an older period must not displace a more recent period.
    result = evaluate(originals=source(old, observation()))
    assert result["status"] == "allow" and result["conditions"][0]["period_end"] == "2026-09-30"


@pytest.mark.parametrize("item,reason", [
    ({"unit": "percent"}, "macro_unit_mismatch"),
    ({"period": "2026-10"}, "macro_future_observation_period"),
    ({"period": "2026年第3季度"}, "macro_period_unsupported"),
    ({"period": "2026-13"}, "macro_period_unsupported"),
    ({"series": "another_series"}, "macro_series_unavailable_at_cutoff"),
])
def test_unknown_is_fail_closed_without_implicit_unit_conversion(item, reason):
    result = evaluate(originals=source(observation(**item)))
    assert result["status"] == "unknown" and result["conditions"][0]["reason"] == reason


def test_period_boundary_and_ambiguous_endpoint():
    assert evaluate(originals=source(observation(period="2026-Q3")))["status"] == "allow"
    result = evaluate(originals=source(observation(), observation(period="2026-09-30")))
    assert result["status"] == "unknown" and result["conditions"][0]["reason"] == "macro_period_ambiguous"
    assert evaluate(rule(max_age_days=22))["status"] == "allow"
    assert evaluate(rule(max_age_days=21))["status"] == "unknown"


def test_conflicting_same_time_revisions_are_unknown_and_all_conditions_are_required():
    result = evaluate(originals=source(observation(), observation(revision="other", value="49")))
    assert result["status"] == "unknown" and result["conditions"][0]["reason"] == "macro_revision_conflict"
    definition = rule(); definition["conditions"].append({"series_id": "cpi", "operator": "lt", "threshold": "3", "expected_unit": "%"})
    result = evaluate(definition, source(observation(value="49")))
    assert result["status"] == "unknown" and len(result["conditions"]) == 2
    result = evaluate(definition, source(observation(value="49"), observation(series="cpi", value="2", unit="%")))
    assert result["status"] == "deny"


@pytest.mark.parametrize("mutate", [
    lambda value: value.update(combination="any"),
    lambda value: value.update(max_age_days=True),
    lambda value: value.update(reason=""),
    lambda value: value.update(automatic_adoption=True),
    lambda value: value["conditions"][0].pop("expected_unit"),
    lambda value: value["conditions"][0].update(threshold="NaN"),
    lambda value: value["conditions"].append(deepcopy(value["conditions"][0])),
])
def test_rule_validation_never_infers_missing_user_decisions(mutate):
    definition = rule(); mutate(definition)
    with pytest.raises(ResearchBlocked):
        macro.normalize_rule(definition)


def test_immutable_rule_sources_and_decisions_survive_store_reopen(tmp_path):
    store = Store(tmp_path)
    with patch("lqw.store.utcnow", return_value=CREATED):
        saved_rule = macro.save_rule(store, rule()); saved_source = macro.save_source(store, source())
    expected = macro.decide(store, saved_rule["id"], saved_source["id"], DAY)
    assert expected["status"] == "allow"
    assert saved_rule["origin"] == "explicit_user_definition" and saved_rule["enabled"] is False
    assert macro.save_rule(store, rule()) == saved_rule and macro.save_source(store, source()) == saved_source
    assert macro.decide(Store(tmp_path), saved_rule["id"], saved_source["id"], DAY) == expected
    unknown = macro.decide(store, saved_rule["id"], None, DAY)
    assert unknown["status"] == "unknown" and unknown["source_id"] is None
    assert len(store.documents("v04_macro_decision")) == 2


def test_live_decision_cannot_be_generated_before_business_cutoff(tmp_path):
    store = Store(tmp_path); saved_rule = macro.save_rule(store, rule()); saved_source = macro.save_source(store, source())
    with patch("lqw.v04_macro_gate.datetime") as clock:
        clock.now.return_value = datetime.fromisoformat(DAY + "T21:29:59.999999+08:00")
        with pytest.raises(ResearchBlocked) as error:
            macro.decide(store, saved_rule["id"], saved_source["id"], DAY, mode="live")
    assert error.value.code == "v04_macro_before_cutoff" and store.documents("v04_macro_decision") == []


def test_api_explicit_save_and_bound_daily_rejects_caller_supplied_allow(tmp_path, monkeypatch):
    from lqw.app import create_app
    monkeypatch.setattr(Keychain, "status", lambda _: {"configured": False, "status": "mock"})
    store = Store(tmp_path); guard = SessionGuard("127.0.0.1:8765")
    with TestClient(create_app(store, guard), base_url=guard.origin) as api:
        token = api.post("/api/v1/session", headers={"Origin": guard.origin}, json={"nonce": guard.bootstrap_nonce}).json()["csrf"]
        api.headers.update({"Origin": guard.origin, "X-CSRF-Token": token})
        strategy = api.post("/api/v1/v04/strategies", json={"definition": service.templates()["momentum"]}).json()
        saved_rule = api.post("/api/v1/v04/macro/rules", json={"definition": rule()})
        assert saved_rule.status_code == 200, saved_rule.text
        saved_source = api.post("/api/v1/v04/macro/sources", json=source())
        assert saved_source.status_code == 200, saved_source.text
        response = api.post("/api/v1/v04/accounts", json={"strategy_id": strategy["id"], "account_id": "linked",
            "initial_cash": "10000", "micro_mode": "linked", "macro_rule_id": saved_rule.json()["id"]})
        assert response.status_code == 200, response.text
        binding = store.get_document("v04-binding-" + digest("linked"))
        assert binding["micro_mode"] == "linked" and binding["macro_rule_id"] == saved_rule.json()["id"]
        sample = service.demo_dataset(); dataset = service.save_dataset(store, sample); day = sample["calendar"][21]
        result = service.daily(store, {"account_id": "linked", "dataset_id": dataset["id"], "date": day,
            "macro": {"mode": "linked", "status": "allow", "date": day, "rule_version": "invented"}})
        assert store.get_document(result["macro_decision_id"])["status"] == "unknown"
        assert not result["draft"]["request"]["buys"]
        current = api.get("/api/v1/v04/state").json()
        assert len(current["macro_rules"]) == 1 and len(current["macro_sources"]) == 1
