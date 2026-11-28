import io
import json
from copy import deepcopy
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from test_v04_readiness_converter import MODULE, fixture, original


def interval(security, **changes):
    return {"security_id":security["security_id"],"provider_code":security["code"],
        "start":"2023-01-03","end_exclusive":"2023-01-04","state":"full_session_suspended",
        "source_refs":["official-notice"],"review_sha256":"review-sha",**changes}


def convert(tmp_path, security, rules, index, intervals):
    path = tmp_path / "indexed.json"
    path.write_text(canonical(index))
    converter = MODULE.Converter(MODULE.Originals([path]), [security], ["2023-01-03"],
        rules=rules,suspension_intervals={security["security_id"]:intervals})
    gaps = io.StringIO()
    return list(converter.rows(gaps))[0], gaps.getvalue()


def test_official_interval_explains_empty_vendor_observation_without_filling_price(tmp_path):
    _, security, rules, index = fixture(tmp_path,missing={"daily"})
    row, gaps = convert(tmp_path,security,rules,index,[interval(security)])
    assert row["suspended"] is True and row["opening_blocked"] is True
    assert all(row[key] is None for key in ("open","high","low","close","volume","amount"))
    proof = row["suspension_resolution"]
    assert proof["prior_provider_observation"]["suspended"] is False
    assert proof["prior_provider_observation"]["source_refs"]
    assert proof["status"] == "official_interval_verified" and proof["historical_signal_visibility_granted"] is False
    assert "official-notice" in row["field_source_refs"]["suspended"]
    assert "close" in gaps and security["membership_status"] == "known"


@pytest.mark.parametrize("changes", [{"start":"2023-01-04","end_exclusive":"2023-01-05"},
    {"start":"2023-01-02","end_exclusive":"2023-01-03"}])
def test_official_interval_does_not_extend_before_start_or_into_resumption_day(tmp_path,changes):
    _, security, rules, index = fixture(tmp_path,missing={"daily"})
    row,_ = convert(tmp_path,security,rules,index,[interval(security,**changes)])
    assert row["suspended"] is False and "suspension_resolution" not in row


def test_official_interval_cannot_override_actual_price(tmp_path):
    _, security, rules, index = fixture(tmp_path)
    row,gaps = convert(tmp_path,security,rules,index,[interval(security)])
    assert row["suspended"] is None and row["close"] == "10"
    assert row["opening_blocked"] is True
    assert row["suspension_resolution"]["status"] == "conflict_retained"
    assert "official_suspension_conflicts_with_market_observation" in gaps


@pytest.mark.parametrize("records", [[{"suspend_type":"R","suspend_timing":None}],
    [{"suspend_type":"S","suspend_timing":"09:30-10:30"}],
    [{"suspend_type":"S","suspend_timing":None},{"suspend_type":"R","suspend_timing":None}]])
def test_official_interval_retains_explicit_incompatible_supplier_state(tmp_path,records):
    _, security, rules, index = fixture(tmp_path,missing={"daily","suspend_d"})
    index.append(original(tmp_path,"suspend_d",{"trade_date":"20230103"},
        [{"ts_code":security["code"],"trade_date":"20230103",**record} for record in records]))
    row,gaps = convert(tmp_path,security,rules,index,[interval(security)])
    assert row["suspended"] is None and row["suspension_resolution"]["status"] == "conflict_retained"
    assert "official_suspension_conflicts_with_market_observation" in gaps


def test_official_interval_can_resolve_positive_suspension_versus_earlier_empty_response(tmp_path):
    _, security, rules, index = fixture(tmp_path,missing={"daily"})
    index.append(original(tmp_path,"suspend_d",{"ts_code":security["code"],"trade_date":"20230103"},
        [{"ts_code":security["code"],"trade_date":"20230103","suspend_type":"S","suspend_timing":None}]))
    row,_ = convert(tmp_path,security,rules,index,[interval(security)])
    assert row["suspended"] is True
    assert row["suspension_resolution"]["prior_provider_observation"]["suspended"] is None
    assert row["suspension_resolution"]["prior_provider_observation"]["issue"] == "state_originals_conflict_or_interval_unresolved"


def test_official_interval_does_not_grant_unknown_membership_or_other_identity(tmp_path):
    _, security, rules, index = fixture(tmp_path,missing={"daily"})
    with pytest.raises(ResearchBlocked):
        convert(tmp_path,security,rules,index,[interval(security,provider_code="unrelated")])
    security["membership_status"] = "unknown"
    security.pop("membership_intervals",None)
    with pytest.raises(ResearchBlocked):
        convert(tmp_path,security,rules,index,[interval(security)])


def test_real_review_verifies_all_retained_dependencies_and_rejects_changed_date_page(tmp_path):
    path = MODULE.ROOT / "evidence/v04-readiness/official-suspension-intervals-v1/report.json"
    if not path.parent.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/official-suspension-intervals-v1")
    raw = json.loads(path.read_text())
    identity = raw["qualification_sha256"]
    intervals,reviews,support = MODULE.reviewed_suspensions([path],identity)
    assert sum(map(len,intervals.values())) == 6 and len(reviews[0]["sources"]) == 7
    assert support["suspension_review_0"]["sha256"] == MODULE.sha(path)
    changed = deepcopy(raw)
    changed["intervals"][0]["end_evidence"]["physical_page"] = 9999
    invalid = tmp_path / "invalid.json";invalid.write_text(canonical(changed))
    with pytest.raises(ResearchBlocked):
        MODULE.reviewed_suspensions([invalid],identity)
    with pytest.raises(ResearchBlocked):
        MODULE.reviewed_suspensions([path],"different-qualification")
    with pytest.raises(ResearchBlocked):
        MODULE.reviewed_suspensions([path,path],identity)
