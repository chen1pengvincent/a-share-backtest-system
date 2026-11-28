"""A preannounced rule must keep its original identities across the effective date."""
from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_execution import _input_contract
from lqw.v04_immutable import FrozenDict, freeze_json, thaw_json
from lqw.v04_inputs import Dataset, input_manifest
from lqw.v04_partitioned import open_partitioned, write_partitioned


OLD, NOTICE, RULES, MARKET = (letter * 64 for letter in "cabd")
NEW_REFS = [OLD, NOTICE, RULES]
ACQUIRED = "2026-10-24T09:09:52+00:00"
VALIDATED = "2026-10-24T10:55:39+00:00"


def original(ref, *, provider=False):
    return {"id":ref, "body_sha256":ref, "published_at":None, "publication_time_status":"unknown",
        "acquired_at":ACQUIRED, "validated_at":VALIDATED,
        "availability_evidence":{"kind":"observed_provider_response" if provider else "observed_original_upload",
            "source_ref":ref, "available_no_later_than":ACQUIRED}}


def proof(identity, refs, *, announced, start, end):
    return {"id":identity, "catalog_id":identity, "entry_id":identity, "source_refs":refs,
        "purpose":"historical_reconstruction", "known_at":None, "acquired_at":ACQUIRED, "validated_at":ACQUIRED,
        "effective_from":start, "effective_to":end,
        "historical_availability":{"kind":"official_rule_date_reconstruction", "contemporaneous_capture":False,
            "announced_no_later_than_date":announced}}


def raw_data():
    calendar = ["2012-12-13", "2012-12-14", "2012-12-17", "2012-12-18"]
    raw = {"evidence_kind":"latest_series", "calendar":calendar,
        "securities":[{"security_id":"A", "market":"SZSE", "list_date":"2000-01-01", "membership_status":"known"}],
        "field_source_refs_contract":"v04-latest-field-origins-1",
        "source_manifest":[original(ref) for ref in NEW_REFS]+[original(MARKET,provider=True)], "bars":[]}
    for index, day in enumerate(calendar):
        current_new = day >= "2012-12-17"
        refs = NEW_REFS if current_new else [OLD]
        current = proof("current-new" if current_new else "current-old", refs,
            announced="2012-11-30" if current_new else "2010-01-01",
            start="2012-12-17" if current_new else "2010-01-02", end="2099-12-31")
        row = {"security_id":"A", "date":day, "close":"10", "source_ref":MARKET,
            **{key:value for key,value in original(MARKET,provider=True).items() if key not in {"id","body_sha256"}},
            "field_source_refs":{"close":[MARKET]}, "rule":{"identity":current["id"]}, "rule_evidence":current}
        if index + 1 < len(calendar):
            next_day = calendar[index+1]
            next_new = next_day >= "2012-12-17"
            identity = "v04-planning-rule-" + str(index + 1) * 64
            dependency = proof(identity, NEW_REFS if next_new else [OLD],
                announced="2012-11-30" if next_new else "2010-01-01",
                start="2012-12-17" if next_new else "2010-01-02", end=next_day)
            dependency["applicability"] = {"kind":"decision_time_rule_projection", "signal_date":day,
                "intended_execution_date":next_day, "legal_applicability_at_execution_certified":False,
                "execution_must_revalidate_actual_rule":True}
            row["next_session"] = {"execute_date":next_day, "rule":{"identity":identity},
                "planning_basis":"decision_time_rule_projection", "source_refs":list(dependency["source_refs"]),
                "dependency_sources":[dependency]}
        raw["bars"].append(row)
    return raw


def context(day="2012-12-14"):
    return Dataset(raw_data()).context(day, history_window=80)


def decision_row(value):
    return value["history"]["A"][-1]


def dependency(value):
    return decision_row(value)["next_session"]["dependency_sources"][0]


def notice(value):
    return next(source for source in value["input_sources"] if source["id"] == NOTICE)


@pytest.mark.parametrize("frozen", [False, True])
def test_new_rule_keeps_actual_upload_and_virtual_source_without_backdating(frozen):
    value = context()
    before = deepcopy(value)
    manifest = input_manifest(freeze_json(value) if frozen else value)
    assert _input_contract(manifest, "2012-12-14", "historical_replay") is True
    assert value == before
    for ref in (NOTICE, RULES):
        records = [source for source in manifest["sources"] if source["id"] == ref]
        assert {source["role"] for source in records} == {"market_field_original", "execution_rule"}
        for source in records:
            assert source["acquired_at"] == ACQUIRED and source["validated_at"] == VALIDATED
            assert source["availability_evidence"] == original(ref)["availability_evidence"]
            assert source["publication_time_status"] == "unknown" and "published_at" not in source
        rule = next(source for source in records if source["role"] == "execution_rule")
        assert rule["historical_availability"]["announced_no_later_than_date"] == "2012-11-30"
    virtual = next(source for source in manifest["sources"] if source["id"] == dependency(value)["id"])
    assert "role" not in virtual and virtual["validated_at"] == ACQUIRED


def test_current_rule_and_historical_window_use_their_own_signal_dates(tmp_path):
    raw = raw_data()
    memory = Dataset(raw)
    path = tmp_path / "dataset.sqlite"
    saved = write_partitioned(path, raw, memory.iter_bars())
    disk = open_partitioned(path, expected_identity=memory.identity, expected_sha256=saved["file_sha256"])
    try:
        for day in ("2012-12-13", "2012-12-14", "2012-12-17"):
            plain = memory.context(day, history_window=80)
            immutable = disk.context(day, history_window=80, readonly_history=True)
            assert isinstance(immutable["history"]["A"][0], FrozenDict)
            assert thaw_json(immutable) == plain
            expected = input_manifest(plain)
            assert input_manifest(immutable) == expected
            assert _input_contract(expected, day, "historical_replay") is True
        first = input_manifest(memory.context("2012-12-13"))
        assert not any(source["id"] in (NOTICE, RULES) for source in first["sources"])
    finally:
        disk.close()


def attack(value, name):
    dep = dependency(value)
    terms = decision_row(value)["next_session"]
    src = notice(value)
    if name == "real_late_publication":src["published_at"] = "2012-12-14T21:31:00+08:00"
    elif name == "late_dependency_publication":dep["published_at"] = "2012-12-14T21:31:00+08:00"
    elif name == "announcement_today":dep["historical_availability"]["announced_no_later_than_date"] = "2012-12-14"
    elif name == "announcement_future":dep["historical_availability"]["announced_no_later_than_date"] = "2012-12-15"
    elif name == "unannounced_future_rule":dep["historical_availability"].pop("announced_no_later_than_date")
    elif name == "effective_after_execution":dep["effective_from"] = "2012-12-18"
    elif name == "effective_before_execution":dep["effective_to"] = "2012-12-16"
    elif name == "wrong_ref":dep["source_refs"][1] = "e" * 64
    elif name == "unlisted_ref":terms["source_refs"].remove(NOTICE)
    elif name == "truncated_refs":dep["source_refs"] = [OLD]
    elif name == "duplicate_ref":dep["source_refs"].append(NOTICE)
    elif name == "wrong_virtual_id":dep["id"] = "v04-planning-rule-" + "e" * 64
    elif name == "virtual_original_id":dep["source_refs"][1] = dep["id"]
    elif name == "wrong_catalog":dep["catalog_id"] = "v04-planning-rule-" + "e" * 64
    elif name == "wrong_entry":dep["entry_id"] = "v04-planning-rule-" + "e" * 64
    elif name == "mixed_close":src["fields"].append("close")
    elif name == "unresolved_original":src.update(role="unresolved_origin_reference", origin_status="not_in_frozen_source_manifest")
    elif name == "missing_original":value["input_sources"].remove(src)
    elif name == "duplicate_original":value["input_sources"].append(deepcopy(src))
    elif name == "wrong_upload_ref":src["availability_evidence"]["source_ref"] = "e" * 64
    elif name == "provider_cannot_be_rule_original":src["availability_evidence"]["kind"] = "observed_provider_response"
    elif name == "missing_original_validation":src.pop("validated_at")
    elif name == "signal_date_mismatch":dep["applicability"]["signal_date"] = "2012-12-13"
    elif name == "execution_date_mismatch":dep["applicability"]["intended_execution_date"] = "2012-12-18"
    elif name == "missing_revalidation":dep["applicability"].pop("execution_must_revalidate_actual_rule")
    elif name == "false_revalidation":dep["applicability"]["execution_must_revalidate_actual_rule"] = False
    elif name == "false_legal_certification":dep["applicability"]["legal_applicability_at_execution_certified"] = True
    elif name == "wrong_applicability_kind":dep["applicability"]["kind"] = "corporate_action"
    elif name == "missing_applicability":dep.pop("applicability")
    elif name == "missing_historical_proof":dep.pop("historical_availability")
    elif name == "wrong_historical_kind":dep["historical_availability"]["kind"] = "provider_announcement"
    elif name == "false_capture":dep["historical_availability"]["contemporaneous_capture"] = True
    elif name == "wrong_purpose":dep["purpose"] = "corporate_action"
    elif name == "wrong_role":dep["role"] = "corporate_action"
    elif name == "late_validation_order":dep["validated_at"] = "2026-10-23T09:09:52+00:00"
    elif name == "malformed_historical_proof":dep["historical_availability"] = "not-a-proof"
    elif name == "duplicate_dependency":terms["dependency_sources"].append(deepcopy(dep))
    else:raise AssertionError(name)


ATTACKS = ["real_late_publication", "late_dependency_publication", "announcement_today", "announcement_future",
    "unannounced_future_rule", "effective_after_execution", "effective_before_execution", "wrong_ref", "unlisted_ref",
    "truncated_refs", "duplicate_ref", "wrong_virtual_id", "virtual_original_id", "wrong_catalog", "wrong_entry",
    "mixed_close", "unresolved_original", "missing_original", "duplicate_original", "wrong_upload_ref",
    "provider_cannot_be_rule_original", "missing_original_validation", "signal_date_mismatch", "execution_date_mismatch",
    "missing_revalidation", "false_revalidation", "false_legal_certification", "wrong_applicability_kind", "missing_applicability",
    "missing_historical_proof", "wrong_historical_kind", "false_capture", "wrong_purpose", "wrong_role",
    "late_validation_order", "malformed_historical_proof", "duplicate_dependency"]


@pytest.mark.parametrize("name", ATTACKS)
@pytest.mark.parametrize("frozen", [False, True])
def test_invalid_rule_bindings_remain_blocked(name, frozen):
    value = context()
    attack(value, name)
    with pytest.raises(ResearchBlocked):
        _input_contract(input_manifest(freeze_json(value) if frozen else value), "2012-12-14", "historical_replay")


def test_later_context_day_does_not_allow_a_late_announcement_for_an_old_row():
    value = context("2012-12-17")
    older = next(row for row in value["history"]["A"] if row["date"] == "2012-12-14")
    older["next_session"]["dependency_sources"][0]["historical_availability"]["announced_no_later_than_date"] = "2012-12-15"
    with pytest.raises(ResearchBlocked):input_manifest(value)


def test_nonrule_dependencies_keep_their_roles_and_live_mode_stays_blocked():
    value = context()
    corporate = {"id":"e"*64, "role":"corporate_action", "known_at":"2012-12-01T12:00:00+08:00",
        "published_at":"2012-12-01T12:00:00+08:00", "acquired_at":ACQUIRED, "validated_at":VALIDATED,
        "purpose":"historical_reconstruction"}
    decision_row(value)["next_session"]["dependency_sources"].append(corporate)
    manifest = input_manifest(value)
    assert next(source for source in manifest["sources"] if source["id"]==corporate["id"]) == corporate
    assert _input_contract(manifest, "2012-12-14", "historical_replay") is True
    with pytest.raises(ResearchBlocked):_input_contract(manifest, "2012-12-14", "live")
