"""Independent attacks on the exact-day review boundary and converter call chain."""
from copy import deepcopy
import io
import json
import sys
from types import SimpleNamespace

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical, digest
from lqw.v04_execution import _execution_market
from scripts import v04_readiness_session_reviews as sessions
from test_v04_readiness_converter import MODULE
from test_v04_readiness_session_reviews import actual_fixture, ON, sse_table


@pytest.mark.parametrize("timing", [" ", "\t", "\n", " \r\n ", "\u3000"])
def test_whitespace_is_a_rejected_raw_timing_not_an_empty_field(tmp_path, timing):
    originals, security, rules, fact, _ = actual_fixture(tmp_path, timing=timing)
    with pytest.raises(ResearchBlocked):
        list(MODULE.Converter(originals, [security], [ON], rules=rules,
             session_facts={(security["security_id"], ON): fact}).rows(io.StringIO()))


@pytest.mark.parametrize("changes", [
    {"controlType": "CB"}, {"controlType": "GB"}, {"controlType": "CR"}, {"controlType": "GR"},
    {"controlType": "EEC"}, {"controlType": ""}, {"type": "LXTP"},
    {"stopTime": "pm"}, {"stopTime": "PM "}, {"stopTime": "09:30"},
])
def test_nontrading_or_nonexact_official_enum_never_supplies_flags(changes):
    assert sessions.sse_fact(sse_table(**changes), "600001.SH", ON) is None


@pytest.mark.parametrize("kind", ["LXTP", "LSTP"])
@pytest.mark.parametrize("control", ["TR", "CB", "unknown"])
def test_extra_same_code_row_cannot_be_hidden_by_type_or_business_filter(kind, control):
    table = sse_table()
    extra = deepcopy(table["dates"][ON][0])
    extra["row"].update(type=kind, controlType=control, stopTime="WH")
    table["dates"][ON].append(extra)
    assert sessions.sse_fact(table, "600001.SH", ON) is None


def test_same_body_different_request_receipt_is_bound_separately_and_caller_not_mutated():
    row = {"ts_code": "600001.SH", "trade_date": "20230103", "suspend_type": "S", "suspend_timing": None}
    first = {"body_sha256": "a" * 64, "receipt_sha256": "b" * 64, "params": {"trade_date": "20230103"}}
    second = {**first, "receipt_sha256": "c" * 64}
    daily = ({"600001.SH": [(row, first), (deepcopy(row), second)]}, {"*": [first, second]})
    before = deepcopy(daily)
    observations = sessions.provider_observations(daily, "600001.SH")
    assert len(observations) == 2
    assert {x["receipt_sha256"] for x in observations} == {"b" * 64, "c" * 64}
    assert all(x["rows"] == [row] for x in observations)
    observations[0]["rows"][0]["suspend_type"] = "R"
    observations[0]["params"]["trade_date"] = "20990101"
    assert daily == before


def test_reviewed_empty_observation_is_explicit_but_not_sufficient():
    halt = {"rows": [{"ts_code": "600001.SH", "trade_date": "20230103", "suspend_type": "S", "suspend_timing": None}]}
    assert sessions.untimed_provider_observations([halt, {"rows": []}], "600001.SH", ON)
    assert not sessions.untimed_provider_observations([{"rows": []}], "600001.SH", ON)
    resume = deepcopy(halt)
    resume["rows"][0]["suspend_type"] = "R"
    assert not sessions.untimed_provider_observations([resume, {"rows": []}], "600001.SH", ON)


def test_apply_preserves_prices_factors_other_issues_originals_and_review_value(tmp_path):
    originals, security, _, fact, _ = actual_fixture(tmp_path)
    daily = originals.daily("suspend_d", ON)
    row = {"suspended": None, "opening_blocked": True, "open": "4.29", "close": "4.29",
           "volume": "277000", "adj_factor": None, "corporate_events": [{"id": "event"}], "other": {"nested": [1]}}
    prior = deepcopy(row)
    issues = {"suspended": "full_day_suspension_price_conflict", "adj_factor": "missing", "other": "retained"}
    refs = {"suspended": ["old-state"], "open": ["raw-price"], "adj_factor": []}
    original_fact, original_daily = deepcopy(fact), deepcopy(daily)
    sessions.apply_session_fact(fact, security, ON, row, issues, refs, daily, observed_trading=True)
    assert set(row) - set(prior) == {"suspension_resolution"}
    assert {k: v for k, v in row.items() if k not in {"suspended", "opening_blocked", "suspension_resolution"}} == {
        k: v for k, v in prior.items() if k not in {"suspended", "opening_blocked"}}
    assert issues == {"adj_factor": "missing", "other": "retained"}
    assert refs["suspended"] == refs["opening_blocked"]
    assert refs["open"] == ["raw-price"] and refs["adj_factor"] == []
    row["suspension_resolution"]["provider_observations"][0]["rows"].append({"caller": "mutation"})
    assert fact == original_fact and daily == original_daily


@pytest.mark.parametrize("guard", ["unknown_membership", "another_date", "wrong_security", "wrong_address", "existing_review"])
def test_apply_refuses_changed_scope_before_mutating_any_argument(tmp_path, guard):
    originals, security, _, fact, _ = actual_fixture(tmp_path)
    security = deepcopy(security)
    day = ON
    row = {"suspended": None, "opening_blocked": True}
    if guard == "unknown_membership":
        security.pop("membership_intervals", None)
        security["membership_status"] = "unknown"
    elif guard == "another_date":
        day = "2023-01-04"
    elif guard == "wrong_security":
        security["security_id"] = "another-security"
    elif guard == "wrong_address":
        security["provider_addresses"] = [{"code": "000002.SZ", "start": "2000-01-01", "end": None}]
    elif guard == "existing_review":
        row["suspension_resolution"] = {"kind": "older-reviewed-fact"}
    issues, refs = {"suspended": "unknown"}, {"suspended": ["retained"]}
    before = deepcopy((row, issues, refs))
    with pytest.raises(ResearchBlocked):
        sessions.apply_session_fact(fact, security, day, row, issues, refs,
                                   originals.daily("suspend_d", ON), observed_trading=True)
    assert (row, issues, refs) == before


@pytest.mark.parametrize("first,last", [
    ("2023/01/03 09:31", "2023/01/03 10:30"),
    ("2023/01/03 09:29", "2023/01/03 10:30"),
    ("2023/01/03 09:30", "2023/01/03 15:01"),
    ("2023/01/03 09:30", "2023/01/03 24:00"),
    ("2023/01/03 09:30", "2023/01/03 09:29"),
    ("2023/01/03 09:30", ""),
    ("2023/01/03 即时", "2023/01/03 10:30"),
    ("2023/01/03 9:30", "2023/01/03 10:30"),
    ("2023/01/03 09:30", "9999/12/31 00:00"),
])
def test_szse_narrow_same_day_contract_does_not_fill_missing_time(first, last):
    table = {"dates": {ON: [{"row": {"code": "000001", "suspend_at_raw": first, "resume_at_raw": last}}]},
             "day_source_refs": {ON: ["table", "catalog", "month"]}}
    assert sessions.szse_fact(table, "000001.SZ", ON) is None


def fake_loader_review(tmp_path, monkeypatch):
    originals, security, _, _, _ = actual_fixture(tmp_path)
    table = {"dates": {ON: [{"row": {"code": "000001", "suspend_at_raw": "2023/01/03 09:30",
                                  "resume_at_raw": "2023/01/03 10:30"}}]},
             "day_source_refs": {ON: ["official-table", "catalog"]},
             "sources": [{"id": "official-table"}, {"id": "catalog"}], "support": {}}
    monkeypatch.setitem(sys.modules, "scripts.v04_readiness_szse_sessions",
                        SimpleNamespace(load_szse_sessions=lambda *args, **kwargs: table))
    qualification = tmp_path / "qualification.json"
    qualification.write_text(canonical([security]))
    index = tmp_path / "official-index.json"
    index.write_text("{}")
    review = {"schema": "lqw-official-daily-session-review-v1", "historical_signal_visibility_granted": False,
              "review_status": "verified_untimed_provider_rows_only",
              "empty_query_policy": "retained_as_reviewed_omissions_with_positive_untimed_S",
              "qualification": {"path": str(qualification), "sha256": MODULE.sha(qualification)},
              "table_indexes": {"SZSE": {"path": str(index), "sha256": MODULE.sha(index)}},
              "targets": [{"security_id": security["security_id"], "provider_code": security["code"], "date": ON,
                  "provider_observation_sha256": digest(sessions.provider_observations(originals.daily("suspend_d", ON), security["code"]))}]}
    return originals, security, qualification, review


@pytest.mark.parametrize("guard", ["visibility", "unknown_empty_policy", "duplicate_target", "different_code", "unbound_provider", "qualification"])
def test_loader_rejects_review_scope_changes(tmp_path, monkeypatch, guard):
    originals, security, qualification, review = fake_loader_review(tmp_path, monkeypatch)
    if guard == "visibility":
        review["historical_signal_visibility_granted"] = True
    elif guard == "unknown_empty_policy":
        review["empty_query_policy"] = "ignore_empty"
    elif guard == "duplicate_target":
        review["targets"].append(deepcopy(review["targets"][0]))
    elif guard == "different_code":
        review["targets"][0]["provider_code"] = "000002.SZ"
    elif guard == "unbound_provider":
        review["targets"][0]["provider_observation_sha256"] = "0" * 64
    elif guard == "qualification":
        review["qualification"]["sha256"] = "0" * 64
    path = tmp_path / "review.json"
    path.write_text(canonical(review))
    with pytest.raises(ResearchBlocked):
        sessions.load_session_review(path, MODULE.sha(qualification), originals, [security])


def test_two_qualified_securities_cannot_claim_same_active_provider_address(tmp_path, monkeypatch):
    originals, security, qualification, review = fake_loader_review(tmp_path, monkeypatch)
    other = deepcopy(security)
    other["security_id"] = "other-identity"
    path = tmp_path / "review.json"
    path.write_text(canonical(review))
    with pytest.raises(ResearchBlocked):
        sessions.load_session_review(path, MODULE.sha(qualification), originals, [security, other])


def test_partial_day_official_fact_still_blocks_real_opening_execution_with_positive_bar(tmp_path):
    originals, security, _, fact, _ = actual_fixture(tmp_path)
    row = {"date": ON, "open": "4.29", "close": "4.29", "volume": "277000",
           "suspended": None, "opening_blocked": True}
    sessions.apply_session_fact(fact, security, ON, row, {"suspended": "unknown"}, {"suspended": []},
                                originals.daily("suspend_d", ON), observed_trading=True)
    assert row["suspended"] is False
    assert _execution_market({}, row, {}) == ("rejected", "opening_suspended", None)


@pytest.mark.parametrize("field,prior", [
    ("historical_signal_visibility_granted", "true"),
    ("empty_query_policy", '"ignore_empty"'),
    ("targets", "[]"),
])
def test_review_duplicate_fields_cannot_hide_a_conflicting_claim(tmp_path, monkeypatch, field, prior):
    originals, security, qualification, review = fake_loader_review(tmp_path, monkeypatch)
    encoded = json.dumps(review, ensure_ascii=False, separators=(",", ":"))
    needle = json.dumps(field) + ":"
    duplicated = encoded.replace(needle, needle + prior + "," + needle, 1)
    path = tmp_path / "ambiguous-review.json"
    path.write_text(duplicated)
    with pytest.raises(ResearchBlocked):
        sessions.load_session_review(path, MODULE.sha(qualification), originals, [security])
