"""Rehash retained originals and audit the narrow clock-format repair."""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
import gzip
import hashlib
import json
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.v04_ingestion import _suspension

OUT = ROOT / "evidence/v04-readiness/suspension-time-independent-v1"
BASE = ROOT / "evidence/v04-readiness/final-missing-classification-independent-v1"
PROBE = ROOT / "evidence/v04-readiness/priced-suspension-root-causes-readonly-v1/time-format-report.json"
TESTS = ["tests/test_v04_suspension_time_adversarial_independent.py",
         "tests/test_v04_suspension_conflicts.py",
         "tests/test_v04_suspension_adversarial_independent.py",
         "tests/test_v04_readiness_official_suspension.py",
         "tests/test_v04_ingestion.py"]
EXPECTED = {
    ("600200.SH", "2025-12-09"): False,
    ("001237.SZ", "2026-05-22"): False,
    ("600421.SH", "2026-06-01"): True,
    ("600599.SH", "2026-06-01"): True,
    ("600696.SH", "2026-06-01"): False,
    ("600193.SH", "2026-06-08"): True,
    ("600608.SH", "2026-06-08"): True,
    ("605081.SH", "2026-06-08"): True,
    ("001399.SZ", "2026-06-26"): False,
    ("002898.SZ", "2026-06-26"): True,
    ("001248.SZ", "2026-07-02"): False,
    ("301583.SZ", "2026-07-10"): True,
    ("601091.SH", "2026-09-21"): True,
    ("001246.SZ", "2026-09-30"): False,
}


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(name, value):
    path = OUT / name
    with path.open("x") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return {"path": str(path), "sha256": sha(path)}


def positive(record):
    for field in ("open", "high", "low", "close", "vol", "amount"):
        try:
            number = Decimal(str(record.get(field)))
        except (InvalidOperation, ValueError, TypeError):
            continue
        if number.is_finite() and number > 0:
            return True
    return False


def main():
    start = time.monotonic()
    OUT.mkdir(exist_ok=False)
    snapshot_path = ROOT / "evidence/v04-readiness/runtime-final-candidate-v3-source.json"
    snapshot = json.loads(snapshot_path.read_text())
    bindings = snapshot["build_identity"]["files"]
    source_before = {rel: sha(ROOT / rel) for rel in bindings}
    delta = [rel for rel, digest in bindings.items() if source_before[rel] != digest]
    assert delta == ["lqw/v04_ingestion.py"], delta
    tracked = [BASE / "priced-suspension-cohort.jsonl.gz", BASE / "read-originals.json",
               BASE / "report.json", PROBE, snapshot_path, Path(__file__),
               ROOT / "scripts/v04_readiness_build_dataset.py", *[ROOT / x for x in TESTS]]
    inputs_before = {str(p): sha(p) for p in tracked}
    assert inputs_before[str(PROBE)] == "0cd64ab6bf813e395cbf2f523a26f78b27a6ee375921516b6818248ddebd6438"
    assert inputs_before[str(BASE / "priced-suspension-cohort.jsonl.gz")] == "a55add5fdfbeb27666b75c152cc2d97a7c1a9f29ac8dc339e2aa2f9ac96d4652"
    cohort = [json.loads(line) for line in gzip.open(BASE / "priced-suspension-cohort.jsonl.gz", "rt")]
    assert len(cohort) == 782
    assert len({(x["security_id"], x["date"]) for x in cohort}) == 782
    assert Counter(x["baseline_suspension"] for x in cohort) == {True: 732, None: 50}
    assert all(x["official_resolution"] is None and x["suspended"] is None for x in cohort)
    metadata = {x["body_sha256"]: x for x in json.loads((BASE / "read-originals.json").read_text())}
    required = {p["body_sha256"] for x in cohort for p in x["per_original_states"]}
    required |= {ref for x in cohort for ref in x["daily_original_refs"]}
    targets = {(x["provider_code"], x["date"].replace("-", "")) for x in cohort}
    original_hashes, originals, rows_by_ref = {}, [], {}
    for ref in sorted(required):
        meta = metadata[ref]
        assert meta["api"] in {"suspend_d", "daily"}
        for field in ("body", "receipt"):
            path = meta[field + "_path"]
            original_hashes[path] = sha(path)
            assert original_hashes[path] == meta[field + "_sha256"]
        wire = json.loads(Path(meta["body_path"]).read_text())
        receipt = json.loads(Path(meta["receipt_path"]).read_text())
        assert type(wire["code"]) is int and wire["code"] == 0
        assert wire["data"].get("has_more") is False
        assert receipt["body_sha256"] == ref
        assert receipt["call"]["api"] == meta["api"]
        assert receipt["call"]["params"] == meta["params"]
        result = receipt["result"]
        assert result["accepted"] is True and result["at_limit"] is False
        assert type(result["http_status"]) is int and result["http_status"] == 200
        assert type(result["business_code"]) is int and result["business_code"] == 0
        assert result["response_sha256"] == ref
        fields, items = wire["data"]["fields"], wire["data"]["items"]
        assert len(fields) == len(set(fields))
        assert len(items) == meta["row_count"] == result["row_count"]
        assert len(items) < receipt["call"]["limit"]
        assert all(len(item) == len(fields) for item in items)
        records = [dict(zip(fields, item)) for item in items]
        assert records == result["rows"]
        selected = defaultdict(list)
        for record in records:
            key = (record.get("ts_code"), record.get("trade_date"))
            if key in targets:
                selected[key].append(record)
        rows_by_ref[ref] = selected
        originals.append(meta)
    cases, changed, raw_counts, final_counts = [], [], Counter(), Counter()
    for item in cohort:
        key = (item["provider_code"], item["date"])
        wire_key = (key[0], key[1].replace("-", ""))
        observations = []
        assert item["per_original_states"] and item["daily_original_refs"]
        old_states = set()
        for observation in item["per_original_states"]:
            ref = observation["body_sha256"]
            actual = rows_by_ref[ref][wire_key]
            assert actual == observation["rows"]
            before = deepcopy(actual)
            new = _suspension(actual)
            assert actual == before
            old = (observation["state"], observation["opening_blocked"])
            old_states.add(old)
            observations.append({"body_sha256": ref, "original_rows": actual,
                                 "prior_parser_result": old, "current_parser_result": new})
        old_aggregate = next(iter(old_states)) if len(old_states) == 1 else (None, True)
        assert old_aggregate[0] is item["baseline_suspension"]
        current_states = {tuple(x["current_parser_result"]) for x in observations}
        new_aggregate = next(iter(current_states)) if len(current_states) == 1 else (None, True)
        daily = [record for ref in item["daily_original_refs"] for record in rows_by_ref[ref][wire_key]]
        assert daily and any(positive(record) for record in daily)
        assert item["positive_original_price_or_trade"] is True
        final = (None, new_aggregate[1]) if new_aggregate[0] is True else new_aggregate
        raw_counts[str(new_aggregate[0])] += 1
        final_counts[str(final[0])] += 1
        row = {"provider_code": key[0], "security_id": item["security_id"], "date": key[1],
               "observations": observations, "daily_original_refs": item["daily_original_refs"],
               "positive_price_or_trade_reverified": True, "prior_raw_aggregate": old_aggregate,
               "current_raw_aggregate": new_aggregate, "current_after_price_conflict": final}
        cases.append(row)
        if any(x["prior_parser_result"] != x["current_parser_result"] for x in observations):
            changed.append(row)
            assert key in EXPECTED and new_aggregate == (False, EXPECTED[key])
            assert old_aggregate == (None, True) and final == new_aggregate
        else:
            assert key not in EXPECTED
            assert final[0] is None
    assert {(x["provider_code"], x["date"]) for x in changed} == set(EXPECTED)
    assert raw_counts == {"True": 732, "None": 36, "False": 14}
    assert final_counts == {"None": 768, "False": 14}
    for key in [("688607.SH", "2021-02-01"), ("603056.SH", "2026-01-09")]:
        control = next(x for x in cases if (x["provider_code"], x["date"]) == key)
        assert control["current_raw_aggregate"] == (None, True)
    cases_artifact = save("cases.json", cases)
    originals_artifact = save("originals.json", originals)
    source_artifact = save("source-bindings.json", source_before)
    temp_root = tempfile.mkdtemp(prefix="lqw-suspension-time-independent-")
    command = [sys.executable, "-m", "pytest", "-q", "--basetemp", temp_root + "/pytest",
               "--junitxml", str(OUT / "pytest.xml"), *TESTS]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    (OUT / "pytest.log").write_text(result.stdout + result.stderr)
    assert result.returncode == 0, result.stdout + result.stderr
    source_after = {rel: sha(ROOT / rel) for rel in bindings}
    inputs_after = {str(p): sha(p) for p in tracked}
    originals_after = {p: sha(p) for p in original_hashes}
    assert source_before == source_after
    assert inputs_before == inputs_after
    assert original_hashes == originals_after
    report = {
        "schema": "v04-suspension-time-independent-1", "status": "passed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "duration_seconds": time.monotonic() - start, "network_calls": 0,
        "production_source_changes_since_candidate_v3": delta,
        "source_changes_during_audit": [], "input_or_original_changes_during_audit": [],
        "current_ingestion_sha256": source_before["lqw/v04_ingestion.py"],
        "inputs_before_and_after_equal": inputs_before,
        "summary": {"retained_cohort": 782, "suspension_observations": sum(len(x["observations"]) for x in cases),
                    "verified_unique_originals": len(originals),
                    "verified_originals_by_api": dict(Counter(x["api"] for x in originals)),
                    "only_expected_cases_changed": 14,
                    "opening_blocked_in_changed_cases": dict(Counter(str(x["current_raw_aggregate"][1]) for x in changed)),
                    "raw_parser_after": dict(raw_counts), "after_positive_price_conflict_check": dict(final_counts),
                    "malformed_controls_still_unknown": 2},
        "test_command": command, "test_exit_code": result.returncode,
        "pytest_stdout": result.stdout, "pytest_log_sha256": sha(OUT / "pytest.log"),
        "pytest_xml_sha256": sha(OUT / "pytest.xml"),
        "artifacts": [cases_artifact, originals_artifact, source_artifact],
        "limits": ["Recomputed only the retained 782-case cohort; this is not the final full-market conversion.",
                   "The 732 full-day/positive-price conflicts and 36 unresolved cases remain unknown.",
                   "A partial-day status with opening_blocked false does not independently grant trading eligibility.",
                   "No original, prior report, interrupted experiment or production source was edited."]}
    artifact = save("report.json", report)
    print(json.dumps({**artifact, "summary": report["summary"], "pytest": result.stdout}, ensure_ascii=False))


if __name__ == "__main__":
    main()
