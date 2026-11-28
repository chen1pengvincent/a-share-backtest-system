"""Use real 0.1 and 0.2 frozen workers against separate copies of one 0.1 archive."""
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from lqw.store import Store


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    baseline = json.loads((ROOT / "releases/0.1.0/evidence/final-bundle-smoke.json").read_text())
    archive = Path(baseline["export"]["path"])
    assert sha(archive) == baseline["export"]["sha256"]
    old_app = ROOT / "releases/0.1.0/Local Quant Workbench.app"
    new_app = ROOT / "dist/Local Quant Workbench.app"
    before = {"archive": sha(archive), "old_executable": sha(old_app / "Contents/MacOS/LocalQuantWorkbench"),
              "old_manifest": sha(old_app / "Contents/Resources/build-manifest.json")}
    expected_new = build_identity()["source_sha256"]
    old_manifest = json.loads((old_app / "Contents/Resources/build-manifest.json").read_text())
    report = {"status": "running", "archive": str(archive), "before": before, "steps": [],
              "network_tasks": False, "in_place_downgrade_attempted": False,
              "rollback_definition": "Original 0.1 frozen app imports the unchanged original 0.1 archive into a new directory."}
    destination = ROOT / "evidence/round2/upgrade-rollback.json"
    env = {key: value for key, value in os.environ.items() if key in {"HOME", "TMPDIR", "LANG", "USER", "LOGNAME"}}
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"

    def execute(app, store, kind, payload, expected_status="succeeded"):
        task = store.enqueue(kind, payload)
        start = time.monotonic()
        process = subprocess.run([str(app / "Contents/MacOS/LocalQuantWorkbench"), "--workspace", str(store.root),
            "--worker", "--once", "--no-browser"], cwd="/private/tmp", env=env, capture_output=True, timeout=120)
        result = store.task(task["id"])
        report["steps"].append({"app": str(app), "task_id": task["id"], "kind": kind,
            "exit_code": process.returncode, "status": result["status"], "error": result.get("error"),
            "seconds": round(time.monotonic()-start, 3)})
        assert process.returncode == 0 and result["status"] == expected_status, report["steps"][-1]
        return result

    try:
        with tempfile.TemporaryDirectory(dir=ROOT / "workspaces", prefix="upgrade-expected-") as directory:
            database = Path(directory) / "source.sqlite3"
            with zipfile.ZipFile(archive) as bundle:
                database.write_bytes(bundle.read("workspace.sqlite3"))
            with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
                expected = dict(db.execute("SELECT id,payload_sha256 FROM documents"))
        report["historical_document_count"] = len(expected)
        for version, app, expected_source in (("0.2", new_app, expected_new), ("0.1", old_app, old_manifest["source_sha256"])):
            entry = Store(ROOT / "workspaces" / ("upgrade-" + version + "-" + uuid.uuid4().hex[:8]))
            result = execute(app, entry, "import", {"path": str(archive)})["result"]
            restored = Store(result["path"])
            with restored.connect() as db:
                actual = dict(db.execute("SELECT id,payload_sha256 FROM documents"))
            assert all(actual.get(key) == value for key, value in expected.items())
            assert restored.meta("settings")["schedule_enabled"] is False
            assert restored.meta("credentials_require_setup") is True
            assert result["import_build_manifest"]["packaged"] is True
            assert result["import_build_manifest"]["source_sha256"] == expected_source
            report[version] = {"import": result, "historical_documents_exact": True, "workspace": str(restored.root)}
            run_id = baseline["account"]["run_id"]
            replay = execute(app, restored, "replay", {"run_id": run_id}, "blocked" if version == "0.2" else "succeeded")
            if version == "0.2":
                assert result["exact_replay_available"] is False
                assert replay["error"]["code"] == "REPLAY_CODE_MISMATCH"
                original = restored.get_document(run_id)
                fresh = execute(app, restored, "backtest", {"strategy_id": original["strategy_id"],
                    "snapshot_id": original["snapshot_id"], "parameters": {}})
                fresh_run = restored.get_document(fresh["result"]["id"])
                assert fresh_run["provenance"]["packaged"] is True
                assert fresh_run["provenance"]["source_sha256"] == expected_source
                report[version]["new_version_run"] = fresh_run["id"]
            else:
                assert result["exact_replay_available"] is True
                checked = restored.get_document(replay["result"]["id"])
                assert checked["provenance"]["packaged"] is True
                assert checked["provenance"]["source_sha256"] == expected_source
                assert checked["result"]["exact_match"] is True and checked["result"]["difference_count"] == 0
                report[version]["replay"] = checked["result"]
        after = {"archive": sha(archive), "old_executable": sha(old_app / "Contents/MacOS/LocalQuantWorkbench"),
                 "old_manifest": sha(old_app / "Contents/Resources/build-manifest.json")}
        assert before == after
        report.update(status="passed", after=after, original_archive_and_old_app_unchanged=True)
    finally:
        if report["status"] != "passed":
            report["status"] = "failed"
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": report["status"], "report": str(destination), "steps": len(report["steps"])}))


if __name__ == "__main__":
    main()
