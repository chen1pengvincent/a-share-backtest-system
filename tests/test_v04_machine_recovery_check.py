"""Counterexamples for a read-only evidence checker; no actual OS transition."""
from copy import deepcopy
import hashlib
import importlib.util
from pathlib import Path

import pytest

from lqw.store import Store

spec = importlib.util.spec_from_file_location("machine_recovery_check", Path(__file__).parents[1] / "scripts/v04_readiness_machine_recovery_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def snapshots(mode="sleep"):
    before = {"mode":mode,"workspace":"/test-workspace",
        "clocks":{"observed_at":"2026-10-24T08:00:00+00:00","boot_time":{"seconds":1},"mach_continuous_time":100,"mach_absolute_time":100},
        "runtime":{"verified":True,"manifest_sha256":"fixed"},
        "launch_agent":{"sha256":"same","current":{"loaded":True}},
        "database":{"instance_id":"same","integrity":["ok"],"all_document_hashes_valid":True,
            "documents":{"step-1":{"sha256":"old"}},"file_catalog":{"part":{"sha256":"file"}},
            "target_checkpoints":{"step-1":{"sha256":"old"}},
            "metadata":{"v04_scheduler_monitor_status":{"checked_at":"2026-10-24T08:00:00+00:00"}},
            "schedule_records":[],"verified_retry_lineage":[{"id":"task-one","status":"running"}]}}
    after = deepcopy(before)
    after["clocks"].update(observed_at="2026-10-24T08:02:00+00:00",mach_continuous_time=220,mach_absolute_time=130)
    after["database"]["metadata"]["v04_scheduler_monitor_status"]["checked_at"]="2026-10-24T08:01:59+00:00"
    after["database"]["target_checkpoints"]["step-2"]={"sha256":"new"}
    if mode=="reboot":
        after["clocks"]["boot_time"]={"seconds":2}
        after["database"]["verified_retry_lineage"][0]["status"]="interrupted"
    return before,after


def test_reboot_preservation_is_not_misreported_as_automatic_resumption():
    before,after=snapshots("reboot")
    result=check.comparison(before,after,"reboot")
    assert result["status"]=="needs_manual_retry" and result["manual_retry_required"]
    assert result["observed_suspended_seconds"] is None


def test_sleep_requires_actual_clock_difference_and_unchanged_old_work():
    before,after=snapshots()
    assert check.comparison(before,after,"sleep")["status"]=="passed"
    after["clocks"]["mach_absolute_time"]=220
    assert check.comparison(before,after,"sleep")["status"]=="incomplete_or_failed"
    after["clocks"]["mach_absolute_time"]=130
    after["database"]["documents"]["step-1"]["sha256"]="changed"
    result=check.comparison(before,after,"sleep")
    assert result["status"]=="incomplete_or_failed" and result["changed_old_documents"]==["step-1"]


def test_new_duplicate_daily_dispatch_or_different_runtime_fails():
    before,after=snapshots()
    row={"kind":"v04_schedule_dispatch","task_kind":"v04_daily","schedule_id":"s","date":"2026-10-26"}
    after["database"]["schedule_records"]=[dict(row,id="one"),dict(row,id="two")]
    assert not check.comparison(before,after,"sleep")["checks"]["no_new_duplicate_daily_dispatch"]
    after["database"]["schedule_records"]=[]
    after["runtime"]["manifest_sha256"]="other-code"
    assert check.comparison(before,after,"sleep")["status"]=="incomplete_or_failed"


def test_snapshot_reads_payload_bytes_and_does_not_trust_stored_hash(tmp_path):
    store=Store(tmp_path/"workspace")
    saved=store.add_document("v04_factor_step",{"signature":{"checkpoint_id":"root"},"date":"2026-10-23"},"one")
    with store.connect() as db:
        db.execute("UPDATE documents SET payload=? WHERE id=?", ('{"changed":true}',saved["id"]))
    before=hashlib.sha256(store.path.read_bytes()).hexdigest()
    snapshot=check.database_snapshot(store.root,None)
    assert snapshot["integrity"]==["ok"] and not snapshot["all_document_hashes_valid"]
    assert not snapshot["documents"]["one"]["hash_matches"]
    assert hashlib.sha256(store.path.read_bytes()).hexdigest()==before
