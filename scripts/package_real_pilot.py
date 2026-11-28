"""Archive this blocked real pilot without replacing the previous release.

No network, Keychain, source approval, strategy execution or workspace writes.
The delivery audit checks identity/inventory and the honest blocked state only.
"""
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import io
import json
import sqlite3
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from audit_delivery import inventory, safe_members, scan_member

EV = ROOT / "evidence/real-pilot-20261011"
OUT = ROOT / "dist/real-pilot-20261011"
SOURCE = "9586d36c6495d8cc154714c3c4cdb8e6c09bfe99ffb9471f019511e266331908"
PLAN = "a21b498d730f3cf8644216acb70c24c9ee2ed60d9fa5cafa265fc155a9cdf033"
# These files contain final archive hashes or are written while archiving.
EXCLUDED = {"delivery-manifest.json", "delivery-audit.json", "delivery-packaging.log"}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read(name):
    return json.loads((EV / name).read_bytes())


def save(path, value):
    with path.open("x") as handle:
        json.dump(value, handle, ensure_ascii=False, sort_keys=True, indent=2)
        handle.write("\n")


def archive(output, paths, extra=None):
    contents = {path.relative_to(ROOT).as_posix(): path.read_bytes() for path in paths}
    contents.update(extra or {})
    manifest = {name: {"bytes": len(raw), "sha256": sha(raw)} for name, raw in sorted(contents.items())}
    with zipfile.ZipFile(output, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for name, raw in sorted(contents.items()):
            z.writestr("local-quant-workbench/" + name, raw)
        z.writestr("local-quant-workbench/FILES.json", json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    findings = []
    with zipfile.ZipFile(output) as z:
        assert inventory(z, "local-quant-workbench/", "FILES.json") == manifest
        for name in z.namelist():
            findings.extend(scan_member(z, name, evidence_json="/evidence/" in name))
        assert not findings, json.dumps(findings, ensure_ascii=False)
    return {"path": output.relative_to(ROOT).as_posix(), "bytes": output.stat().st_size,
            "sha256": sha(output.read_bytes()), "member_count": len(manifest),
            "inventory_readback": True, "credential_pattern_findings": findings}


def main():
    assert not (EV / "delivery-manifest.json").exists(), "已有交付记录，须新版本而非覆盖"
    identity = build_identity()
    assert identity["source_sha256"] == SOURCE
    candidate = read("candidate-identity.json")
    built = read("candidate-build-manifest.json")
    assert built["source_sha256"] == SOURCE and built["files"] == identity["files"]
    assert sha((EV / "research-plan-v1.json").read_bytes()) == PLAN
    app = Path(candidate["candidate_app"])
    exe = app / "Contents/MacOS/LocalQuantWorkbench"
    assert sha(exe.read_bytes()) == candidate["executable_sha256"]
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True, capture_output=True)
    embedded = app / "Contents/Resources/build-manifest.json"
    assert json.loads(embedded.read_bytes()) == built
    for name, digest in built["frontend_files"].items():
        assert sha((ROOT / "web/dist" / name).read_bytes()) == digest
        assert sha((app / "Contents/Resources/web" / name).read_bytes()) == digest
    baseline = read("baseline.json")
    installed = Path("/Applications/Local Quant Workbench.app/Contents/MacOS/LocalQuantWorkbench")
    assert sha(installed.read_bytes()) == baseline["installed_executable_sha256"]

    native = read("candidate-native-normalization-result.json")
    report = native["document"]["report"]
    assert native["document"]["provenance"]["source_sha256"] == SOURCE
    assert native["document"]["provenance"]["packaged"] is True
    assert native["task"]["status"] == "blocked"
    assert native["task"]["result"]["snapshot_id"] is None
    assert all(item["status"] == "blocked" for item in report["contracts"].values())
    issues = {item["code"]: item["count"] for item in report["issues"]}
    assert issues["HISTORICAL_STATE_MISSING_OR_LATE"] == 286
    assert issues["HISTORICAL_PUBLICATION_OR_VINTAGE_MISSING"] == 858
    work = ROOT / "workspaces/real-pilot-cn-first-bank-2025"
    with sqlite3.connect(f"file:{work / 'workspace.sqlite3'}?mode=ro", uri=True) as db:
        counts = dict(db.execute("SELECT kind, count(*) FROM documents GROUP BY kind"))
        assert counts == {"data_collection": 1, "normalization": 2, "strategy": 1}
        tasks = db.execute("SELECT id,kind,status FROM tasks").fetchall()
        assert all(kind == "normalize" and state == "blocked" for _, kind, state in tasks)
        settings = json.loads(db.execute("SELECT value FROM meta WHERE key='settings'").fetchone()[0])
        assert settings["ai_enabled"] is False and settings["auto_ai_enabled"] is False and settings["schedule_enabled"] is False

    coverage = read("independent-raw-coverage.json")
    assert coverage["intersection_used"] is False and coverage["rows_deleted"] == 0
    assert coverage["strategy_returns_computed"] is False and coverage["accounting_reconciled"] is False
    assert coverage["warmup_dates"] == 43 and coverage["evaluation_dates"] == 243
    for item in coverage["comparisons"].values():
        for key in ("missing", "extra", "duplicate_dates", "duplicate_natural_dates"):
            assert not item.get(key)
    assert len(list((EV / "tushare-journal").glob("attempt-*.json"))) == 21
    assert len(list((EV / "tushare-journal").glob("outcome-*.json"))) == 21
    design = read("independent-design-review.json")
    assert len(design["findings"]) == 5 and design["conclusion"]["open_findings_in_reviewed_set"] == 0
    assert (EV / "independent-evidence-review.json").is_file()
    test_log = (EV / "scope-post-review-regression.log").read_text()
    assert "224 passed" in test_log and "24 subtests passed" in test_log
    frontend_log = (EV / "frontend-post-review-tests.log").read_text()
    assert "pass 37" in frontend_log and "fail 0" in frontend_log
    assert read("candidate-native-doctor.json")["startup_ok"] is True

    backup = read("workspace-backup.json")
    raw = Path(backup["path"]).read_bytes()
    assert len(raw) == backup["bytes"] and sha(raw) == backup["sha256"]
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for name in safe_members(z):
            assert not scan_member(z, name, evidence_json=name.endswith(".json"))
    save(EV / "current-status.json", {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "classification": "real_pilot_blocked_pending_external_evidence_and_human_review",
        "source_sha256": SOURCE, "plan_sha256": PLAN,
        "real_research_ready": False, "human_review_created": False,
        "verified_real_snapshots": 0, "real_backtests": 0, "real_accounting_reconciled": False,
        "same_input_real_replay_completed": False, "normal_ui_observed": False,
        "document_counts": counts, "actual_native_normalization": "blocked",
        "normalization_issues": issues, "all_six_contracts": "blocked",
        "new_tushare_attempts": 21, "plan_attempt_cap": 32, "new_wind_calls": 0,
        "new_deepseek_calls": 0, "new_service_purchase": False,
        "no_result_observed_before_freeze": True, "fixed_plan_unchanged": True,
        "source_and_candidate_match": True, "installed_previous_app_unchanged": True,
        "settings": settings,
        "external_gaps": ["逐日历史原值、发布及修订版本和开盘状态", "普通客户分红现金可用时间及历史收费口径"],
        "remaining_after_external_evidence": ["规则、身份、日历及事件覆盖逐项整理", "本人六类来源审查", "真实快照", "正常入口回测和页面观察", "独立账户核对、导出和原输入复算"],
        "meaning": "仅归档一致性通过，不是有限真实研究通过"
    })
    source_patterns = ["README.md", "requirements.in", "requirements.lock", "pyproject.toml", "*.spec", "*.command",
        "lqw/*.py", "scripts/*.py", "tests/**/*.py", "tests/fixtures/**/*", "docs/*.md", "templates/*.json",
        "web/src/*", "web/scripts/*.mjs", "web/*.json", "web/*.js", "web/*.html", "web/*.md", "web/dist/**/*"]
    source_paths = sorted({p for pattern in source_patterns for p in ROOT.glob(pattern)
        if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts and p.suffix != ".pyc"})
    evidence_paths = sorted(p for p in EV.rglob("*") if p.is_file() and not p.is_symlink()
        and p.name not in EXCLUDED and "__pycache__" not in p.parts)
    evidence_paths += [ROOT / "docs" / name for name in ("REAL_PILOT_CASE.md", "REAL_PILOT_SOURCE_REVIEW.md", "REAL_PILOT_DATA_REQUESTS.md")]
    artifacts = [archive(OUT / "real-pilot-source.zip", source_paths),
        archive(OUT / "real-pilot-materials.zip", evidence_paths,
            {"workspace-backup/real-pilot-blocked.lqw.zip": raw})]
    delivery = {"classification": "blocked_pilot_materials", "source_sha256": SOURCE,
        "candidate_app": candidate, "artifacts": artifacts, "workspace_backup": {
            "sha256": backup["sha256"], "meaning": backup["meaning"]},
        "previous_release_artifacts_modified": False, "real_research_ready": False,
        "credentials_included": False, "review_required": True,
        "scan_limit": "字段及模式扫描不能证明任意文件不含任意编码的秘密；未读取钥匙串，来源仅限本轮公开原件和无凭据回执。"}
    save(EV / "delivery-manifest.json", delivery)
    save(EV / "delivery-audit.json", {"checked_at": datetime.now(timezone.utc).isoformat(),
        "status": "archive_consistency_passed", "not_research_acceptance": True,
        "source_sha256": SOURCE, "artifacts": artifacts,
        "checks": ["固定方案不变", "源码与候选及前端资源一致", "原安装应用未变", "真实规范化保持六类阻断",
            "实时工作区无真实快照、回测或人工回执", "21份请求及结果", "独立日期差集无删行", "五项独立代码问题关闭",
            "原始备份哈希一致", "压缩包逐成员读回核对", "凭据字段和模式扫描"]})
    print(json.dumps({"status": "archive_consistency_passed", "real_research_ready": False, "artifacts": artifacts}, ensure_ascii=False))


if __name__ == "__main__":
    main()
