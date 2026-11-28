"""Business Python uses the full market budget without sharing mutable state."""
from copy import deepcopy

from lqw.v04_inputs import Dataset
from lqw import v04_service as service
from lqw.v04_strategy import compute_factor, evaluate_strategy


def test_factor_child_mutation_does_not_change_parent_context():
    raw = service.demo_dataset()
    context = Dataset(raw).context(raw["calendar"][25])
    before = deepcopy(context)
    source = '''def evaluate(context, parameters, state):
    sid = context["securities"][0]
    context["history"][sid][-1]["close"] = "999"
    context["current"][sid]["close"] = "888"
    context["security_metadata"][sid]["name"] = "child-only"
    return {"factors": {sid: {"status": "known", "value": "1"} for sid in context["securities"]}}
'''
    provenance = []
    result = compute_factor({"name": "mutation probe", "kind": "python", "window": 3,
        "price_basis": "raw", "source": source}, context, provenance_sink=provenance)
    assert set(result) == set(context["securities"])
    assert all(row["value"] == "1" for row in result.values())
    assert context == before
    assert provenance[0]["provenance"]["resource_profile"] == "market"


def test_strategy_child_mutation_does_not_change_parent_context():
    raw = service.demo_dataset()
    context = Dataset(raw).context(raw["calendar"][25])
    before = deepcopy(context)
    spec = service.templates()["python_strategy"]
    spec["source"] = '''def evaluate(context, parameters, state):
    sid = context["securities"][0]
    context["history"][sid][-1]["close"] = "999"
    context["membership"][sid]["status"] = "excluded"
    context["security_metadata"][sid]["name"] = "child-only"
    return {"candidates": [], "exits": [], "state": {"seen": len(context["securities"])}}
'''
    result = evaluate_strategy(spec, context)
    assert context == before
    assert result["candidates"] == []
    assert result["python_runs"][0]["provenance"]["resource_profile"] == "market"
