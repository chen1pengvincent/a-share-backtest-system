import io
from copy import deepcopy
import json
import sys
from types import SimpleNamespace

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical, digest
from scripts import v04_readiness_session_reviews as sessions
from test_v04_readiness_converter import MODULE, fixture, original

ON = "2023-01-03"


def sse_table(**changes):
    row = {"productCode": "600001", "controlType": "TR", "type": "LSTP",
           "startStopDate": "20230103", "endStopDate": "20230103", "stopTime": "930", **changes}
    return {"dates": {ON: [{"row": row, "source_ref": "page-1", "row_index": 0}]},
            "day_source_refs": {ON: ["page-1", "page-2", "legend"]}}


@pytest.mark.parametrize("enum,expected", [("930", (False, True)), ("PM", (False, False)),
                                          ("AM", (False, True)), ("WH", (True, True))])
def test_sse_raw_enum_with_complete_day_dependencies(enum, expected):
    fact = sessions.sse_fact(sse_table(stopTime=enum), "600001.SH", ON)
    assert (fact["suspended"], fact["opening_blocked"]) == expected
    assert fact["source_refs"] == ["page-1", "page-2", "legend"]
    if enum == "PM":
        assert fact["official_time_semantics"] == "下午"


@pytest.mark.parametrize("changes", [{"type": "LXTP"}, {"controlType": "other"},
    {"startStopDate": "20230102"}, {"endStopDate": "20230104"}, {"stopTime": "13:00"},
    {"stopTime": 930}, {"stopTime": None}, {"productCode": "600002"}])
def test_sse_unsupported_or_other_date_does_not_produce_flags(changes):
    assert sessions.sse_fact(sse_table(**changes), "600001.SH", ON) is None


def test_extra_continuous_halt_cannot_be_filtered_before_unique_row_check():
    table = sse_table()
    extra = deepcopy(table["dates"][ON][0])
    extra["row"]["type"] = "LXTP"
    table["dates"][ON].append(extra)
    assert sessions.sse_fact(table, "600001.SH", ON) is None


def actual_fixture(tmp_path, *, timing=None):
    _, security, rules, index = fixture(tmp_path)
    index.append(original(tmp_path, "suspend_d", {"ts_code": security["code"], "trade_date": "20230103"},
                          [{"ts_code": security["code"], "trade_date": "20230103",
                            "suspend_type": "S", "suspend_timing": timing}]))
    path = tmp_path / "session-index.json"
    path.write_text(canonical(index))
    originals = MODULE.Originals([path])
    observations = sessions.provider_observations(originals.daily("suspend_d", ON), security["code"])
    fact = {"security_id": security["security_id"], "provider_code": security["code"], "date": ON,
            "provider_observation_sha256": digest(observations), "provider_observations": observations,
            "suspended": False, "opening_blocked": True, "source_refs": ["official-table", "official-catalog"],
            "official_rows": [], "review_sha256": "review", "historical_signal_visibility_granted": False}
    return originals, security, rules, fact, index


def test_converter_only_changes_proved_fields_preserves_price_and_empty_observation(tmp_path):
    originals, security, rules, fact, _ = actual_fixture(tmp_path)
    prior = list(MODULE.Converter(originals, [security], [ON], rules=rules).rows(io.StringIO()))[0]
    converter = MODULE.Converter(originals, [security], [ON], rules=rules,
                                 session_facts={(security["security_id"], ON): fact})
    row = list(converter.rows(io.StringIO()))[0]
    assert prior["suspended"] is None and row["suspended"] is False and row["opening_blocked"] is True
    assert row["field_source_refs"]["suspended"] == row["field_source_refs"]["opening_blocked"]
    assert "official-catalog" in row["field_source_refs"]["opening_blocked"]
    assert any(not item["rows"] for item in row["suspension_resolution"]["provider_observations"])
    for field in ("open", "close", "adj_factor", "volume", "amount", "circ_mv", "st", "delisting", "rule", "next_session"):
        assert row.get(field) == prior.get(field)
    assert row["suspension_resolution"]["historical_signal_visibility_granted"] is False


@pytest.mark.parametrize("timing", [False, 0, [], "13:00-9:30", "9:30-10:30", "unknown", " ", "\n"])
def test_timing_value_cannot_be_overwritten_even_with_matching_fingerprint(tmp_path, timing):
    originals, security, rules, fact, _ = actual_fixture(tmp_path, timing=timing)
    with pytest.raises(ResearchBlocked):
        list(MODULE.Converter(originals, [security], [ON], rules=rules,
             session_facts={(security["security_id"], ON): fact}).rows(io.StringIO()))


def test_new_complete_empty_original_invalidates_review(tmp_path):
    _, security, rules, fact, index = actual_fixture(tmp_path)
    index.append(original(tmp_path, "suspend_d", {"ts_code": security["code"], "start_date": "20230103", "end_date": "20230103"}, []))
    path = tmp_path / "changed-index.json"; path.write_text(canonical(index))
    with pytest.raises(ResearchBlocked):
        list(MODULE.Converter(MODULE.Originals([path]), [security], [ON], rules=rules,
             session_facts={(security["security_id"], ON): fact}).rows(io.StringIO()))


def test_only_empty_or_only_resume_is_never_positive_halt_proof():
    assert not sessions.untimed_provider_observations([], "000001.SZ", ON)
    assert not sessions.untimed_provider_observations([{"rows": []}], "000001.SZ", ON)
    assert not sessions.untimed_provider_observations([{"rows": [{"ts_code": "000001.SZ", "trade_date": "20230103",
        "suspend_type": "R", "suspend_timing": None}]}], "000001.SZ", ON)


def test_official_wh_with_positive_price_retains_unknown(tmp_path):
    originals, security, rules, fact, _ = actual_fixture(tmp_path)
    fact["suspended"] = True
    row = list(MODULE.Converter(originals, [security], [ON], rules=rules,
        session_facts={(security["security_id"], ON): fact}).rows(io.StringIO()))[0]
    assert row["suspended"] is None and row["opening_blocked"] is True
    assert row["suspension_resolution"]["status"] == "conflict_retained"


@pytest.mark.parametrize("first,last,expected", [
    ("2023/01/03 09:30", "2023/01/03 10:30", (False, True)),
    ("2023/01/03 09:30", "2023/01/03 15:00", (True, True)),
    ("2023/01/03 09:30", "9999/12/31 00:00", None),
    ("2023/01/02 09:30", "2023/01/03 09:30", None),
    ("2023/01/03 13:00", "2023/01/03 15:00", None),
    ("2023/01/03 09:30", "2023/01/03 09:30", None),
])
def test_szse_only_direct_same_day_opening_halt(first, last, expected):
    table = {"dates": {ON: [{"row": {"code": "000001", "suspend_at_raw": first, "resume_at_raw": last}}]},
             "day_source_refs": {ON: ["month-table", "catalog"]}}
    fact = sessions.szse_fact(table, "000001.SZ", ON)
    assert (None if fact is None else (fact["suspended"], fact["opening_blocked"])) == expected


@pytest.mark.parametrize("first,last,accepted", [
    ("2023/01/02 09:30", "", True),
    ("2023/01/02 09:30", "9999/12/31 00:00", True),
    ("2023/01/02 即时", "", True),
    ("2023/01/02 盘中即时", "", True),
    ("2023/01/02 arbitrary", "", False),
    ("2023/01/03 即时", "", False),
    ("2023/01/03 09:30", "", False),
    ("2023/01/02 09:30", " ", False),
    ("2023/01/02 09:30", "bad", False),
    ("bad", "", False),
    ("2023/01/02 09:30", "2023/01/03 15:00", False),
])
def test_old_unknown_end_is_context_only_but_same_day_or_explicit_overlap_still_blocks(first, last, accepted):
    rows = [{"row": {"code": "000001", "suspend_at_raw": "2023/01/03 09:30", "resume_at_raw": "2023/01/03 10:30"}},
            {"row": {"code": "000001", "suspend_at_raw": first, "resume_at_raw": last},
             "date_relation": "unknown_boundary_context_not_active_interval_proof"}]
    table = {"dates": {ON: rows}, "day_source_refs": {ON: ["month-table"]}}
    fact = sessions.szse_fact(table, "000001.SZ", ON)
    assert (fact is not None) is accepted
    if accepted:
        assert fact["suspended"] is False and fact["opening_blocked"] is True
        assert fact["official_rows"] == rows and fact["background_context"] == rows[1:]


def test_review_recomputes_flags_and_checks_qualification_and_observation(tmp_path, monkeypatch):
    originals, security, _, _, _ = actual_fixture(tmp_path)
    table = {"dates": {ON: [{"row": {"code": "000001", "suspend_at_raw": "2023/01/03 09:30",
                  "resume_at_raw": "2023/01/03 10:30"}}]}, "day_source_refs": {ON: ["table"]},
             "sources": [{"id": "table", "sha256": "table"}], "support": {}}
    monkeypatch.setitem(sys.modules, "scripts.v04_readiness_szse_sessions",
                        SimpleNamespace(load_szse_sessions=lambda *args, **kwargs: table))
    qualification = tmp_path / "qualification.json"; qualification.write_text(canonical([security]))
    index = tmp_path / "table-index.json"; index.write_text("{}")
    review = {"schema": "lqw-official-daily-session-review-v1", "historical_signal_visibility_granted": False,
              "review_status": "verified_untimed_provider_rows_only",
              "empty_query_policy": "retained_as_reviewed_omissions_with_positive_untimed_S",
              "qualification": {"path": str(qualification), "sha256": MODULE.sha(qualification)},
              "table_indexes": {"SZSE": {"path": str(index), "sha256": MODULE.sha(index)}},
              "targets": [{"security_id": security["security_id"], "provider_code": security["code"], "date": ON,
                "suspended": True, "opening_blocked": False,
                "provider_observation_sha256": digest(sessions.provider_observations(originals.daily("suspend_d", ON), security["code"]))}]}
    path = tmp_path / "review.json"; path.write_text(canonical(review))
    facts, _, support = sessions.load_session_review(path, MODULE.sha(qualification), originals, [security])
    fact = facts[(security["security_id"], ON)]
    assert fact["suspended"] is False and fact["opening_blocked"] is True
    assert support["session_review"]["sha256"] == MODULE.sha(path)
    review["targets"][0]["provider_observation_sha256"] = "changed"
    path.write_text(canonical(review))
    with pytest.raises(ResearchBlocked):
        sessions.load_session_review(path, MODULE.sha(qualification), originals, [security])
