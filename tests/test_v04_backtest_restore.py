"""Small isolated counterexamples for the single synchronous restore path."""
from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store, canonical
from lqw import v04_objects as objects, v04_service as service, v04_execution as execution
from test_v04_day_manifest_sharing import sample, store_wire, stored_body
from test_v04_objects_summary_v2 import legacy_summary
from test_v04_adversarial import service_fixture, momentum, research_registration


def saved(tmp_path, wire=2):
    store = Store(tmp_path)
    full = sample()
    reference = objects.write_object(store, full) if wire == 2 else store_wire(store, full)
    assert reference["format"] == "v04-day-object-" + str(wire)
    return store, full, reference, objects.prepared_summary(full)


@pytest.mark.parametrize("wire,summary_version", [(1, 1), (1, 2), (2, 1), (2, 2)])
def test_restore_keeps_both_formats_and_legacy_summaries_exact(tmp_path, monkeypatch, wire, summary_version):
    store, full, reference, summary = saved(tmp_path, wire)
    if summary_version == 1:
        summary = legacy_summary(full)
    expected = objects.prepared_summary(full)
    calls = []
    original = objects._object_identity
    def counted(value):
        calls.append(id(value))
        return original(value)
    monkeypatch.setattr(objects, "_object_identity", counted)
    daily = objects.DailyRecords(store)
    restored = daily.restore(summary, reference)
    assert canonical(restored) == canonical(full)
    assert daily.entries == [{"date": full["date"], "record_ref": reference, "summary": expected}]
    assert len(calls) == (1 if wire == 2 else 0)
    assert restored["evaluation"]["state"] == full["evaluation"]["state"]


@pytest.mark.parametrize("field", ["hash", "bytes", "rowcount", "date", "state_present", "missing_state_present", "version"])
def test_restore_rejects_every_saved_summary_change_before_append(tmp_path, field):
    store, full, reference, summary = saved(tmp_path)
    if field == "hash": summary["object_sha256"] = "0" * 64
    elif field == "bytes": summary["object_bytes"] += 1
    elif field == "rowcount": summary["draft"]["row_counts"]["orders"] = 1
    elif field == "date": summary["date"] = "2012-12-17"
    elif field == "state_present": summary["evaluation"]["state_present"] = False
    elif field == "missing_state_present": summary["evaluation"].pop("state_present")
    else: summary["summary_schema_version"] = "v04-day-summary-999"
    daily = objects.DailyRecords(store)
    with pytest.raises(ResearchBlocked): daily.restore(summary, reference)
    assert daily.entries == []


@pytest.mark.parametrize("attack", ["missing", "hash", "bytes", "other_record"])
def test_restore_rejects_missing_or_mismatching_reference(tmp_path, attack):
    store, full, reference, summary = saved(tmp_path)
    if attack == "missing": reference = None
    elif attack == "hash": reference["object_sha256"] = "1" * 64
    elif attack == "bytes": reference["object_bytes"] -= 1
    else:
        full["evaluation"]["state"]["preserve"][0] = 99
        reference = objects.write_object(store, full)
    daily = objects.DailyRecords(store)
    with pytest.raises(ResearchBlocked): daily.restore(summary, reference)
    assert daily.entries == []


@pytest.mark.parametrize("attack", ["missing_shard", "damaged_shard", "missing_shared_target", "resigned_changed_manifest"])
def test_restore_still_reads_and_rejects_corrupt_shared_components(tmp_path, attack):
    store, full, reference, summary = saved(tmp_path)
    if attack in {"missing_shard", "damaged_shard"}:
        table = reference["detail_refs"]["tables"]["object_parts"]
        shard = store.root / "research-details" / reference["detail_refs"]["manifest_id"] / table["files"][0]["path"]
        if attack == "missing_shard":
            shard.unlink()
        else:
            raw = bytearray(shard.read_bytes())
            raw[len(raw) // 2] ^= 1
            shard.chmod(0o600)  # This synthetic sealed fixture only.
            shard.write_bytes(raw)
    else:
        packed = stored_body(store, reference)
        if attack == "missing_shared_target":
            packed["body"]["draft"].pop("input_manifest")
        else:
            packed["body"]["input_manifest"]["sources"][0]["id"] = "forged"
        reference = store_wire(store, packed, complete=full)
    daily = objects.DailyRecords(store)
    with pytest.raises(ValueError): daily.restore(summary, reference)
    assert daily.entries == []


def test_inline_legacy_record_uses_original_write_and_verify_path(tmp_path):
    store = Store(tmp_path)
    full = {"date": "2012-12-14", "evaluation": {"state": {"n": 7}, "status": "ready"}}
    daily = objects.DailyRecords(store)
    restored = daily.restore(full, None)
    assert restored == full and len(daily) == 1
    assert daily.entries[0]["summary"] == objects.prepared_summary(full)
    assert objects.read_object(store.root, daily.entries[0]["record_ref"]) == full


def test_mutating_returned_full_cannot_reuse_identity_or_poison_saved_metadata(tmp_path):
    store, full, reference, summary = saved(tmp_path)
    daily = objects.DailyRecords(store)
    restored = daily.restore(summary, reference)
    before = deepcopy(daily.entries)
    summary["date"] = "forged"
    reference["object_sha256"] = "0" * 64
    restored["evaluation"]["state"]["preserve"][0] = 999
    restored["input_manifest"]["sources"][0]["id"] = "changed"
    assert daily.entries == before
    with pytest.raises(ResearchBlocked): daily.append(restored, before[0]["record_ref"])
    with pytest.raises(ResearchBlocked): objects.validate_summary(restored, before[0]["summary"])
    with pytest.raises(TypeError): daily.restore(before[0]["summary"], before[0]["record_ref"], trusted=True)
    assert daily.entries == before


def test_uninterrupted_and_external_resume_keep_state_account_and_report(tmp_path, monkeypatch):
    original = service
    raw = service_fixture(count=8)
    study = research_registration(raw)
    study.update(start_date=raw["calendar"][2], end_date=raw["calendar"][5], execution_observation_end=raw["calendar"][6])
    spec = momentum()
    spec.update(kind="python", source='''def evaluate(context, parameters, state):
    if context["phase"] == "position_management":
        return {"exits": [], "state": state}
    assert all(row["date"] <= context["date"] for rows in context["history"].values() for row in rows)
    return {"candidates": [{"security_id": sid, "target_weight": "0.2", "score": "1"} for sid in context["securities"]],
            "state": {"n": state.get("n", 0) + 1, "last_date": context["date"]}}
''')
    whole, interrupted = Store(tmp_path / "whole"), Store(tmp_path / "interrupted")
    strategy = original.save_strategy(whole, spec)["definition"]
    service.save_strategy(interrupted, spec)
    expected = original.backtest(whole, original.Dataset(raw), strategy, study, account_id="synthetic-resume", initial_cash="10000", stream_details=True)
    original_add = interrupted.add_document
    checkpoint_count = 0
    def stop_after_two(kind, payload, identity=None):
        nonlocal checkpoint_count
        result = original_add(kind, payload, identity)
        if kind == "v04_backtest_step":
            checkpoint_count += 1
            if checkpoint_count == 2:
                raise RuntimeError("after second complete checkpoint")
        return result
    monkeypatch.setattr(interrupted, "add_document", stop_after_two)
    with pytest.raises(RuntimeError, match="second complete checkpoint"):
        service.backtest(interrupted, service.Dataset(raw), strategy, study, account_id="synthetic-resume", initial_cash="10000", stream_details=True)
    reopened = Store(interrupted.root)
    restore_dates = []
    original_restore = objects.DailyRecords.restore
    def observed_restore(self, summary, reference):
        restore_dates.append(summary["date"])
        return original_restore(self, summary, reference)
    monkeypatch.setattr(objects.DailyRecords, "restore", observed_restore)
    actual = service.backtest(reopened, service.Dataset(raw), strategy, study, account_id="synthetic-resume", initial_cash="10000", stream_details=True)
    assert restore_dates == raw["calendar"][2:4]
    for key in ("status", "economic_account", "metrics", "fills", "timeline", "equity_curve", "time_validation", "coverage", "execution_constraints", "strategy_factor_diagnostics"):
        assert actual[key] == expected[key], key
    expected_daily = list(objects.iter_daily_records(whole, expected))
    actual_daily = list(objects.iter_daily_records(reopened, actual))
    def stable_evaluation(record):
        value = deepcopy(record["evaluation"])
        # Fresh Python runs legitimately have distinct measurements/locations.
        # Keep all source/input/output identities, decisions and strategy state.
        for run in value.get("python_runs", []):
            provenance = run.get("provenance", {})
            for key in ("started_at", "finished_at", "elapsed_seconds", "input_preparation_seconds",
                        "peak_rss_sampled_bytes", "working_directory"):
                provenance.pop(key, None)
        return value
    assert [stable_evaluation(r) for r in actual_daily] == [stable_evaluation(r) for r in expected_daily]
    version = strategy["version"]
    assert [r["evaluation"]["state"]["entry_by_version"][version]["n"] for r in actual_daily] == [1, 2, 3, 4]
    assert len(reopened.documents("v04_account_event")) == len(whole.documents("v04_account_event"))
    before = execution.get_account(reopened, "synthetic-resume")
    repeated = service.backtest(reopened, service.Dataset(raw), strategy, study, account_id="synthetic-resume", initial_cash="10000", stream_details=True)
    assert execution.get_account(reopened, "synthetic-resume") == before
    assert repeated["metrics"] == actual["metrics"] and repeated["fills"] == actual["fills"]
