"""Replay contracts must distinguish business values from recorded executions."""
from copy import deepcopy
import json

import pytest

from lqw import v04_replay as replay


def provenance():
    # A persisted market invocation, independent of the comparator's field sets.
    return {
        "protocol": "lqw-python-framed-json-v2", "operation": "evaluate",
        "source_sha256": "1" * 64, "input_sha256": "2" * 64,
        "output_sha256": "3" * 64, "helper_sha256": "4" * 64,
        "wire_helper_sha256": "5" * 64, "python": "3.14.8", "executable": "/runtime/python",
        "os": "macOS", "architecture": "arm64", "dependencies": {"stdlib": "3.14.8"},
        "allowed_imports": ["math"], "lifecycle_guard": "macos_kqueue_owner_exit_and_continuous_deadline",
        "process_group": "inherited_task_group", "executor_wall_alarm": True,
        "profile_version": "macos-seatbelt-stdlib-v1", "profile_sha256": "6" * 64,
        "sandbox": "macOS Seatbelt; deprecated API; per-run selfcheck",
        "started_at": "2026-10-25T00:00:00+00:00", "finished_at": "2026-10-25T00:00:01+00:00",
        "elapsed_seconds": 1.0, "input_preparation_seconds": 0.1,
        "resource_profile": "market", "resource_profile_version": "market-framed-v2",
        "input_bytes": 1000, "input_json_items": 100, "request_bytes": 2000,
        "input_bytes_limit": 3 * 1024**3, "input_json_items_limit": 64000000,
        "wire_sha256": "7" * 64, "wire_bytes": 500, "wire_frames": 1,
        "wire_expanded_bytes": 1009, "wire_expanded_bytes_limit": 3 * 1024**3 + 64 * 1024**2,
        "wire_bytes_limit": 256 * 1024**2, "wire_frame_bytes_limit": 1024**2,
        "wire_codec": "zlib-independent-canonical-json-frames-v2",
        "mutable_containers": "independent plain dict/list; bounded immutable str pooling",
        "peak_rss_sampled_bytes": 40000000, "memory_limit_mb": 4096,
        "memory_enforcement": "parent RSS sampling; not an instantaneous kernel limit",
        "rss_poll_seconds": 0.02, "timeout_seconds": 90,
        "timeout_scope": "bounded input validation/encoding frames plus child; deadline checked between frames and by guardian",
        "elapsed_clock": {"basis": "mach_continuous_time", "includes_suspend": True},
        "output_bytes_limit": 1000000, "log_bytes_limit": 65536,
        "cwd": "per-invocation empty temporary directory; no file writes allowed",
        "working_directory": "/tmp/invocation-a", "environment_keys": ["LANG", "PATH", "TZ"],
        "extra_fds_inherited": False, "default_random_seed": 0,
        "wall_clock_hidden": False, "malicious_python_safety_guaranteed": False,
    }


def invocation(phase="new_opportunities"):
    value = {"phase": phase, "provenance": provenance(), "logs": ""}
    if phase == "factor":
        value.update(factor_version="factor-1", date="2026-10-22")
    else:
        value["strategy_version"] = "strategy-1"
    return value


def pair(left, right):
    evidence = replay.new_python_execution_evidence()
    equal = replay.compare_python_runs(left, right, evidence, location={"path": "result.python_runs"})
    replay.finish_python_execution_evidence(evidence, equal)
    return equal, evidence


def result(call=None):
    return {"strategy_version": "strategy-1", "status": "completed", "fills": [],
            "daily": [{"date": "2026-10-22", "evaluation": {
                "python_runs": [invocation() if call is None else call],
                "candidates": [{"security_id": "X", "price": "10", "target_weight": "0.2"}],
                "state": {"seen": 1}, "exit_checks": []}}]}


@pytest.fixture
def saved_readers(monkeypatch):
    monkeypatch.setattr(replay, "validate_result_manifest", lambda *a, **k: None)
    monkeypatch.setattr(replay, "iter_daily_records", lambda store, value: iter(value.get("daily", [])))
    monkeypatch.setattr(replay, "iter_table", lambda store, value, table: iter(value.get(table, [])))


def test_all_133_invocations_keep_raw_differences_and_original_values(saved_readers):
    old = result()
    old["daily"] = [deepcopy(old["daily"][0]) for _ in range(67)]
    for day in old["daily"][1:]:
        day["evaluation"]["python_runs"].append(invocation("position_management"))
    new = deepcopy(old)
    for day in new["daily"]:
        for call in day["evaluation"]["python_runs"]:
            p = call["provenance"]
            p.update(working_directory="/tmp/invocation-b", process_group="private_helper_group",
                     elapsed_seconds=2.0, peak_rss_sampled_bytes=50000000)
            if call["phase"] == "position_management":
                p.update(input_sha256="8" * 64, wire_sha256="9" * 64, wire_bytes=501, request_bytes=2001)
    saved_old, saved_new = deepcopy(old), deepcopy(new)
    evidence = replay.new_python_execution_evidence()
    sections = replay.compare_full_backtest(None, old, new, execution_evidence=evidence)
    assert all(sections.values()) and evidence["business_equal"] and evidence["valid"]
    assert evidence["invocation_counts"] == {"original": 133, "replayed": 133}
    assert len(evidence["invocations"]) == 133
    assert evidence["raw_inputs_equal"] is False and evidence["raw_wire_equal"] is False
    assert evidence["raw_outputs_equal"] is True
    assert evidence["observation_differences_count"] == 133 * 4 + 66 * 4
    assert evidence["invocations"][-1]["location"]["daily_index"] == 66
    assert old == saved_old and new == saved_new
    assert "价格" not in json.dumps(evidence, ensure_ascii=False)
    assert "candidates" not in json.dumps(evidence)


@pytest.mark.parametrize("field,raw_dimension", [
    ("input_sha256", "raw_inputs_equal"), ("output_sha256", "raw_outputs_equal"),
    ("wire_sha256", "raw_wire_equal"),
])
def test_raw_hash_change_never_claims_raw_reproduction(field, raw_dimension):
    old, new = invocation(), invocation()
    new["provenance"][field] = "a" * 64
    equal, evidence = pair([old], [new])
    assert equal and evidence["business_equal"]
    assert evidence[raw_dimension] is False
    item = evidence["invocations"][0]["observations"][field]
    assert item == {"original_present": True, "replayed_present": True,
                    "original": old["provenance"][field], "replayed": "a" * 64, "equal": False}
    assert "不推断其原因" in evidence["interpretation"]


@pytest.mark.parametrize("field,value", [
    ("source_sha256", "a" * 64), ("helper_sha256", "a" * 64),
    ("wire_helper_sha256", "a" * 64), ("profile_sha256", "a" * 64),
    ("profile_version", "other"), ("memory_limit_mb", 8192), ("timeout_seconds", 91),
    ("input_bytes_limit", 10000000), ("dependencies", {"stdlib": "3.15"}),
    ("os", "other"), ("allowed_imports", ["os"]), ("extra_fds_inherited", True),
    ("unknown_protection", "changed"),
])
def test_changed_protection_or_unknown_field_fails_business_contract(saved_readers, field, value):
    old, new = result(), result()
    new["daily"][0]["evaluation"]["python_runs"][0]["provenance"][field] = value
    evidence = replay.new_python_execution_evidence()
    sections = replay.compare_full_backtest(None, old, new, execution_evidence=evidence)
    assert sections["daily_decisions"] is False
    assert sections["python_execution_contract"] is False
    assert evidence["business_equal"] is False


@pytest.mark.parametrize("field", [
    "source_sha256", "helper_sha256", "wire_helper_sha256", "profile_sha256",
    "sandbox", "lifecycle_guard", "executor_wall_alarm", "input_bytes_limit",
    "input_sha256", "output_sha256", "wire_sha256", "started_at", "working_directory",
])
def test_both_sides_missing_required_fields_are_not_complete_evidence(field):
    old, new = invocation(), invocation()
    old["provenance"].pop(field); new["provenance"].pop(field)
    equal, evidence = pair([old], [new])
    assert not equal and not evidence["valid"] and not evidence["stable_contract_equal"]
    assert any("missing:" + field in x for x in evidence["invocations"][0]["validation_errors"].values())


@pytest.mark.parametrize("field,value", [
    ("process_group", "unguarded"), ("process_group", []),
    ("working_directory", 7), ("started_at", "yesterday"),
    ("elapsed_seconds", -1), ("peak_rss_sampled_bytes", True),
    ("input_sha256", "bad"), ("wire_bytes", "500"), ("memory_limit_mb", 0),
])
def test_observation_type_or_layout_corruption_fails_even_on_both_sides(field, value):
    old, new = invocation(), invocation()
    old["provenance"][field] = value; new["provenance"][field] = value
    equal, evidence = pair([old], [new])
    assert not equal and not evidence["valid"]


def test_matching_unknown_field_is_unsupported_not_silently_admitted():
    old, new = invocation(), invocation()
    old["provenance"]["future_policy"] = new["provenance"]["future_policy"] = "same"
    equal, evidence = pair([old], [new])
    assert not equal and not evidence["valid"]


@pytest.mark.parametrize("field,value", [("security_id", "Y"), ("price", "11"), ("target_weight", "0.3")])
def test_business_changes_are_still_detected(saved_readers, field, value):
    old, new = result(), result()
    new["daily"][0]["evaluation"]["candidates"][0][field] = value
    assert replay.compare_full_backtest(None, old, new)["daily_decisions"] is False


def test_state_and_same_named_business_provenance_are_not_observations(saved_readers):
    old, new = result(), result()
    new["daily"][0]["evaluation"]["state"]["seen"] = 2
    assert not replay.compare_full_backtest(None, old, new)["daily_decisions"]
    old, new = result(), result()
    for value in (old, new):
        value["daily"][0]["evaluation"]["state"]["provenance"] = {"elapsed_seconds": 1}
    new["daily"][0]["evaluation"]["state"]["provenance"]["elapsed_seconds"] = 2
    assert not replay.compare_full_backtest(None, old, new)["daily_decisions"]


def test_lot_identity_mapping_preserves_business_binding(saved_readers):
    old, new = result(), result()
    for value, prefix in ((old, "old"), (new, "new")):
        value["fills"] = [{"side": "buy", "lot_id": prefix + "-1"}, {"side": "buy", "lot_id": prefix + "-2"}]
        value["daily"][0]["evaluation"]["exit_checks"] = [
            {"lot_id": prefix + "-1", "quantity": 100}, {"lot_id": prefix + "-2", "quantity": 200}]
    assert all(replay.compare_full_backtest(None, old, new).values())
    checks = new["daily"][0]["evaluation"]["exit_checks"]
    checks[0]["lot_id"], checks[1]["lot_id"] = checks[1]["lot_id"], checks[0]["lot_id"]
    assert not replay.compare_full_backtest(None, old, new)["daily_decisions"]


def test_missing_invocation_and_later_difference_are_both_reported():
    old = [invocation(), invocation("position_management"), invocation()]
    new = deepcopy(old[:2]); new[-1]["provenance"]["output_sha256"] = "a" * 64
    equal, evidence = pair(old, new)
    assert not equal and len(evidence["invocations"]) == 3
    assert evidence["invocation_counts"] == {"original": 3, "replayed": 2}
    assert evidence["raw_outputs_equal"] is False


def test_factor_top_level_and_strategy_diagnostic_invocations(saved_readers):
    old, new = invocation("factor"), invocation("factor")
    new["provenance"]["working_directory"] = "/tmp/new"
    equal, evidence = pair([old], [new])
    assert equal and evidence["available"] and evidence["invocation_counts"]["original"] == 1
    a, b = result(), result()
    a["strategy_factor_diagnostics"] = [{"python_runs": [old]}]
    b["strategy_factor_diagnostics"] = [{"python_runs": [new]}]
    evidence = replay.new_python_execution_evidence()
    assert all(replay.compare_full_backtest(None, a, b, execution_evidence=evidence, variant_index=2).values())
    assert len(evidence["invocations"]) == 2
    assert evidence["invocations"][-1]["location"]["variant_index"] == 2
    assert evidence["invocations"][-1]["location"]["layer_index"] == 0
    b["strategy_factor_diagnostics"][0]["python_runs"][0]["provenance"]["helper_sha256"] = "a" * 64
    assert not all(replay.compare_full_backtest(None, a, b).values())


def test_native_history_without_python_keeps_original_behavior(saved_readers):
    old, new = result(), result()
    for value in (old, new):
        value["daily"][0]["evaluation"].pop("python_runs")
    evidence = replay.new_python_execution_evidence()
    assert all(replay.compare_full_backtest(None, old, new, execution_evidence=evidence).values())
    assert evidence["available"] is False and evidence["valid"] is True
    assert evidence["raw_inputs_equal"] is None and evidence["invocations"] == []


@pytest.mark.parametrize("field,value", [
    ("lifecycle_guard", "disabled"), ("sandbox", "disabled"),
    ("profile_version", "unsupported"),
    ("elapsed_clock", {"basis": "wall_clock", "includes_suspend": True}),
])
def test_same_unsupported_protection_on_both_sides_is_invalid(field, value):
    old, new = invocation(), invocation()
    old["provenance"][field] = new["provenance"][field] = value
    equal, evidence = pair([old], [new])
    assert not equal and not evidence["valid"]


@pytest.mark.parametrize("remove", [False, True])
def test_saved_python_definition_rejects_both_empty_or_missing_call_lists(saved_readers, remove):
    class SavedStrategy:
        def get_document(self, identity):
            return {"definition": {"kind": "python", "factor_layers": []}}
    old, new = result(), result()
    for value in (old, new):
        evaluation = value["daily"][0]["evaluation"]
        evaluation["scan_started"] = True
        if remove:
            evaluation.pop("python_runs")
        else:
            evaluation["python_runs"] = []
    evidence = replay.new_python_execution_evidence()
    sections = replay.compare_full_backtest(SavedStrategy(), old, new, execution_evidence=evidence)
    assert not sections["daily_decisions"] and not sections["python_execution_contract"]
    assert evidence["available"] and not evidence["valid"]
    assert evidence["invocation_counts_complete"] is False


def test_unpaired_factor_layer_is_enumerated_and_marked_incomplete(saved_readers):
    old, new = result(), result()
    old["strategy_factor_diagnostics"] = [{"python_runs": [invocation("factor")]}]
    new["strategy_factor_diagnostics"] = []
    evidence = replay.new_python_execution_evidence()
    sections = replay.compare_full_backtest(None, old, new, execution_evidence=evidence)
    assert not sections["factor_layer_count"]
    assert evidence["invocation_counts"] == {"original": 2, "replayed": 1}
    assert len(evidence["invocations"]) == 2 and not evidence["invocation_counts_complete"]
    assert evidence["invocations"][-1]["location"]["layer_index"] == 0


def test_python_factor_study_layer_cannot_omit_both_invocation_histories(saved_readers):
    old, new = result(), result()
    for value in (old, new):
        value["strategy_factor_diagnostics"] = [{"factor": {"kind": "python", "version": "factor-1"}, "python_runs": []}]
    evidence = replay.new_python_execution_evidence()
    assert not all(replay.compare_full_backtest(None, old, new, execution_evidence=evidence).values())
    assert not evidence["valid"] and not evidence["invocation_counts_complete"]


def service_replay(monkeypatch, kind, old_result, new_result, factor=None):
    from types import SimpleNamespace
    from lqw import v04_service as service
    identity = {"source_sha256": "build", "python": "3", "sqlite": "3", "architecture": "arm64"}
    payload = {"type": kind, "dataset_id": "data", "strategy_id": "strategy", "replay_of": "old",
               "study": {"start_date": "2026-10-22", "end_date": "2026-10-22"}, "factor": factor or {}}
    original = {"id": "old", "result": old_result, "request": deepcopy(payload), "provenance": identity}
    monkeypatch.setattr(service, "document", lambda store, key, expected: original if key == "old" else {"definition": {}})
    monkeypatch.setattr(service, "load_dataset", lambda *args: object())
    monkeypatch.setattr(service, "_reviewed_dataset", lambda *args: SimpleNamespace(calendar=["2026-10-22"], data={"bars": []}))
    monkeypatch.setattr(service, "compare", lambda *args, **kwargs: deepcopy(new_result))
    monkeypatch.setattr(service, "factor_study", lambda *args, **kwargs: deepcopy(new_result))
    monkeypatch.setattr(service, "research_attempts", lambda *args, **kwargs: {})
    monkeypatch.setattr(service, "build_identity", lambda: identity)
    class MemoryStore:
        def get_document(self, identity):
            raise KeyError(identity)
        def publish_result(self, *args, **kwargs):
            pass
    return service.research_task(MemoryStore(), {"id": "new", "payload": payload})["replay_comparison"]


def test_service_does_not_truncate_an_unpaired_variant(saved_readers, monkeypatch):
    old = {"status": "completed", "results": [result()]}
    new = {"status": "completed", "results": []}
    compared = service_replay(monkeypatch, "compare", old, new)
    evidence = compared["python_execution_evidence"]
    assert not compared["sections_equal"]["variant_count"]
    assert evidence["invocation_counts"] == {"original": 1, "replayed": 0}
    assert not evidence["invocation_counts_complete"] and not evidence["valid"]
    assert evidence["invocations"][0]["location"]["variant_index"] == 0


def test_service_factor_definition_rejects_both_missing_python_histories(saved_readers, monkeypatch):
    value = {"status": "completed", "factor": {"kind": "python", "version": "factor-1"}, "rows": []}
    compared = service_replay(monkeypatch, "factor", value, value, {"kind": "python"})
    assert compared["sections_equal"]["python_execution_contract"] is False
    assert compared["python_execution_evidence"]["available"] is True
    assert compared["python_execution_evidence"]["valid"] is False


def test_service_factor_reports_its_real_invocation(saved_readers, monkeypatch):
    old = {"status": "completed", "factor": {"kind": "python", "version": "factor-1"},
           "rows": [], "python_runs": [invocation("factor")]}
    new = deepcopy(old); new["python_runs"][0]["provenance"]["input_sha256"] = "a" * 64
    compared = service_replay(monkeypatch, "factor", old, new, {"kind": "python"})
    evidence = compared["python_execution_evidence"]
    assert all(compared["sections_equal"].values()) and evidence["valid"]
    assert evidence["invocation_counts"] == {"original": 1, "replayed": 1}
    assert evidence["raw_inputs_equal"] is False
