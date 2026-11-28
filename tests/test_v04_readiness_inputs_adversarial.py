"""Independent boundary and provenance counterexamples, using synthetic facts."""
from copy import deepcopy
import importlib.util
import os
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset, availability_time, input_manifest
from lqw import v04_partitioned as storage


def _converter():
    spec = importlib.util.spec_from_file_location("independent_input_converter",
        Path(__file__).parents[1] / "scripts/v04_readiness_build_dataset.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _raw():
    return {"evidence_kind": "latest_series", "calendar": ["2022-12-30", "2023-01-03", "2023-01-04", "2023-01-05", "2024-01-02"],
        "securities": [{"security_id": "A", "market": "SSE", "list_date": "1999-01-01", "membership_status": "known",
                        "source_refs": ["c" * 64]}],
        "bars": [{"security_id": "A", "date": day, "close": "10", "circ_mv": "400", "circ_mv_unit": "wan_yuan",
                  "source_ref": "a" * 64, "field_source_refs": {"close": ["a" * 64], "circ_mv": ["b" * 64]}}
                 for day in ["2023-01-03", "2023-01-04"]],
        "source_manifest": [{"id": char * 64, "body_sha256": char * 64} for char in "abc"],
        "field_source_refs_contract": "v04-latest-field-origins-1"}


def test_closed_review_excludes_extra_candidate_only_inside_its_own_window(tmp_path):
    module = _converter()
    addresses = {"600001.SH": {"security_id": "A", "venue": "SSE", "provider_listing_interval": {"start": "1999-01-01"}},
                 "600002.SH": {"security_id": "B", "venue": "SSE", "provider_listing_interval": {"start": "1999-01-01"}}}
    review = {"scope_closed_for_window": True, "reviewed_window": {"start": "2023-01-01", "end_exclusive": "2024-01-01"},
              "sources": [{"id": "official-window"}], "securities": [{"security_id": "A", "membership_status": "known",
              "source_refs": ["official-window"], "membership_intervals": [
                  {"start": "2023-01-01", "end_exclusive": "2023-01-04", "status": "known", "source_refs": ["original-listing"]},
                  {"start": "2023-01-04", "end_exclusive": "2023-01-05", "status": "excluded", "source_refs": ["original-exit"]},
                  {"start": "2023-01-05", "end_exclusive": "2024-01-01", "status": "known", "source_refs": ["original-return"]}]}]}
    raw = {"evidence_kind": "latest_series", "calendar": _raw()["calendar"],
           "securities": module.security_metadata(addresses, review), "bars": []}
    memory = Dataset(raw)
    saved = storage.write_partitioned(tmp_path / "membership.sqlite", raw, iter([]))
    disk = storage.open_partitioned(tmp_path / "membership.sqlite", expected_identity=memory.identity, expected_sha256=saved["file_sha256"])
    try:
        for data in (memory, disk):
            assert [data.membership("A", day)["status"] for day in raw["calendar"]] == ["unknown", "included", "excluded", "included", "unknown"]
            assert [data.membership("B", day)["status"] for day in raw["calendar"]] == ["unknown", "excluded", "excluded", "excluded", "unknown"]
            assert data.context("2023-01-04")["security_metadata"]["A"]["source_refs"] == ["original-exit"]
    finally:
        disk.close()


def test_field_origins_cover_every_consumed_role_and_keep_missing_qualification_visible(tmp_path):
    raw = _raw()
    raw["securities"][0]["source_refs"].append("missing-qualification-original")
    memory = Dataset(raw)
    saved = storage.write_partitioned(tmp_path / "origins.sqlite", raw, memory.iter_bars())
    disk = storage.open_partitioned(tmp_path / "origins.sqlite", expected_identity=memory.identity, expected_sha256=saved["file_sha256"])
    try:
        for data in (memory, disk):
            context = data.context("2023-01-04")
            assert all("field_source_refs" not in row for row in context["history"]["A"])
            manifest = input_manifest(context)
            compact = [s for s in manifest["sources"] if s.get("role") == "market_field_original"]
            assert {s["id"]: s["fields"] for s in compact} == {"a" * 64: ["close"], "b" * 64: ["circ_mv"], "c" * 64: ["historical_membership"]}
            assert len(compact) == 3
            assert manifest["source_resolution_complete"] is False
            unresolved = [s for s in manifest["sources"] if s.get("origin_status")]
            assert len(unresolved) == 1 and unresolved[0]["id"] == "missing-qualification-original"
    finally:
        disk.close()


def test_missing_numeric_field_origin_is_not_reported_as_complete_resolution():
    raw = _raw()
    for row in raw["bars"]:
        del row["field_source_refs"]["circ_mv"]
    try:
        context = Dataset(raw).context("2023-01-04")
    except ResearchBlocked as failure:
        # Rejecting the malformed contract at ingestion is equally safe and
        # avoids ever using a numeric value whose declared origin is missing.
        assert failure.code == "field_origins_missing"
        return
    assert context["history"]["A"][-1]["circ_mv"] == "400"
    # A price response cannot silently stand in for the missing market-cap
    # response just because both numbers are present in one normalized row.
    assert input_manifest(context)["source_resolution_complete"] is False


def test_upload_observed_now_does_not_become_historical_recorded_input():
    original = {"source_ref": "uploaded-original", "published_at": "2023-01-03T16:00:00+08:00",
        "acquired_at": "2026-10-24T10:00:00+08:00", "validated_at": "2026-10-24T10:00:01+08:00",
        "availability_evidence": {"kind": "observed_original_upload", "source_ref": "uploaded-original",
            "available_no_later_than": "2026-10-24T02:00:00Z"}}
    raw = {"evidence_kind": "recorded", "calendar": ["2023-01-03", "2026-10-24"],
        "securities": [{"security_id": "A", "market": "SSE", "membership_status": "known", "list_date": "1999-01-01"}],
        "bars": [{"security_id": "A", "date": "2023-01-03", "close": "10", **original}]}
    data = Dataset(raw)
    assert data.history("A", "2023-01-03", formal=True) == []
    assert len(data.history("A", "2026-10-24", formal=True)) == 1
    invalid = deepcopy(original)
    invalid["availability_evidence"]["available_no_later_than"] = "2023-01-03T16:00:00+08:00"
    with pytest.raises(ResearchBlocked):
        availability_time(invalid, source_ref="uploaded-original")
    with pytest.raises(ResearchBlocked):
        availability_time(original, source_ref="different-original")


def test_ctime_change_without_content_change_cannot_reuse_verified_file_cache(tmp_path, monkeypatch):
    raw = _raw()
    path = tmp_path / "fingerprint.sqlite"
    saved = storage.write_partitioned(path, raw, iter(raw["bars"]))
    first = storage.open_partitioned(path, expected_sha256=saved["file_sha256"], expected_identity=saved["identity"])
    first.close()
    before = path.stat()
    path.chmod(0o600)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert path.stat().st_ctime_ns != before.st_ctime_ns
    original = storage.file_sha256
    calls = []
    def counted(value):
        calls.append(value)
        return original(value)
    monkeypatch.setattr(storage, "file_sha256", counted)
    again = storage.open_partitioned(path, expected_sha256=saved["file_sha256"], expected_identity=saved["identity"])
    try:
        assert len(calls) == 1 and again.statistics["verification_cache_hits"] == 0
        assert again.statistics["decoded_rows"] == len(raw["bars"])
    finally:
        again.close()


def test_returned_verification_summary_cannot_poison_process_cache(tmp_path):
    raw = _raw()
    path = tmp_path / "copied-proof.sqlite"
    saved = storage.write_partitioned(path, raw, iter(raw["bars"]))
    first = storage.open_partitioned(path, expected_sha256=saved["file_sha256"], expected_identity=saved["identity"])
    proof = first.verify()
    proof["row_count"] = 99999
    first.close()
    again = storage.open_partitioned(path, expected_sha256=saved["file_sha256"], expected_identity=saved["identity"])
    try:
        assert again.statistics["verification_cache_hits"] == 1
        assert again.verify()["row_count"] == len(raw["bars"])
    finally:
        again.close()
