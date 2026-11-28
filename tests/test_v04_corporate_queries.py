"""Company queries select relevant data without choosing a revision or time proof."""
from copy import deepcopy
import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset


def dataset():
    return Dataset({"evidence_kind":"synthetic","calendar":["2023-01-03"],
        "securities":[{"security_id":sid,"market":"SSE","membership_status":"known"} for sid in ("A","B")],
        "bars":[],"corporate_actions":[
            {"security_id":"A","event_id":"a","revision_id":"a2","record_date":"2023-01-03","source_refs":["late-original"]},
            {"security_id":"B","event_id":"b","revision_id":"b1","record_date":"2022-01-03","source_refs":["other-original"]},
            {"security_id":"A","event_id":"a","revision_id":"a1","record_date":"2023-01-03","source_refs":["first-original"]},
            {"security_id":"A","event_id":"future","revision_id":"f1","record_date":"2024-01-03","source_refs":["future-original"]}],
        "corporate_action_issues":[
            {"security_id":"A","code":"unknown_dates","dates":{}},
            {"security_id":"A","code":"bad_date","dates":{"record_date":"invalid"}},
            {"security_id":"A","code":"future","dates":{"record_date":"20240103"}},
            {"security_id":"B","code":"old","dates":{"record_date":"20220103"}}]})


def test_selectors_intersect_preserve_all_versions_and_return_detached_values():
    data=dataset()
    values=list(data.iter_corporate_actions(securities=["A"],through_date="2023-01-03"))
    assert [row["revision_id"]for row in values]==["a2","a1"]
    values[0]["source_refs"].clear()
    assert data.find_corporate_action("a","a2")["source_refs"]==["late-original"]
    assert not list(data.iter_corporate_actions(securities=[],event_ids=["a"]))
    assert not list(data.iter_corporate_actions(securities=["B"],event_ids=["a"]))
    assert data.find_corporate_action("missing") is None
    with pytest.raises(ResearchBlocked,match="多个"):
        data.find_corporate_action("a")
    data.data["corporate_actions"].append(deepcopy(data.data["corporate_actions"][0]))
    with pytest.raises(ResearchBlocked,match="多个"):
        data.find_corporate_action("a","a2")


def test_unknown_issue_dates_are_retained_and_known_future_registration_is_filtered():
    data=dataset()
    values=list(data.iter_corporate_issues(securities=["A"],through_date="2023-01-03"))
    assert [row["code"]for row in values]==["unknown_dates","bad_date"]
    assert not list(data.iter_corporate_issues(securities=[]))
    with pytest.raises(ResearchBlocked,match="字符串"):
        list(data.iter_corporate_actions(securities="A"))
    data.data["corporate_action_issues"].append({"code":"global_missing_scope"})
    assert list(data.iter_corporate_issues(securities=["A"]))[-1]["code"]=="global_missing_scope"
    assert not list(data.iter_corporate_issues(securities=[]))
    data.data["corporate_no_distributions"]=[{"security_id":"A","dates":{},"status":"no_distribution"}]
    assert len(list(data.iter_corporate_no_distributions(securities=["A"])))==1
    assert not list(data.iter_corporate_no_distributions(securities=["B"]))
