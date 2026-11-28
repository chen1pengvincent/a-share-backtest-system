"""Read persisted frozen recovery evidence without re-running tasks or opening Keychain.

This is a separate verification path run by the primary agent, not a claim of
new approval by another reviewer. The original independent report is retained.
"""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    evidence = ROOT / "evidence/round2"
    report_path = evidence / "final-recovery-smoke.json"
    report = json.loads(report_path.read_text())
    manifest_path = ROOT / "dist/Local Quant Workbench.app/Contents/Resources/build-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    assert report["status"] == "passed"
    assert report["expected_source_sha256"] == report["package_source_sha256"] == manifest["source_sha256"] == build_identity()["source_sha256"]
    workspace = Path(report["workspace"])
    checks = {row["name"]: row for row in report["checks"]}
    expected_states = {"normal_packaged_reference": "passed", "duplicate_worker_lock": "passed",
        "running_task_cancel": "cancelled", "hard_timeout": "interrupted", "orphan_retains_lock": "passed",
        "crash_recovery_without_replay": "interrupted", "normal_reference_after_restart": "passed",
        "corrupted_import_refused": "failed", "final_source_package_run_identity": "passed"}
    assert {key: row["status"] for key, row in checks.items()} == expected_states
    steps = report["steps"]
    restart = [row for row in steps if row["label"].startswith("restart_after_orphan_deadline-")]
    assert len(restart) == checks["crash_recovery_without_replay"]["restart_attempts"] >= 1
    assert [row["label"] for row in restart] == ["restart_after_orphan_deadline-" + str(i) for i in range(len(restart))]
    assert [row["exit_code"] for row in restart] == [2] * (len(restart)-1) + [0]
    fixed = {"frozen_demo": 0, "normal_packaged_reference": 0, "cancel_owner": 0,
        "duplicate_worker_during_live_task": 2, "hard_timeout_owner": 0, "crash_owner": -9,
        "replacement_while_orphan_holds_lock": 2, "normal_reference_after_restart": 0,
        "export_for_corruption_fixture": 0, "reject_corrupted_import": 0}
    assert {row["label"]: row["exit_code"] for row in steps if row not in restart} == fixed
    assert len(steps) == len(fixed) + len(restart)
    asset, = [name for name in manifest["frontend_files"] if name.startswith("assets/index-") and name.endswith(".js")]
    bundled = []
    for name, digest in manifest["frontend_files"].items():
        assert sha(manifest_path.parent / "web" / name) == sha(ROOT / "web/dist" / name) == digest
        bundled.append({"path": name, "sha256": digest, "bundled_and_build_bytes_match": True})
    markers = []
    for path in sorted((workspace / "recovery-fixtures").glob("*.json")):
        marker = json.loads(path.read_text())
        assert marker["packaged"] is True and marker["executable"] == str(manifest_path.parents[1] / "MacOS/LocalQuantWorkbench")
        assert marker["ppid"] in {row["pid"] for row in steps}
        markers.append({"path": str(path), "sha256": sha(path), **{key: marker[key] for key in ("pid", "ppid", "packaged")}})
    assert len(markers) == 3
    assert {row["pid"] for row in markers} == {checks[name]["child_pid"] for name in ("running_task_cancel", "hard_timeout", "orphan_retains_lock")}
    pids = {row["pid"] for row in steps} | {row["pid"] for row in markers}
    present, inaccessible = [], []
    for pid in sorted(pids):
        try:
            os.kill(pid, 0)
            present.append(pid)
        except ProcessLookupError:
            pass
        except PermissionError:
            inaccessible.append(pid)
    assert not present and not inaccessible
    with closing(sqlite3.connect((workspace / "workspace.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        assert db.execute("PRAGMA integrity_check").fetchall()[0][0] == "ok"
        tasks = [dict(row) for row in db.execute("SELECT id,kind,status,result,error,started_at FROM tasks ORDER BY created_at")]
        assert not any(row["status"] in {"running", "queued", "cancelling"} for row in tasks)
        assert {row["kind"] for row in tasks} <= {"demo", "backtest", "export", "import", "daily"}
        sentinels = [row for row in tasks if row["kind"] == "daily"]
        assert len(sentinels) == 2 and all(row["status"] == "cancelled" and row["started_at"] is None for row in sentinels)
        by_id = {row["id"]: row for row in tasks}
        run_rows = db.execute("SELECT id,payload,payload_sha256 FROM documents WHERE kind='run'").fetchall()
        expected_ids = {checks[name]["run_id"] for name in ("normal_packaged_reference", "normal_reference_after_restart")}
        assert {row["id"] for row in run_rows} == expected_ids
        runs = []
        for row in run_rows:
            assert hashlib.sha256(row["payload"].encode()).hexdigest() == row["payload_sha256"]
            payload = json.loads(row["payload"])
            assert payload["provenance"] == manifest and payload["evidence"] == "synthetic"
            runs.append({"id": row["id"], "payload_sha256": row["payload_sha256"], "source_sha256": manifest["source_sha256"],
                "packaged": True, "whole_provenance_matches_current_package_manifest": True, "frontend_asset": asset})
        for name in ("running_task_cancel", "hard_timeout", "crash_recovery_without_replay", "corrupted_import_refused"):
            check = checks[name]; task = by_id[check["task_id"]]
            assert task["status"] == check["status"] and task["result"] is None
            error = json.loads(task["error"]) if task["error"] else {}
            assert error.get("code") == check["error_code"]
        settings = json.loads(db.execute("SELECT value FROM meta WHERE key='settings'").fetchone()[0])
        assert settings["ai_enabled"] is settings["schedule_enabled"] is False
    result = {"schema": "lqw-persisted-recovery-audit-v1", "status": "passed", "new_independent_reviewer": False,
        "checked_at_utc": datetime.now(timezone.utc).isoformat(), "checks": len(checks), "steps": len(steps),
        "report_sha256": sha(report_path), "driver_log_sha256": sha(evidence / "final-recovery-smoke.log"),
        "source_matches_current": True, "source_sha256": manifest["source_sha256"], "package_manifest_sha256": sha(manifest_path),
        "identity_check": checks["final_source_package_run_identity"], "frontend_asset": asset, "frontend_bundled_files": bundled,
        "actual_network_tasks": 0, "actual_keychain_tasks": 0, "remaining_running_tasks": [],
        "observed_processes_still_present": present, "inaccessible_process_ids": inaccessible,
        "examined_process_ids": len(pids), "examined_pids": sorted(pids), "database_integrity": "ok", "workspace": str(workspace),
        "verified_run_documents": runs, "frozen_child_markers": markers,
        "step_exit_and_log_checks": [{**{key: row[key] for key in ("label", "pid", "exit_code")}, "log_sha256": sha(Path(row["log"]))} for row in steps],
        "task_states": [{key: row[key] for key in ("id", "kind", "status")} for row in tasks],
        "machine_sleep_tested": False, "physical_clean_machine_tested": False, "second_mac_tested": False}
    (evidence / "final-recovery-persisted-check.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": result["status"], "checks": len(checks), "steps": len(steps), "processes_absent": len(pids)}))


if __name__ == "__main__":
    main()
