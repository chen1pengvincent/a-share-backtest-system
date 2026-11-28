"""Provider response evidence is a real availability bound, never first publication."""
from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset, input_manifest
from lqw import v04_service as service


DAY="2025-06-02"


def observed(at="2025-06-02T20:00:00+08:00", *, validated=None, source="raw-sha"):
    return {"published_at":None,"publication_time_status":"unknown","acquired_at":at,
        "validated_at":validated or at,"availability_evidence":{"kind":"observed_provider_response",
        "available_no_later_than":at,"source_ref":source}}


def data(**times):
    row={"security_id":"A","date":DAY,"open":"10","high":"11","low":"9","close":"10",
        "volume":"10000","adj_factor":"1","suspended":False,"st":False,"delisting":False,
        "source_ref":"raw-sha",**(times or observed())}
    return {"evidence_kind":"recorded","calendar":[DAY,"2025-06-03"],
        "securities":[{"security_id":"A","market":"SSE","board":"SH_MAIN","list_date":"2000-01-01","membership_status":"known"}],"bars":[row]}


def test_unknown_publication_keeps_observed_bound_without_fabricating_time():
    dataset=Dataset(data())
    context=dataset.context(DAY,formal=True)
    assert context["current"]["A"]["published_at"] is None
    assert context["current"]["A"]["publication_time_status"]=="unknown"
    manifest=input_manifest(context)
    assert "published_at" not in manifest["sources"][0]
    assert manifest["sources"][0]["availability_evidence"]["available_no_later_than"]=="2025-06-02T20:00:00+08:00"
    market=service.signal_market(dataset,context,service.test_strategy(),"2025-06-03")
    assert market["A"]["known_at"]=="2025-06-02T20:00:00+08:00"
    assert "upper_price" not in market["A"]  # availability cannot invent execution terms


@pytest.mark.parametrize("times",[
    observed("2025-06-02T21:30:00.000001+08:00"),
    observed(validated="2025-06-02T21:30:00.000001+08:00"),
    observed("2025-06-03T00:01:00+08:00"),
])
def test_late_response_or_validation_cannot_enter_signal_cutoff(times):
    dataset=Dataset(data(**times))
    assert dataset.context(DAY,formal=True)["current"]["A"] is None
    assert dataset.context("2025-06-03",formal=True)["history"]["A"][0]["date"]==DAY


@pytest.mark.parametrize("change",[
    lambda row:row["availability_evidence"].update(available_no_later_than="2025-06-01T20:00:00+08:00"),
    lambda row:row["availability_evidence"].update(source_ref="another-original"),
    lambda row:row["availability_evidence"].update(kind="assumed_market_close"),
    lambda row:row.update(validated_at="2025-06-02T19:59:59+08:00"),
])
def test_invalid_availability_proof_is_rejected(change):
    value=data();change(value["bars"][0])
    with pytest.raises(ResearchBlocked,match="原件|取得|证明"):
        Dataset(value)


def test_observed_revisions_select_latest_visible_and_late_field_stays_unknown():
    value=data()
    value["bars"][0]["field_times"]={"adj_factor":observed("2025-06-02T22:00:00+08:00",source="late-adjustment")}
    later=deepcopy(value["bars"][0]);later.update(observed("2025-06-02T22:00:00+08:00"),revision="late",close="11")
    value["bars"].append(later)
    context=Dataset(value).context(DAY,formal=True)
    assert context["current"]["A"]["close"]=="10"
    assert context["current"]["A"]["adj_factor"] is None


def test_actual_future_publication_is_not_hidden_by_earlier_observed_flag():
    value=data();value["bars"][0]["published_at"]="2025-06-03T08:00:00+08:00"
    assert Dataset(value).context(DAY,formal=True)["current"]["A"] is None


def test_opening_record_can_use_later_acquired_evidence_without_changing_signal():
    dataset=Dataset(data(**observed("2025-06-03T00:01:00+08:00")))
    assert dataset.context(DAY,formal=True)["current"]["A"] is None
    opening=service.opening_market(dataset,DAY,formal=True)
    assert opening["A"]["open"]=="10"
    assert opening["A"]["known_at"]=="2025-06-03T00:01:00+08:00"
