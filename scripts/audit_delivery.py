"""Read-only final artifact audit. Never reads Keychain or changes a workspace.

Run after both delivery ZIPs have been assembled. The output report is a
separate audit artifact, so it is excluded from source-selection comparison.
"""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import ast
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import stat
import sys
import tempfile
import zipfile

import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from lqw.capacity import INPUTS
from lqw.migration import _validate_workspace

OUTPUT = "evidence/round2/final-delivery-audit.json"
FORBIDDEN = {"token", "api_key", "authorization", "password", "secret", "access_token", "refresh_token", "session_token",
             "nonce", "bootstrap_nonce", "csrf", "csrf_token"}
SHAPES = {
    "private_key": re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "provider_key": re.compile(rb"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}"),
    "bearer": re.compile(rb"(?i)Bearer[ \t]+[A-Za-z0-9._~+/-]{24,}"),
}
SESSION_URL = re.compile(rb"(?i)(?:[?&#]|%23)(?:nonce|bootstrap|token|session|csrf)(?:=|%3D)([A-Za-z0-9_.~-]{8,})")
# Exact fixed strings in local unit tests; no live session value is allowed.
SESSION_FIXTURES = {
    ("local-quant-workbench/web/src/api.test.js", b"one-use-test-value"),
    ("local-quant-workbench/web/src/contracts.test.js", b"local-token"),
}
TEXT_SUFFIXES = {".py", ".js", ".jsx", ".mjs", ".css", ".html", ".json", ".md", ".txt", ".log", ".plist", ".sha256", ".toml", ".in", ".lock", ".spec", ".command"}
# Pre-audited identities, not counts inferred from a possibly incomplete ZIP.
PUBLIC_RETAINED = {
    "sse-haitong-delisting", "szse-zuojiang-delisting", "bse-code-mapping", "sse-merger-later-summary",
    "szse-zuojiang-entry-notice", "sse-merger-january-summary-network-enabled",
    "hkex-merger-march-implementation-network-enabled", "hkex-merger-march-listing-network-enabled",
}
PUBLIC_UNAVAILABLE = {
    "bse-code-switch-notice", "sse-merger-january-summary", "sse-merger-october-plan",
    "hkex-merger-march-implementation", "sse-merger-march-results", "hkex-merger-march-listing",
    "bse-code-switch-notice-recheck", "sse-merger-october-plan-network-enabled",
    "sse-merger-march-results-network-enabled", "bse-code-switch-notice-recheck-network-enabled",
    "sse-merger-october-plan-static-static-followup",
}
INPUT_ROWS = {"pilot": {"bars": 1043000, "benchmark": 1043},
              "full": {"bars": 23082000, "benchmark": 3847}}
# These final records must exist independently of the packager's live glob.
FINAL_EVIDENCE = {"evidence/build-manifest.json"} | {
    "evidence/round2/" + name for name in (
        "frontend-final-custom-report.json", "frontend-final-custom-dist.sha256",
        "web-custom-field-tests.log", "web-custom-field-format-check.log", "web-custom-field-build.log",
        "frontend-custom-fields-independent-check.json", "frontend-custom-fields-independent-check.log",
        "frontend-custom-fields-independent-check.py", "frontend-custom-fields-independent-check.node.txt",
        "glossary-custom-subtree-first-failure.json", "ui-custom-field-root-cause.md",
        "ui-final-custom-static.json", "static-ui-bundle-server.json", "static-ui-bundle-server.log",
        "final-recovery-smoke.json", "final-recovery-smoke.log", "final-recovery-independent-check.json",
        "final-recovery-persisted-check.json", "final-recovery-persisted-check.log",
        "frontend-final-credential-report.json", "frontend-final-credential-dist.sha256",
        "web-credential-commit-tests.log", "web-credential-commit-format-check.log", "web-credential-commit-build.log",
        "frontend-credential-fields-replay.py", "frontend-credential-fields-replay.json", "frontend-credential-fields-replay.log",
        "ui-current-credential-status.json", "browser-permission-contradiction-20261007.json",
        "ai-credential-first-real-failure.json", "ai-credential-recovery-first-native-timeout.json",
        "ai-credential-commit-tests.log", "ai-credential-commit-first-failure.log",
        "ai-credential-after-allow-result.json", "ai-real-feature-acceptance.json", "ai-real-feature-persisted-audit.json",
        "pytest-final-credential-commit.json", "pytest-final-credential-commit.log",
        "pytest-semantic-budget.json", "pytest-semantic-budget.log", "ai-semantic-budget-tests.log",
        "frontend-final-semantic-budget-report.json", "frontend-final-semantic-budget-dist.sha256",
        "web-semantic-budget-tests.log", "web-semantic-budget-format.log", "web-semantic-budget-build.log",
        "frontend-semantic-budget-fields.log", "ui-current-semantic-status.json", "browser-semantic-permission-20261007.json",
        "ai-semantic-current-acceptance.json", "ai-budget-amendment-readback.json", "ai-budget-amendment-native-after-allow.log",
        "ai-final-native-anchor-permission.json", "previous-credential-build-manifest.json",
        "strategy-semantic-frozen-check.json", "strategy-semantic-frozen-check.log", "ai-semantics-first-failure.json",
    )
}


def value_sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def zip_sha(archive, name):
    digest = hashlib.sha256()
    with archive.open(name) as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_members(archive):
    names = set()
    for item in archive.infolist():
        path = PurePosixPath(item.filename)
        assert item.filename not in names and not item.is_dir() and not path.is_absolute()
        assert ".." not in path.parts and "\\" not in item.filename
        assert path.as_posix() == item.filename and all(part not in ("", ".", "..") for part in item.filename.split("/"))
        assert ":" not in item.filename and "\x00" not in item.filename
        assert stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
        assert not item.flag_bits & 1
        names.add(item.filename)
    return names


def sensitive_fields(value, location="", *, reject_field_names=False):
    findings = []
    if isinstance(value, dict):
        for key, child in value.items():
            path = location + "." + key
            if key.lower().replace("-", "_") in FORBIDDEN and (reject_field_names or child not in (None, "", False)):
                findings.append(path)
            findings.extend(sensitive_fields(child, path, reject_field_names=reject_field_names))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            findings.extend(sensitive_fields(child, location + f"[{index}]", reject_field_names=reject_field_names))
    return findings


def scan_member(archive, name, *, evidence_json=False):
    if Path(name).suffix not in TEXT_SUFFIXES:
        return []
    raw = archive.read(name)
    findings = [{"path": name, "kind": kind} for kind, expression in SHAPES.items() if expression.search(raw)]
    findings += [{"path": name, "kind": "session_url_value"} for match in SESSION_URL.finditer(raw)
                 if (name, match.group(1)) not in SESSION_FIXTURES]
    if evidence_json and name.endswith(".json"):
        value = json.loads(raw)
        findings += [{"path": name, "kind": "sensitive_nonempty_string_field", "field": path}
                     for path in sensitive_fields(value)]
    return findings


def inventory(archive, prefix, manifest_name):
    expected = json.loads(archive.read(prefix + manifest_name))
    names = safe_members(archive)
    assert names == {prefix + name for name in expected} | {prefix + manifest_name}
    for name, record in expected.items():
        item = archive.getinfo(prefix + name)
        assert item.file_size == record["bytes"]
        assert zip_sha(archive, prefix + name) == record["sha256"]
    return expected


def boundary_review_audit(archive, prefix, receipts, public):
    base = prefix + "evidence/round2/boundary-review/"
    index = json.loads(archive.read(base + "index.json"))
    assert index["status"] == "prepared_incomplete_unreviewed"
    assert index["source_receipts"] == 17 and index["raw_rows"] == 532 and index["saved_original_sources"] == 8
    assert index["assigned_case_rows"] == {"sh-haitong-merger": 151, "sz-zuojiang-delisting": 55,
                                           "bj-zhisheng-code-switch": 32}
    assert index["shared_calendar_rows"] == 294
    assert all(index[key] == 0 for key in ("network_requests", "keychain_accesses", "workspace_writes",
                                          "human_reviews_created", "verified_snapshots_created"))
    received = {row["request_id"]: row for row in receipts["files"]}
    originals = {row["id"]: row for row in public["sources"] if row.get("local_path")}
    raw_receipts = {key: json.loads(archive.read(prefix + row["delivery_path"])) for key, row in received.items()}
    observations, request_ids, source_ids = set(), set(), set()
    assert set(index["files"]) == {"sh-haitong-merger.json", "sz-zuojiang-delisting.json",
                                   "bj-zhisheng-code-switch.json", "shared-calendars.json"}
    for name, record in index["files"].items():
        raw = archive.read(base + name)
        assert len(raw) == record["bytes"] and hashlib.sha256(raw).hexdigest() == record["sha256"]
        document = json.loads(raw)
        assert document["human_reviewed"] is False and document["known_at"] is None
        if name != "shared-calendars.json":
            assert document["importable_evidence_pack"] is False and document["snapshot_created"] is False
            assert document["shared_calendar_file"] == "shared-calendars.json"
            assert len(document["raw_observations"]) == index["assigned_case_rows"][name.removesuffix(".json")]
        else:
            assert len(document["raw_observations"]) == 294
        for item in document["raw_observations"]:
            identity = (item["request_id"], item["row_index"])
            assert identity not in observations
            observations.add(identity)
            receipt = raw_receipts[item["request_id"]]
            assert item["api"] == receipt["request"]["api"]
            assert item["raw_row"] == receipt["result"]["rows"][item["row_index"]]
            assert value_sha(item["raw_row"]) == item["raw_row_sha256"]
        for item in document.get("requests_including_empty", document.get("requests", [])):
            key = item["request_id"]
            assert key not in request_ids
            request_ids.add(key)
            assert item["receipt_path"] == received[key]["delivery_path"]
            assert item["receipt_sha256"] == received[key]["sha256"]
            assert item["request"] == raw_receipts[key]["request"]
            assert item["row_count"] == raw_receipts[key]["result"]["row_count"]
            if item["row_count"] == 0:
                assert item["empty_response_is_not_absence_proof"] is True
        for item in document.get("source_originals", []):
            assert item == originals[item["id"]]
            source_ids.add(item["id"])
        assert all(item["source_id"] in originals for item in document.get("official_fact_candidates", []))
    expected_rows = {(key, row_index) for key, receipt in raw_receipts.items()
                     for row_index in range(receipt["result"]["row_count"])}
    assert observations == expected_rows and len(observations) == 532
    assert request_ids == set(received) and source_ids == PUBLIC_RETAINED
    return {"files": len(index["files"]) + 1, "raw_rows": 532, "requests": 17, "original_sources": 8,
            "row_request_and_source_references_match": True, "human_reviewed": False,
            "known_at": None, "importable_evidence_pack": False}


def recovery_evidence_audit(document, raw_sha, manifest, manifest_sha, asset):
    frontend = manifest['frontend_files']
    recovery = document("final-recovery-smoke.json")
    reviewed = document("final-recovery-persisted-check.json")
    assert reviewed["new_independent_reviewer"] is False
    assert recovery["status"] == reviewed["status"] == "passed"
    assert reviewed["report_sha256"] == raw_sha("final-recovery-smoke.json")
    assert reviewed["driver_log_sha256"] == raw_sha("final-recovery-smoke.log")
    assert recovery["expected_source_sha256"] == recovery["package_source_sha256"] == reviewed["source_sha256"] == manifest["source_sha256"]
    assert reviewed["package_manifest_sha256"] == manifest_sha and reviewed["source_matches_current"] is True
    assert reviewed["frontend_asset"] == asset
    bundled = reviewed["frontend_bundled_files"]
    assert len(bundled) == 6 and {row["path"]: row["sha256"] for row in bundled} == frontend
    assert all(row["bundled_and_build_bytes_match"] is True for row in bundled)
    expected_states = {"normal_packaged_reference": "passed", "duplicate_worker_lock": "passed",
                       "running_task_cancel": "cancelled", "hard_timeout": "interrupted",
                       "orphan_retains_lock": "passed", "crash_recovery_without_replay": "interrupted",
                       "normal_reference_after_restart": "passed", "corrupted_import_refused": "failed",
                       "final_source_package_run_identity": "passed"}
    rows = recovery["checks"]
    assert len(rows) == reviewed["checks"] == 9
    assert {row["name"]: row["status"] for row in rows} == expected_states
    by_name = {row["name"]: row for row in rows}
    for name in ("normal_packaged_reference", "normal_reference_after_restart"):
        assert by_name[name]["packaged"] is True and by_name[name]["source_sha256"] == manifest["source_sha256"]
        assert by_name[name]["evidence"] == "synthetic"
    duplicate = by_name["duplicate_worker_lock"]
    assert duplicate["replacement_exit_code"] == 2 and duplicate["original_task_still_running"] is True
    assert duplicate["sentinel_remained_queued"] is True and duplicate["original_worker"]["status"] == "running"
    orphan = by_name["orphan_retains_lock"]
    assert orphan["supervisor_exit_code"] == -9 and orphan["replacement_exit_code"] == 2
    assert orphan["task_remained_running"] is True and orphan["sentinel_remained_queued"] is True
    assert by_name["crash_recovery_without_replay"]["original_start_and_worker_retained"] is True
    identity = by_name["final_source_package_run_identity"]
    assert identity == reviewed["identity_check"]
    assert identity["all_three_equal"] is True and identity["reference_run_packaged"] is True
    assert all(identity[name] == manifest["source_sha256"] for name in ("source_sha256", "package_source_sha256", "run_source_sha256"))
    for name in ("running_task_cancel", "hard_timeout", "crash_recovery_without_replay"):
        assert by_name[name]["child_stopped"] is True and by_name[name]["result_is_null"] is True
        assert by_name[name]["successful_run_ids"] == []
    assert by_name["hard_timeout"]["error_code"] == "TASK_TIMEOUT"
    refused = by_name["corrupted_import_refused"]
    assert refused["error_code"] == "TASK_VALIDATION_FAILED" and refused["no_new_workspace"] is True
    assert refused["successful_run_ids"] == [] and refused["result_is_null"] is True
    assert len(recovery["steps"]) == reviewed["steps"] == len(reviewed["step_exit_and_log_checks"])
    restart = [row for row in recovery["steps"] if row["label"].startswith("restart_after_orphan_deadline-")]
    assert len(restart) == by_name["crash_recovery_without_replay"]["restart_attempts"] >= 1
    assert [row["exit_code"] for row in restart] == [2] * (len(restart) - 1) + [0]
    assert len(recovery["steps"]) == 10 + len(restart)
    assert [(row["label"], row["pid"], row["exit_code"]) for row in recovery["steps"]] == [
        (row["label"], row["pid"], row["exit_code"]) for row in reviewed["step_exit_and_log_checks"]]
    for record in (recovery, reviewed):
        assert record["actual_network_tasks"] == record["actual_keychain_tasks"] == 0
        assert record["remaining_running_tasks"] == []
    for key in ("network_tasks", "credential_access_requested", "machine_sleep_tested", "physical_clean_machine",
                "second_mac", "source_code_task_execution", "schedule_enabled", "ai_enabled"):
        assert recovery[key] is False
    assert recovery["task_execution"] == "specified_frozen_app_worker_and_its_frozen_task_children"
    assert recovery["driver_scope"] == "queue_and_observe_only_no_source_task_execution"
    assert all(reviewed[key] is False for key in ("machine_sleep_tested", "physical_clean_machine_tested", "second_mac_tested"))
    assert reviewed["observed_processes_still_present"] == reviewed["inaccessible_process_ids"] == []
    assert reviewed["database_integrity"] == "ok" and reviewed["workspace"] == recovery["workspace"]
    assert not any(row["status"] in {"queued", "running", "cancelling"} for row in reviewed["task_states"])
    runs = reviewed["verified_run_documents"]
    assert len(runs) == 2 and {row["id"] for row in runs} == {
        by_name[name]["run_id"] for name in ("normal_packaged_reference", "normal_reference_after_restart")}
    assert all(row["source_sha256"] == manifest["source_sha256"] and row["packaged"] is True and
               row["whole_provenance_matches_current_package_manifest"] is True and row["frontend_asset"] == asset for row in runs)
    pids = {row["pid"] for row in recovery["steps"]} | {row["pid"] for row in reviewed["frozen_child_markers"]}
    assert len(reviewed["frozen_child_markers"]) == 3 and all(row["packaged"] is True for row in reviewed["frozen_child_markers"])
    assert len(pids) == reviewed["examined_process_ids"] == len(reviewed["examined_pids"]) == len(recovery["steps"]) + 3
    assert pids == set(reviewed["examined_pids"])
    return recovery, reviewed


def semantic_evidence_audit(document, manifest, manifest_sha):
    semantic = document("strategy-semantic-frozen-check.json")
    assert semantic["status"] == "passed" and semantic["source_sha256"] == manifest["source_sha256"]
    assert semantic["package_manifest_sha256"] == manifest_sha
    assert semantic["signals_checked"] == semantic["cash_share_equity_days_checked"] == 1305
    assert semantic["orders_checked"] == 298 and semantic["fills_checked"] == 295
    assert semantic["positive_signal_days"] == 661 and semantic["cash_target_days"] == 644
    assert semantic["warmup_cash_days"] == 19 and semantic["model_requests"] == 0
    assert semantic["model_output_executed"] is False and semantic["remaining_tasks"] == []
    assert semantic["spec"]["strategy"] == {"kind": "moving_average", "lookback": 20,
        "weights": {"DEMO_SH": "0.5"}, "price_basis": "raw"}
    # Hash and provenance of the persisted native result must still match.
    semantic_db = Path(semantic["workspace"]) / "workspace.sqlite3"
    with closing(sqlite3.connect(semantic_db.as_uri() + "?mode=ro", uri=True)) as db:
        run = json.loads(db.execute("SELECT payload FROM documents WHERE id=?", (semantic["run_id"],)).fetchone()[0])
    assert run["provenance"] == manifest and value_sha(run["result"]) == semantic["result_sha256"]
    return semantic


def historical_semantic_evidence_audit(archive, prefix, entries):
    missing = FINAL_EVIDENCE - set(entries)
    assert not missing, {"missing_final_evidence": sorted(missing)}

    def raw(name):
        return archive.read(prefix + "evidence/round2/pre-launcher-shutdown-fix/" + name)

    def document(name):
        return json.loads(raw(name))

    def raw_sha(name):
        return hashlib.sha256(raw(name)).hexdigest()

    manifest = document("build-manifest.json")
    manifest_sha = raw_sha("build-manifest.json")
    assert manifest["packaged"] is True
    assert manifest["source_sha256"] == "b853816fb81b846f6664d7c1e4c7086e36bfc5e04443cf5931dbdd2e278674bc"
    # These are preserved historical claims. Unchanged front-end bytes may be
    # checked against today's bundle; no previous browser/AI result is promoted.
    manifest_path = ROOT / "dist/Local Quant Workbench.app/Contents/Resources/build-manifest.json"
    suite = document("pytest-semantic-budget.json")
    assert suite["exit_code"] == 0
    assert suite["source_sha256_before"] == suite["source_sha256_after"] == manifest["source_sha256"]
    assert "680 passed, 1 warning, 73 subtests passed" in raw("pytest-semantic-budget.log").decode()
    assert "168 passed" in raw("ai-semantic-budget-tests.log").decode()
    frontend = manifest["frontend_files"]
    assert len(frontend) == 6 and "index.html" in frontend
    for name, digest in frontend.items():
        assert sha(ROOT / "web/dist" / name) == digest
        assert sha(manifest_path.parent / "web" / name) == digest

    built = document("frontend-final-semantic-budget-report.json")
    assert built["status"] == "frontend_built_and_frozen"
    asset = "assets/" + built["asset"]
    assert re.fullmatch(r"assets/index-[A-Za-z0-9_-]+\.js", asset) and asset in frontend
    frozen_files = {"web/dist/" + name: digest for name, digest in frontend.items()}
    rows = built["files"]
    assert len(rows) == 6 and {row["path"]: row["sha256"] for row in rows} == frozen_files
    assert all(row["bytes"] == (ROOT / row["path"]).stat().st_size for row in rows)
    lines = [line.split() for line in raw("frontend-final-semantic-budget-dist.sha256").decode().splitlines()]
    assert len(lines) == 6 and all(len(line) == 2 for line in lines)
    assert {name: digest for digest, name in lines} == frozen_files
    source_names = {"web/src/glossary.js", "web/src/glossary.test.js", "web/src/Terminology.jsx", "web/src/main.jsx",
                    "web/src/AIControls.jsx", "web/src/ai-status.js", "web/src/ai-status.test.js", "web/src/contracts.js"}
    source_rows = built["source_files"]
    assert len(source_rows) == 8 and {row["path"] for row in source_rows} == source_names
    for row in source_rows:
        assert entries[row["path"]] == {"bytes": row["bytes"], "sha256": row["sha256"]}
        assert zip_sha(archive, prefix + row["path"]) == row["sha256"]
    assert built["static_coverage"] == {"terms": 157, "bindings": 436, "missing": 0}
    assert built["node_tests"] == {"total": 37, "passed": 37, "failed": 0, "log": "web-semantic-budget-tests.log"}
    test_log = raw("web-semantic-budget-tests.log").decode()
    for key, count in {"tests": 37, "pass": 37, "fail": 0, "cancelled": 0, "skipped": 0, "todo": 0}.items():
        assert re.findall(r"(?m)^ℹ " + key + r" (\d+)$", test_log) == [str(count)]
    assert built["format_check"]["passed"] is True and built["build"]["passed"] is True
    assert built["format_check"]["log"] == "web-semantic-budget-format.log"
    assert built["build"]["log"] == "web-semantic-budget-build.log"
    assert "All matched files use Prettier code style!" in raw(built["format_check"]["log"]).decode()
    assert "✓ built in " in raw(built["build"]["log"]).decode()
    assert built["adversarial_harness_replay"]["total"] == built["adversarial_harness_replay"]["passed"] == 5669

    # Reuse the original adversarial scenarios against current source bytes.
    # This is primary-agent replay, not new independent reviewer approval.
    checks = document("frontend-semantic-budget-fields.log")
    groups = {"all_terms_under_custom": 3432, "walker_special_cases": 15, "literal_path_keys": 8,
              "system_parameter_whitelist": 2145, "nested_type_forgery": 20,
              "reserved_candidate_ids": 48, "empty_key_path_separation": 1}
    assert checks["status"] == "passed" and checks["groups"] == groups
    assert checks["cases"] == sum(groups.values()) == 5669 and checks["keys"] == 429
    assert checks["failures"] == [] and checks["source_unchanged"] is True
    assert set(checks["source_files"]) == {"web/src/glossary.js", "web/src/Terminology.jsx", "web/src/main.jsx"}
    assert all(entries[name]["sha256"] == digest for name, digest in checks["source_files"].items())
    assert built["adversarial_harness_replay"]["new_independent_reviewer"] is False
    assert built["adversarial_harness_replay"]["source"] == "frontend-semantic-budget-fields.log"
    assert built["source_sha256"] == manifest["source_sha256"]
    assert built["app_manifest_file_sha256"] == manifest_sha

    current_ui = document("ui-current-semantic-status.json")
    assert current_ui["status"] == "blocked_tool_permission" and current_ui["current_browser_tested"] is False
    assert current_ui["source_sha256"] == manifest["source_sha256"]
    assert current_ui["app_manifest_file_sha256"] == manifest_sha and current_ui["frontend_files"] == frontend
    permission = current_ui["permission_evidence"]
    assert permission["path"] == "evidence/round2/browser-semantic-permission-20261007.json"
    assert permission["sha256"] == raw_sha("browser-semantic-permission-20261007.json")
    history = current_ui["historical_browser_result"]
    assert history["path"] == "evidence/round2/ui-final-custom-static.json" and history["applicable_to_current_asset"] is False
    assert history["sha256"] == raw_sha("ui-final-custom-static.json")
    ui = document("ui-final-custom-static.json")
    server = document("static-ui-bundle-server.json")
    assert ui["schema"] == "lqw-static-frontend-browser-check-v1" and ui["status"] == "static_frontend_browser_only"
    assert ui["asset_observed_in_dom"] == "/assets/index-0F6xtWES.js"
    assert ui["asset_sha256"] == "34107e905ca0ee815237396de9416b1d9e6ff831ccd6f900f6d47700011d2fb9"
    assert ui["app_manifest_file_sha256"] == "05477b5085a6da8e5d6cd0e1cbe9ba657b2f60f970adf7573c1d39af37deba47"
    assert server["source_sha256"] == "2f75da22c1ac4fd72eb27f65228d3db691025eb81a8ec2d5c9c233c999163e73"
    assert server["frontend_files"]["assets/index-0F6xtWES.js"] == ui["asset_sha256"]
    assert server["api_available"] is False and server["workspace_data_served"] is False
    assert server["keychain_accesses"] == server["model_requests"] == 0
    assert ui["service_behavior"]["state_injection"] is False and ui["service_behavior"]["api_stubbing"] is False
    assert len(ui["pages"]) == 9 and {row["page"] for row in ui["pages"]} == {
        "工作台", "策略编辑", "数据中心", "回测配置", "回测详情", "因子研究", "宏观研究", "每日研究", "连接与迁移"}
    assert all(row["dialog_opened"] is True and row["escape_closed"] is True and
               row["focus_returned_to_original_term_button"] is True and
               row["authenticated_page_body"] == "unavailable" for row in ui["pages"])
    assert ui["dictionary"]["term_count"] == 156
    assert ui["dictionary"]["unknown_search"]["matches"] == 0
    assert ui["dictionary"]["json_explanation_opened"] is True
    assert ui["dictionary"]["json_explanation_preserves_names_hierarchy_nulls_values"] is True
    assert all(ui["keyboard"][key] is True for key in ("Enter", "Space", "Escape", "return_focus"))
    assert ui["narrow_viewport"]["document_clientWidth"] == ui["narrow_viewport"]["document_scrollWidth"]
    assert ui["narrow_viewport"]["end_scroll"]["fully_inside_dialog"] is True
    assert ui["browser_zoom"]["status"] == ui["hover"]["status"] == "not_verified"
    assert ui["service_stopped_dictionary_check"]["status"] == "passed_for_already_loaded_page"
    stopped = ui["service_stopped_dictionary_check"]["observed_after_stop"]
    assert stopped["index_opened"] is True and stopped["full_definition_opened"] is True and stopped["escape_closed"] is True

    recovery, reviewed = recovery_evidence_audit(document, raw_sha, manifest, manifest_sha, asset)
    # These four calls predate the semantic repair. They remain a historical
    # baseline and cannot certify model calls made by the current package.
    history_manifest = document("previous-credential-build-manifest.json")
    assert history_manifest["source_sha256"] == "5f738b324c17b4d258cba50de231402d8537993735930b40de8713bff6b7f1fa"
    ai = document("ai-real-feature-acceptance.json")
    ai_check = document("ai-real-feature-persisted-audit.json")
    activation = document("ai-credential-after-allow-result.json")
    assert ai["status"] == ai_check["status"] == "passed"
    assert ai["source_sha256"] == ai_check["source_sha256"] == history_manifest["source_sha256"]
    assert ai_check["package_manifest_sha256"] == raw_sha("previous-credential-build-manifest.json")
    assert ai_check["feature_report_sha256"] == raw_sha("ai-real-feature-acceptance.json")
    assert ai_check["new_independent_reviewer"] is False and ai_check["actual_invoice_verified"] is False
    assert ai_check["key_material_read_by_auditor"] is False and ai_check["model_requests_by_auditor"] == 0
    assert activation["task"]["status"] == "succeeded" and activation["task"]["result"]["status"] == "verified"
    assert activation["task"]["result"]["api_request_performed"] is True
    attempts = ai["budget_after"]["attempts"]
    assert len(attempts) == ai["budget_after"]["request_count"] == ai_check["request_count"] == 4
    assert [row["purpose"] for row in attempts] == ["credential_probe", "credential_probe", "strategy_draft", "synthetic_explanation"]
    for row in attempts:
        assert row["status"] == "validated" and row["response_model"] == "deepseek-flash"
        usage = row["usage"]
        assert usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]
        assert row["charged_nanos"] == usage["prompt_tokens"] * 2000 + usage["completion_tokens"] * 8000
    assert sum(row["charged_nanos"] for row in attempts) == ai_check["charged_nanos"] == 3272000
    assert ai["budget_after"]["charged_nanos"] == 3272000 and ai_check["charged_upper_bound_cny"] == "0.003272000"
    assert ai["budget_after"]["request_limit"] == 20 and ai["budget_after"]["budget_limit_nanos"] == 10000000000
    assert all(ai[key] is False for key in ("model_code_executed", "real_account_data_sent", "new_budget_created"))
    assert len(ai["features"]) == 2 and {row["purpose"] for row in ai["features"]} == {"strategy_draft", "synthetic_explanation"}
    for feature in ai["features"]:
        assert feature["status"] == "succeeded" and feature["exit_code"] == 0 and feature["error"] is None
        output = feature["document"]
        assert output["provenance"] == history_manifest and output["uses_cloud_ai"] is True
        attempt, = [row for row in attempts if row["id"] == output["ai_attempt_id"]]
        assert attempt["purpose"] == feature["purpose"] and attempt["payload_sha256"] == output["payload_sha256"]
    assert ai_check["credential_activated"] is True and ai_check["draft_unresolved_security_preserved"] is True
    assert ai_check["draft_automatically_executed_or_adopted"] is False and ai_check["explanation_metric_values_matched"] == 6
    current_ai = document("ai-semantic-current-acceptance.json")
    assert current_ai["status"] == "blocked_keychain"
    assert current_ai["source_sha256"] == manifest["source_sha256"]
    assert current_ai["app_manifest_file_sha256"] == manifest_sha
    assert current_ai["current_real_model_features_tested"] is False and current_ai["new_model_requests"] == 0
    assert current_ai["request_count"] == 4 and current_ai["request_limit"] == 50
    assert current_ai["budget_limit_nanos"] == 10000000000 and current_ai["charged_nanos"] == 3272000
    assert current_ai["actual_invoice_verified"] is False and current_ai["new_independent_reviewer"] is False
    for key in ("current_native_permission_report", "amendment_readback", "historical_features", "local_semantic_run"):
        ref = current_ai[key]
        assert ref["path"].startswith("evidence/round2/")
        assert ref["sha256"] == raw_sha(ref["path"].removeprefix("evidence/round2/"))
    assert current_ai["historical_features"]["applicable_as_current_real_call"] is False
    assert current_ai["historical_features"]["source_sha256"] == history_manifest["source_sha256"]
    blocked = document("ai-final-native-anchor-permission.json")
    assert blocked["status"] == "blocked" and blocked["code"] == "AI_KEYCHAIN_TIMEOUT"
    assert blocked["source_sha256"] == manifest["source_sha256"] and blocked["model_requests"] == 0
    assert blocked["key_material_requested"] is False
    amended = document("ai-budget-amendment-readback.json")
    assert amended["status"] == "passed" and amended["previous_four_requests_and_charges_preserved"] is True
    assert amended["request_count"] == 4 and amended["request_limit"] == 50 and amended["charged_nanos"] == 3272000
    assert amended["budget_limit_nanos"] == 10000000000 and amended["model_requests_during_amendment"] == 0
    assert amended["native_log_sha256"] == raw_sha("ai-budget-amendment-native-after-allow.log")
    semantic = semantic_evidence_audit(document, manifest, manifest_sha)
    return {"required_evidence_files": len(FINAL_EVIDENCE), "node_tests": 37, "adversarial_harness_replay_scenarios": 5669,
            "frontend_files": frontend, "package_manifest_sha256": manifest_sha,
            "current_ui_status": current_ui["status"], "historical_static_ui_scope": ui["status"],
            "recovery_checks": 9, "recovery_steps": reviewed["steps"],
            "recovery_report_sha256": reviewed["report_sha256"], "source_and_asset_bindings_match": True,
            "real_ai_requests": 4, "real_ai_charge_upper_bound_cny": "0.003272000",
            "historical_ai_purposes_verified": 2, "current_ai_status": current_ai["status"],
            "current_ai_purposes_verified": 0, "amended_request_limit": 50,
            "independent_arithmetic_signal_days": semantic["signals_checked"]}


def final_evidence_audit(archive, prefix, entries):
    if build_identity()['source_sha256'] == '43c101cc444863dbd1016965505f7fa87e17f38389ed7f1ecd086d9262373043':
        from scripts.ai_lock_delivery import evidence_audit
        return evidence_audit(archive, prefix, entries)
    if build_identity()['source_sha256'] == '00492fdf2d19f47de93f2c053b38c0ebc3e22392bd05530c4402b5ff39b5dc01':
        from scripts.local_draft_delivery import evidence_audit
        return evidence_audit(archive, prefix, entries)
    historical = historical_semantic_evidence_audit(archive, prefix, entries)
    required = {
        'launcher-shutdown-current-acceptance.json', 'pytest-launcher-shutdown.json',
        'pytest-launcher-shutdown.log', 'launcher-shutdown-first-failure.log',
        'launcher-shutdown-targeted-tests.log', 'launcher-shutdown-frozen.json',
        'launcher-shutdown-release-checks.json', 'fixed-app-install.json',
        'attended-fixture-preparation.json', 'attended-permission-plan.json',
        'attended-permission-inspect.json', 'attended-fixed-service.json',
        'attended-service-first-failure.json', 'launcher-shutdown-driver-first-failure.json',
        'final-recovery-smoke.json', 'final-recovery-persisted-check.json',
        'strategy-semantic-frozen-check.json', 'launcher-shutdown-safe-state.json',
    }
    assert {'evidence/round2/' + name for name in required} <= set(entries)
    def raw(name):
        return archive.read(prefix + 'evidence/round2/' + name)
    def document(name):
        return json.loads(raw(name))
    def raw_sha(name):
        return hashlib.sha256(raw(name)).hexdigest()

    manifest_path = ROOT / 'dist/Local Quant Workbench.app/Contents/Resources/build-manifest.json'
    manifest = json.loads(manifest_path.read_bytes())
    manifest_sha = sha(manifest_path)
    assert archive.read(prefix + 'evidence/build-manifest.json') == manifest_path.read_bytes()
    assert manifest['packaged'] is True and manifest['source_sha256'] == build_identity()['source_sha256']
    previous = document('pre-launcher-shutdown-fix/build-manifest.json')
    assert set(previous['files']) == set(manifest['files'])
    assert [name for name in manifest['files'] if manifest['files'][name] != previous['files'][name]] == ['lqw/launcher.py']
    assert manifest['frontend_files'] == previous['frontend_files']
    assert all(manifest[key] == previous[key] for key in ('python', 'sqlite', 'architecture', 'sqlite_extension_sha256'))
    suite = document('pytest-launcher-shutdown.json')
    assert suite['exit_code'] == 0
    assert suite['source_sha256_before'] == suite['source_sha256_after'] == manifest['source_sha256']
    assert '699 passed, 1 warning, 73 subtests passed' in raw('pytest-launcher-shutdown.log').decode()
    assert '10 passed' in raw('launcher-shutdown-targeted-tests.log').decode()
    assert '1 failed, 3 deselected' in raw('launcher-shutdown-first-failure.log').decode()
    lifecycle = document('launcher-shutdown-frozen.json')
    assert lifecycle['status'] == 'passed' and lifecycle['source'] == manifest
    assert lifecycle['new_independent_reviewer'] is False and lifecycle['physical_system_test'] is False
    assert lifecycle['browser_accesses'] == lifecycle['model_requests'] == 0
    assert len(lifecycle['checks']) == 4
    assert {(row['signal'], row['active_task']) for row in lifecycle['checks']} == {
        (sig, active) for sig in ('SIGTERM', 'SIGINT') for active in (False, True)}
    for row in lifecycle['checks']:
        assert row['status'] == 'passed' and row['no_duplicate_tasks_or_results_after_reopen'] is True
        assert row['exit_code'] == row['reopen_exit_code'] == (143 if row['signal'] == 'SIGTERM' else 130)
        assert all(row[key] is False for key in ('worker_alive_after_parent_exit',
            'service_record_exists_after_exit', 'task_child_alive_after_exit', 'schedule_enabled', 'ai_enabled'))
        workspace = Path(row['workspace'])
        assert not (workspace / '.service.json').exists()
        with closing(sqlite3.connect((workspace / 'workspace.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
            tasks = db.execute('SELECT id,kind,status,started_at,worker_id,result FROM tasks ORDER BY id').fetchall()
            documents = db.execute('SELECT id,kind,payload_sha256 FROM documents ORDER BY id').fetchall()
            assert value_sha({'tasks': tasks, 'documents': documents}) == row['state_after_reopen_sha256']
            assert all(item[1] in {'demo', 'backtest'} for item in tasks)
            assert all(item[2] in {'succeeded', 'interrupted'} for item in tasks)
            assert json.loads(db.execute("SELECT value FROM meta WHERE key='credentials_require_setup'").fetchone()[0]) is True
        if row['active_task']:
            assert row['task_status'] == 'interrupted'
            assert len(tasks) == 2 and sum(item[2] == 'interrupted' for item in tasks) == 1
        else:
            assert tasks == [] and documents == []
    asset, = [name for name in manifest['frontend_files'] if name.startswith('assets/index-') and name.endswith('.js')]
    recovery, reviewed = recovery_evidence_audit(document, raw_sha, manifest, manifest_sha, asset)
    semantic = semantic_evidence_audit(document, manifest, manifest_sha)
    release_checks = document('launcher-shutdown-release-checks.json')
    assert release_checks['status'] == 'passed' and release_checks['app_manifest_sha256'] == manifest_sha
    expected_checks = ['bundle-native-launcher-audit', 'launcher-shutdown-frozen', 'final-bundle-smoke',
        'final-recovery-smoke', 'final-recovery-persisted-check', 'offline-enforcement-launcher',
        'upgrade-rollback', 'research-contract-bundle-smoke', 'boundary-bundle-smoke',
        'strategy-semantic-frozen-check', 'dmg-launcher-package', 'final-dmg-smoke',
        'capacity-launcher-final-account', 'capacity-launcher-final-labels']
    assert [row['name'] for row in release_checks['steps']] == expected_checks
    assert all(row['exit_code'] == 0 for row in release_checks['steps'])
    installed = document('fixed-app-install.json')
    assert installed['status'] == 'installed_bytes_verified'
    assert installed['source_sha256'] == manifest['source_sha256'] and installed['app_manifest_sha256'] == manifest_sha
    assert installed['three_way_file_inventory_equal'] is True and installed['signature_verified'] is True
    assert installed['gatekeeper_or_quarantine_modified'] is False
    installed_path = Path(installed['app_path'])
    assert sha(installed_path / 'Contents/Resources/build-manifest.json') == manifest_sha
    assert sha(installed_path / 'Contents/MacOS/LocalQuantWorkbench') == installed['executable_sha256']
    def app_inventory(base):
        rows = {}
        for path in sorted(base.rglob('*')):
            name = str(path.relative_to(base))
            if path.is_symlink():
                rows[name] = {'link': os.readlink(path)}
            elif path.is_file():
                rows[name] = {'sha256': sha(path), 'executable': bool(path.stat().st_mode & 0o111)}
        return rows
    actual_inventory = app_inventory(installed_path)
    assert actual_inventory == app_inventory(manifest_path.parents[2])
    assert hashlib.sha256(json.dumps(actual_inventory, sort_keys=True, separators=(',', ':')).encode()).hexdigest() == installed['inventory_sha256']
    assert sha(ROOT / 'dist/Local-Quant-Workbench-0.2.0-arm64.dmg') == installed['dmg_sha256']
    fixture = document('attended-fixture-preparation.json')
    assert fixture['status'] == 'prepared' and fixture['source_sha256'] == manifest['source_sha256']
    assert fixture['web_interaction_claimed'] is False and fixture['model_requests'] == 0
    assert fixture['replay']['exact_match'] is True and fixture['replay']['difference_count'] == 0
    for key in ('previous_workspace_backup', 'prepared_workspace_backup'):
        row = fixture[key]
        assert sha(Path(row['path'])) == row['sha256']
    assert fixture['prepared_workspace_backup']['source_build_manifest'] == manifest
    for name in ('attended-permission-plan.json', 'attended-permission-inspect.json'):
        item = document(name)
        assert item['source_sha256'] == manifest['source_sha256']
        assert item['request_limit'] == 50 and item['budget_limit_nanos'] == 10_000_000_000
        assert item['model_requests'] == 0
    plan, inspected = document('attended-permission-plan.json'), document('attended-permission-inspect.json')
    assert plan['fresh_window_confirmed'] is False and plan['old_window_expired'] is True
    assert inspected['status'] == 'files_and_ledger_checked_permission_not_retested' and inspected['keychain_accesses'] == 0
    assert inspected['request_count'] == 4 and inspected['charged_nanos'] == 3272000
    safe = document('launcher-shutdown-safe-state.json')
    assert safe['source_sha256'] == manifest['source_sha256']
    assert safe['request_count'] == 4 and safe['charged_nanos'] == 3272000
    assert safe['original_attempts_sha256'] == plan['original_attempts_sha256']
    assert safe['schedule_enabled'] is False and safe['ai_enabled'] is False and safe['active_tasks'] == []
    from lqw.ai_budget import Budget
    ledger = ROOT / '.ai-round2/budget.sqlite3'
    with closing(sqlite3.connect(ledger.as_uri() + '?mode=ro', uri=True)) as db:
        actual = Budget()._read(db)
    assert value_sha(actual['attempts']) == safe['original_attempts_sha256']
    assert len(actual['attempts']) == 4 and sum(row['charged_nanos'] for row in actual['attempts']) == 3272000
    assert actual['policy']['max_requests'] == 50 and actual['policy']['limit_nanos'] == 10_000_000_000
    assert actual['policy']['closed'] is False
    current = document('launcher-shutdown-current-acceptance.json')
    assert current['status'] == 'local_preparation_complete_awaiting_user_window'
    assert current['source_sha256'] == manifest['source_sha256'] and current['app_manifest_sha256'] == manifest_sha
    assert current['production_files_changed'] == ['lqw/launcher.py']
    assert current['current_browser_tested'] is False and current['current_real_model_features_tested'] is False
    assert current['current_ai_status'] == 'not_retested_new_attended_window_required'
    assert current['new_model_requests'] == 0 and current['request_count'] == 4
    assert current['request_limit'] == 50 and current['budget_limit_nanos'] == 10_000_000_000 and current['charged_nanos'] == 3272000
    assert current['physical_system_tests_performed'] is False and current['new_independent_reviewer'] is False
    assert current['previous_version_ai_or_ui_promoted'] is False
    assert set(current['evidence']) >= required - {'launcher-shutdown-current-acceptance.json'}
    for name, expected in current['evidence'].items():
        assert raw_sha(name) == expected
    docs = {'docs/LOCAL_ACCEPTANCE_ACTIONS.md', 'docs/LOCAL_ACCEPTANCE_RESULTS_TEMPLATE.md',
            'docs/PERMISSIONS_AND_SIGNING.md', 'docs/REAL_DATA_REVIEW_SHORTLIST.md', 'docs/SYSTEM_TEST_WINDOW.md'}
    assert docs <= set(entries)
    assert archive.read(prefix + 'docs/LOCAL_ACCEPTANCE_RESULTS_TEMPLATE.md').decode().count('|未执行|') == 18
    return {'scope': 'current_shutdown_fix_with_separately_checked_historical_evidence',
        'source_sha256': manifest['source_sha256'], 'package_manifest_sha256': manifest_sha,
        'source_and_asset_bindings_match': True, 'production_files_changed': ['lqw/launcher.py'],
        'current_backend_tests': 699, 'current_service_lifecycle_checks': 4,
        'current_recovery_checks': len(recovery['checks']), 'current_recovery_steps': reviewed['steps'],
        'current_independent_arithmetic_days': semantic['signals_checked'],
        'current_ui_status': 'awaiting_attended_browser_or_manual_observation',
        'current_ai_status': current['current_ai_status'], 'current_ai_purposes_verified': 0,
        'amended_request_limit': 50, 'real_ai_requests': 4, 'real_ai_charge_upper_bound_cny': '0.003272000',
        'historical_semantic_build_evidence': historical, 'new_independent_reviewer': False}


def source_audit():
    path = ROOT / "dist/Local-Quant-Workbench-0.2.0-source.zip"
    prefix = "local-quant-workbench/"
    with zipfile.ZipFile(path) as archive:
        entries = inventory(archive, prefix, "SOURCE-FILES.json")
        assert OUTPUT not in entries
        current = build_identity()
        assert {"requirements.lock", "web/package-lock.json", "web/package.json", "web/src/main.jsx"} <= set(entries)
        assert all(entries[name]["sha256"] == digest for name, digest in current["files"].items())
        for name, record in entries.items():
            assert (ROOT / name).is_file() and sha(ROOT / name) == record["sha256"], name
        final_evidence = final_evidence_audit(archive, prefix, entries)
        if current['source_sha256'] == '00492fdf2d19f47de93f2c053b38c0ebc3e22392bd05530c4402b5ff39b5dc01':
            adversarial = json.loads(archive.read(prefix + 'evidence/round2/local-draft-delivery-counterexamples.json'))
            assert adversarial['status'] == 'passed' and adversarial['source_sha256'] == current['source_sha256']
            assert adversarial['negative_count'] == len(adversarial['negative_cases']) == 35
            assert all(row['status'] == 'rejected' for row in adversarial['negative_cases'])
            assert adversarial['new_independent_reviewer'] is False
            assert set(adversarial['audit_scripts_sha256']) == {
                'scripts/local_draft_delivery.py', 'scripts/audit_delivery.py',
                'scripts/audit_local_draft_counterexamples.py'}
            for name, expected_sha in adversarial['audit_scripts_sha256'].items():
                assert entries[name]['sha256'] == expected_sha
        if current['source_sha256'] == '43c101cc444863dbd1016965505f7fa87e17f38389ed7f1ecd086d9262373043':
            adversarial = json.loads(archive.read(prefix + 'evidence/round2/ai-lock-delivery-counterexamples.json'))
            assert adversarial['status'] == 'passed' and adversarial['source_sha256'] == current['source_sha256']
            assert adversarial['negative_count'] == len(adversarial['negative_cases']) >= 35
            assert all(row['status'] == 'rejected' for row in adversarial['negative_cases'])
            assert adversarial['new_independent_reviewer'] is False
            assert set(adversarial['audit_scripts_sha256']) == {'scripts/ai_lock_delivery.py','scripts/audit_delivery.py','scripts/audit_ai_lock_counterexamples.py'}
            for name, expected_sha in adversarial['audit_scripts_sha256'].items():
                assert entries[name]['sha256'] == expected_sha
        module = ast.parse((ROOT / "scripts/package_source.py").read_text())
        patterns = next(ast.literal_eval(node.value) for node in module.body
                        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "patterns" for target in node.targets))
        selected = {p.relative_to(ROOT).as_posix() for pattern in patterns for p in ROOT.glob(pattern)
                    if p.is_file() and not p.is_symlink() and p.name not in {"release-manifest.json", "final-delivery-audit.json"}}
        assert set(entries) - {OUTPUT} == selected - {OUTPUT}, {"missing": sorted(selected - set(entries) - {OUTPUT}), "extra": sorted(set(entries) - selected)}
        findings = []
        for name in entries:
            assert not any(part in {"workspaces", ".venv", ".git", ".env", ".aws", "node_modules"} for part in PurePosixPath(name).parts), name
            findings.extend(scan_member(archive, prefix + name, evidence_json=name.startswith("evidence/")))
        assert not findings, findings
        public = json.loads(archive.read(prefix + "evidence/round2/boundary-public-sources/index.json"))
        assert len(public["sources"]) == 19 and len({row["id"] for row in public["sources"]}) == 19
        retained, unavailable = [], []
        for row in public["sources"]:
            assert row["human_reviewed"] is False and row["historical_known_at_proven"] is False
            assert prefix + "evidence/round2/boundary-public-sources/" + row["id"] + ".json" in archive.namelist()
            if row.get("local_path"):
                member = prefix + row["local_path"]
                assert archive.getinfo(member).file_size == row["bytes"]
                assert zip_sha(archive, member) == row["sha256"]
                assert row["human_reviewed"] is False and row["historical_known_at_proven"] is False
                retained.append(row["id"])
            else:
                assert row["status"] in {"http_error_or_redirect_no_body_used", "fetch_failed_no_source_body_used"}
                unavailable.append({"id": row["id"], "status": row["status"]})
        assert set(retained) == PUBLIC_RETAINED
        assert {row["id"] for row in unavailable} == PUBLIC_UNAVAILABLE
        receipts = json.loads(archive.read(prefix + "evidence/round2/real-boundary-receipts/index.json"))
        assert receipts["evidence"] == "real_unverified"
        assert receipts["human_review_created"] is False and receipts["verified_snapshot_created"] is False
        assert receipts["credentials_included"] is False and receipts["paid_requests_during_packaging"] == 0
        assert len(receipts["files"]) == len({row["request_id"] for row in receipts["files"]}) == 17
        total, rows = 0, 0
        for row in receipts["files"]:
            member = prefix + row["delivery_path"]
            raw = archive.read(member)
            assert hashlib.sha256(raw).hexdigest() == row["sha256"]
            assert len(raw) == row["bytes"]
            assert raw == (ROOT / row["original_path"]).read_bytes()
            value = json.loads(raw)
            assert set(value) == {"captured_at", "request", "result"}
            assert value["request"]["api"] == value["result"]["api"] == row["api"]
            assert value["result"]["status"] == row["status"]
            assert value["result"]["row_count"] == len(value["result"]["rows"])
            assert not sensitive_fields(value, reject_field_names=True)
            assert not any(expression.search(raw) for expression in SHAPES.values())
            total += len(raw)
            rows += value["result"]["row_count"]
        assert total == 86005 and rows == 532
        boundary_review = boundary_review_audit(archive, prefix, receipts, public)
        return {"path": str(path.relative_to(ROOT)), "bytes": path.stat().st_size, "sha256": sha(path),
                "files": len(entries), "inventory_and_current_files_match": True,
                "core_and_dependency_locks_match_build_identity": current["source_sha256"],
                "credential_scan_findings": [], "public_source_ids_retained": retained,
                "session_url_fixture_exceptions": sorted({name for name, _ in SESSION_FIXTURES}),
                "unavailable_public_sources_explicit": unavailable,
                "real_receipts": {"files": len(receipts["files"]), "bytes": total, "rows": rows, "original_bytes_match": True},
                "boundary_review_drafts": boundary_review,
                "final_evidence": final_evidence,
                "audit_output_excluded_from_selection_comparison": OUTPUT}


def migration_audit(path, source_manifest, expected):
    with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory(prefix="lqw-final-delivery-audit-") as tmp:
        directory = Path(tmp).resolve()
        names = safe_members(archive)
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["source_build_manifest"] == source_manifest
        assert manifest["credentials_included"] is False and manifest["schedule_enabled"] is False
        assert names == {item["path"] for item in manifest["files"]} | {"manifest.json"}
        for item in manifest["files"]:
            assert archive.getinfo(item["path"]).file_size == item["size"]
            assert zip_sha(archive, item["path"]) == item["sha256"]
            output = directory / item["path"]
            output.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item["path"]) as source, output.open("wb") as target:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    target.write(chunk)
        refs = _validate_workspace(directory, directory / "workspace.sqlite3")
        expected_refs = {item["path"]: (item["size"], item["sha256"]) for item in manifest["files"] if item["path"] != "workspace.sqlite3"}
        assert {item["path"]: (item["size"], item["sha256"]) for item in refs} == expected_refs
        with closing(sqlite3.connect((directory / "workspace.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            meta = {key: json.loads(raw) for key, raw in db.execute("SELECT key,value FROM meta")}
            assert set(meta) == {"schema_version", "settings"}
            assert meta["settings"]["ai_enabled"] is False and meta["settings"]["schedule_enabled"] is False
            assert not sensitive_fields(meta)
            for (raw,) in db.execute("SELECT payload FROM documents UNION ALL SELECT payload FROM tasks UNION ALL SELECT result FROM tasks WHERE result IS NOT NULL"):
                assert not sensitive_fields(json.loads(raw))
            row = db.execute("SELECT kind,payload FROM documents WHERE id=?", (expected["run_id"],)).fetchone()
            assert row is not None and row[0] == "run"
            account = json.loads(row[1])
            assert account["provenance"] == source_manifest and account["evidence"] == expected["evidence"] == "synthetic"
            assert account["snapshot_id"] == expected["snapshot_id"] and account["strategy_id"] == expected["strategy_id"]
            result = account["result"]
            assert value_sha(result) == expected["result_sha256"]
            assert len(result["ledger"]) == expected["ledger_rows"] == 1308
            assert len(result["equity_curve"]) == expected["equity_curve_rows"] == 1305
            assert result["metrics"] == expected["metrics"]
            assert expected["exact_match"] is True and expected["difference_count"] == 0
        return {"sha256": sha(path), "external_files": len(refs), "inventory_and_reference_closure": "passed",
                "meta_keys": sorted(meta), "ai_enabled": False, "schedule_enabled": False, "credential_fields": [],
                "result_sha256": value_sha(result), "ledger_rows": len(result["ledger"]),
                "equity_curve_rows": len(result["equity_curve"]), "expected_results_match_stored_account": True}


def capacity_report_audit(report, manifest, stage):
    fixed = INPUTS["full"]
    required = {"status": "completed", "source": manifest, "packaged": True, "stage": stage,
                "workload_name": "full", "workload_sha256": fixed["contract_sha256"],
                "snapshot_id": fixed["snapshot_id"], "manifest_sha256": fixed["manifest_sha256"],
                "actual_input_rows": INPUT_ROWS["full"], "limit_seconds": 3600}
    assert all(report.get(key) == value for key, value in required.items())
    elapsed = report["wall_seconds"]
    assert type(elapsed) in (int, float) and math.isfinite(elapsed) and 0 < elapsed < 3600
    assert report["elapsed_continuous_seconds"] == elapsed and report["clock"]["includes_suspend"] is True
    assert report["elapsed_realtime_seconds"] >= 0 and math.isfinite(report["elapsed_realtime_seconds"])
    assert report["ended_time_ns"] > report["started_time_ns"]
    for key in ("peak_rss_bytes", "disk_added_bytes"):
        assert type(report[key]) in (int, float) and math.isfinite(report[key]) and report[key] > 0
    assert report["sixteen_gib_device_tested"] is False
    result_path = Path(report["result_path"])
    assert result_path.is_file() and not result_path.is_symlink()
    result = json.loads(result_path.read_text())
    assert value_sha(result) == report["result_sha256"] and result["detail_refs"] == report["detail_refs"]
    refs = report["detail_refs"]
    details = result_path.parent / "research-details" / refs["manifest_id"]
    detail_manifest = json.loads((details / "manifest.json").read_text())
    assert value_sha(detail_manifest) == refs["manifest_id"]
    assert refs["detail_id"] == "detail-" + refs["manifest_id"]
    assert detail_manifest["tables"] == refs["tables"]
    actual = {}
    for table, listing in refs["tables"].items():
        actual[table] = 0
        for entry in listing["files"]:
            path = details / entry["path"]
            assert path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(details.resolve())
            assert path.stat().st_size == entry["bytes"] and sha(path) == entry["sha256"]
            with path.open("rb") as stream:
                count = sum(1 for line in stream if line.strip())
            assert count == entry["rows"]
            actual[table] += count
        assert actual[table] == listing["rows"]
    assert actual == report["actual_detail_counts"]
    if stage == "account":
        assert report["max_positions_held"] == 6000
        assert all(actual[table] == count for table, count in {"fills": 6000, "orders": 6000, "equity_curve": 3847}.items())
    else:
        assert report["rows_count"] == actual["labels"] == 600000
    return {"stage": stage, "wall_seconds": elapsed, "peak_rss_bytes": report["peak_rss_bytes"],
            "disk_added_bytes": report["disk_added_bytes"], "input_rows": report["actual_input_rows"],
            "detail_rows": actual, "result_and_detail_bytes_match": True,
            "local_output_files_checked_outside_delivery_zip": True, "sixteen_gib_device_tested": False}


def device_audit():
    if build_identity()['source_sha256'] == '43c101cc444863dbd1016965505f7fa87e17f38389ed7f1ecd086d9262373043':
        from scripts.ai_lock_delivery import device_audit as current_audit
        return current_audit()
    if build_identity()['source_sha256'] == '00492fdf2d19f47de93f2c053b38c0ebc3e22392bd05530c4402b5ff39b5dc01':
        from scripts.local_draft_delivery import device_audit as current_device_audit
        return current_device_audit()
    path = ROOT / "dist/Local-Quant-Workbench-0.2.0-second-mac.zip"
    prefix = "second-mac-kit-v0.2/"
    with zipfile.ZipFile(path) as archive:
        entries = inventory(archive, prefix, "FILES.sha256.json")
        expected = json.loads(archive.read(prefix + "EXPECTED-RESULTS.json"))
        manifest = json.loads(archive.read(prefix + "build-manifest.json"))
        assert manifest["packaged"] is True
        assert manifest["source_sha256"] == expected["source_sha256"] == build_identity()["source_sha256"]
        assert manifest == json.loads((ROOT / "dist/Local Quant Workbench.app/Contents/Resources/build-manifest.json").read_text())
        assert expected["target_device_results"] == "not_tested"
        assert expected["real_data_validation"] == "outside_device_scope_still_locally_blocked"
        assert expected["paid_ai_calls_in_device_checks"] is False
        assert expected["migration"]["schedule_enabled_after_import"] is False
        assert expected["migration"]["credentials_require_setup_after_import"] is True
        assert expected["notarized"] is False and expected["signature"] == "ad-hoc"
        findings = []
        for name, record in entries.items():
            findings.extend(scan_member(archive, prefix + name, evidence_json=name.endswith(".json")))
            assert sha(ROOT / "second-mac-kit-v0.2" / name) == record["sha256"]
        assert not findings, findings
        for key in ("migration", "dmg"):
            row = expected[key]
            assert entries[row["path"]] == {"bytes": row["bytes"], "sha256": row["sha256"]}
        assert sha(ROOT / "dist" / expected["dmg"]["path"]) == expected["dmg"]["sha256"]
        input_rows = {}
        for name, fixed in INPUTS.items():
            frozen = expected["capacity_inputs"][name]
            assert frozen["snapshot_id"] == fixed["snapshot_id"]
            actual = {key.removeprefix("capacity-inputs/" + name + "/"): value for key, value in entries.items()
                      if key.startswith("capacity-inputs/" + name + "/")}
            assert actual == frozen["files"]
            assert actual["workload.json"]["sha256"] == fixed["contract_sha256"]
            assert actual["snapshots/" + fixed["snapshot_id"] + "/manifest.json"]["sha256"] == fixed["manifest_sha256"]
            counted = {"bars": 0, "benchmark": 0}
            for relative in actual:
                if relative.endswith(".parquet"):
                    table = PurePosixPath(relative).parts[2]
                    assert table in counted
                    with pq.ParquetFile(io.BytesIO(archive.read(prefix + "capacity-inputs/" + name + "/" + relative))) as parquet:
                        counted[table] += parquet.metadata.num_rows
            assert counted == INPUT_ROWS[name]
            input_rows[name] = counted
        for name in ("final-bundle-smoke.json", "final-dmg-smoke.json"):
            baseline = json.loads(archive.read(prefix + "local-baseline/" + name))
            assert baseline["status"] == "passed" and baseline["account"]["provenance"] == manifest
            assert baseline["expected_source_sha256"] == manifest["source_sha256"]
            replay = baseline["replay_after_import"]
            assert replay["exact_match"] is True and replay["difference_count"] == 0
            assert replay["expected_result_sha256"] == replay["actual_result_sha256"] == expected["migration"]["result_sha256"]
            if name == "final-bundle-smoke.json":
                assert baseline["export"]["sha256"] == expected["migration"]["sha256"]
                assert baseline["account"]["run_id"] == expected["migration"]["run_id"]
        capacity = []
        for stage in ("account", "labels"):
            member = "local-baseline/capacity-frozen-full-" + stage + ".json"
            assert archive.read(prefix + member) == (ROOT / "evidence/round2" / Path(member).name).read_bytes()
            report = json.loads(archive.read(prefix + member))
            capacity.append(capacity_report_audit(report, manifest, stage))
        with tempfile.TemporaryDirectory(prefix="lqw-final-kit-audit-") as tmp:
            migration = Path(tmp) / "migration.zip"
            migration.write_bytes(archive.read(prefix + expected["migration"]["path"]))
            migration_report = migration_audit(migration, manifest, expected["migration"])
        return {"path": str(path.relative_to(ROOT)), "bytes": path.stat().st_size, "sha256": sha(path),
                "files": len(entries) + 1, "source_sha256": manifest["source_sha256"], "packaged": True,
                "inventory_matches": True, "credential_scan_findings": [], "migration": migration_report,
                "parquet_footer_input_rows": input_rows, "local_capacity_baselines": capacity,
                "target_device_results": "not_tested"}


def main():
    report = {"schema": "lqw-final-delivery-independent-audit-v1", "checked_at_utc": datetime.now(timezone.utc).isoformat(),
              "execution_role": "primary_agent_replay_of_separate_audit_driver", "new_independent_reviewer": False,
              "network_requests": 0, "keychain_accesses": 0, "original_workspace_modified": False,
              "external_audit_report": {"path": OUTPUT, "excluded_from_source_zip": True,
                                        "reason": "The final ZIP audit is delivered beside the ZIPs to avoid self-referential hashes."},
              "limitations": ["Pattern and field scanning cannot prove arbitrary content never encodes a secret.",
                              "No physical second Mac or sleep/power-loss test is performed by this audit."]}
    try:
        report["source"] = source_audit()
        report["device"] = device_audit()
        release = json.loads((ROOT / "evidence/release-manifest.json").read_text())
        assert release["classification"] == "development_acceptance_build" and release["version"] == "0.2.0"
        assert release["workspaces_included"] is False and release["credentials_included"] is False
        assert {row["file"] for row in release["artifacts"]} == {
            "dist/Local-Quant-Workbench-0.2.0-source.zip", "dist/Local-Quant-Workbench-0.2.0-arm64.dmg",
            "dist/Local-Quant-Workbench-0.2.0-second-mac.zip"}
        assert len(release["artifacts"]) == 3
        with zipfile.ZipFile(ROOT / report["source"]["path"]) as archive:
            assert release["source_and_evidence"] == json.loads(archive.read("local-quant-workbench/SOURCE-FILES.json"))
        for row in release["artifacts"]:
            path = ROOT / row["file"]
            assert path.stat().st_size == row["bytes"] and sha(path) == row["sha256"]
        report["release_manifest_matches"] = True
        report["status"] = "passed"
    except Exception as exc:
        report.update(status="failed", failure_kind=type(exc).__name__)
        (ROOT / OUTPUT).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        raise
    (ROOT / OUTPUT).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
