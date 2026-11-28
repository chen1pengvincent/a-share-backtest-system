"""Assemble only device-dependent checks, using the exact locally tested package."""
from pathlib import Path
import hashlib
import json
import math
import shutil
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from lqw.capacity import INPUTS
from lqw.store import Store, digest


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def checked_inputs(kit):
    recorded = json.loads((ROOT / "evidence/round2/capacity-inputs.json").read_text())
    for name, fixed in INPUTS.items():
        directory = kit / "capacity-inputs" / name
        paths = list(directory.rglob("*"))
        if any(path.is_symlink() for path in paths):
            raise RuntimeError("Device inputs contain a symlink")
        actual = {path.relative_to(directory).as_posix(): {"bytes": path.stat().st_size, "sha256": sha(path)}
                  for path in paths if path.is_file()}
        if recorded[name]["snapshot_id"] != fixed["snapshot_id"] or actual != recorded[name]["files"]:
            raise RuntimeError("Device inputs differ from the frozen inventory: " + name)
        if actual["workload.json"]["sha256"] != fixed["contract_sha256"]:
            raise RuntimeError("Device workload is not pinned: " + name)
        if actual["snapshots/" + fixed["snapshot_id"] + "/manifest.json"]["sha256"] != fixed["manifest_sha256"]:
            raise RuntimeError("Device snapshot is not pinned: " + name)
    return recorded


def checked_capacity(stage, manifest):
    path = ROOT / ("evidence/round2/capacity-frozen-full-" + stage + ".json")
    report = json.loads(path.read_text())
    fixed = INPUTS["full"]
    expected = {"status": "completed", "packaged": True, "source": manifest, "stage": stage,
        "workload_name": "full", "workload_sha256": fixed["contract_sha256"],
        "snapshot_id": fixed["snapshot_id"], "manifest_sha256": fixed["manifest_sha256"],
        "actual_input_rows": {"bars": 23082000, "benchmark": 3847}, "limit_seconds": 3600}
    if any(report.get(key) != value for key, value in expected.items()):
        raise RuntimeError("Capacity baseline is not the completed final package: " + stage)
    elapsed = report.get("wall_seconds")
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or not 0 < elapsed < 3600:
        raise RuntimeError("Capacity baseline did not meet its deadline: " + stage)
    continuous = report.get("elapsed_continuous_seconds")
    realtime = report.get("elapsed_realtime_seconds")
    if (type(continuous) not in (int, float) or not math.isfinite(continuous) or continuous != elapsed or
            type(realtime) not in (int, float) or not math.isfinite(realtime) or realtime < 0 or
            report["clock"].get("includes_suspend") is not True):
        raise RuntimeError("Capacity baseline has no valid continuous clock: " + stage)
    for field in ("peak_rss_bytes", "disk_added_bytes"):
        value = report.get(field)
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise RuntimeError("Capacity resource measurements are incomplete: " + stage)
    counts = report["actual_detail_counts"]
    if stage == "account" and (report["max_positions_held"] != 6000 or
            any(counts.get(table) != expected_count for table, expected_count in
                {"fills": 6000, "orders": 6000, "equity_curve": 3847}.items())):
        raise RuntimeError("Capacity account outputs are incomplete")
    if stage == "labels" and (report["rows_count"] != 600000 or counts.get("labels") != 600000):
        raise RuntimeError("Capacity label outputs are incomplete")
    return path


def main():
    if build_identity()['source_sha256'] == '43c101cc444863dbd1016965505f7fa87e17f38389ed7f1ecd086d9262373043':
        from scripts.ai_lock_delivery import package_device
        return package_device()
    if build_identity()['source_sha256'] == '00492fdf2d19f47de93f2c053b38c0ebc3e22392bd05530c4402b5ff39b5dc01':
        from scripts.local_draft_delivery import package_device
        return package_device()
    kit = ROOT / "second-mac-kit-v0.2"
    baseline = json.loads((ROOT / "evidence/round2/final-bundle-smoke.json").read_text())
    dmg_check = json.loads((ROOT / "evidence/round2/final-dmg-smoke.json").read_text())
    manifest = json.loads((ROOT / "dist/Local Quant Workbench.app/Contents/Resources/build-manifest.json").read_text())
    assert baseline["status"] == dmg_check["status"] == "passed"
    assert manifest["source_sha256"] == baseline["expected_source_sha256"] == dmg_check["expected_source_sha256"] == build_identity()["source_sha256"]
    assert manifest["packaged"] is True and manifest["app_version"] == "0.2.0"
    assert baseline["account"]["provenance"] == dmg_check["account"]["provenance"] == manifest
    capacity_inputs = checked_inputs(kit)
    capacity_reports = [checked_capacity(stage, manifest) for stage in ("account", "labels")]
    exported = Path(baseline["export"]["path"])
    assert sha(exported) == baseline["export"]["sha256"]
    dmg = ROOT / "dist/Local-Quant-Workbench-0.2.0-arm64.dmg"
    dmg_record = json.loads((ROOT / "evidence/dmg.json").read_text())
    assert sha(dmg) == dmg_record["sha256"]
    archive_path = kit / "synthetic-workspace.lqw.zip"
    shutil.copy2(exported, archive_path)
    shutil.copy2(dmg, kit / dmg.name)
    (kit / "build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    store = Store(baseline["workspace"])
    account = store.get_document(baseline["account"]["run_id"])
    assert account["provenance"] == manifest
    result = account["result"]
    expected = {
        "schema": "lqw-second-mac-v0.2", "purpose": "device_system_installation_and_same_package_replay_only",
        "app_version": "0.2.0", "source_sha256": manifest["source_sha256"], "packaged": True,
        "dmg": {"path": dmg.name, "bytes": dmg.stat().st_size, "sha256": sha(dmg)},
        "signature": "ad-hoc", "notarized": False, "minimum_target": "macOS 13 arm64",
        "migration": {"path": archive_path.name, "bytes": archive_path.stat().st_size, "sha256": sha(archive_path),
            "run_id": account["id"], "snapshot_id": account["snapshot_id"], "strategy_id": account["strategy_id"],
            "result_sha256": digest(result), "exact_match": True, "difference_count": 0,
            "ledger_rows": len(result["ledger"]), "equity_curve_rows": len(result["equity_curve"]),
            "metrics": result["metrics"], "evidence": "synthetic",
            "schedule_enabled_after_import": False, "credentials_require_setup_after_import": True},
        "capacity_inputs": capacity_inputs,
        "target_device_results": "not_tested", "real_data_validation": "outside_device_scope_still_locally_blocked",
        "paid_ai_calls_in_device_checks": False,
    }
    (kit / "EXPECTED-RESULTS.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2) + "\n")
    local = kit / "local-baseline"
    local.mkdir(exist_ok=True)
    names = ["final-bundle-smoke.json", "final-dmg-smoke.json", *(path.name for path in capacity_reports)]
    for name in names:
        source = ROOT / "evidence/round2" / name
        if not source.is_file():
            raise RuntimeError("Local baseline evidence must exist before device handoff: " + name)
        shutil.copy2(source, local / name)
    allowed = {"README.md", "TEST-RESULTS-TEMPLATE.md", "EXPECTED-RESULTS.json", "build-manifest.json",
               dmg.name, archive_path.name, "FILES.sha256.json"}
    allowed.update("local-baseline/" + name for name in names)
    allowed.update("capacity-inputs/" + name + "/" + relative
                   for name, entry in capacity_inputs.items() for relative in entry["files"])
    present = list(kit.rglob("*"))
    if any(path.is_symlink() for path in present) or any(
            path.relative_to(kit).as_posix() not in allowed for path in present if path.is_file()):
        raise RuntimeError("Device kit contains an unregistered file or symlink; nothing archived")
    files = sorted(p for p in kit.rglob("*") if p.is_file() and not p.is_symlink() and p.name != "FILES.sha256.json")
    inventory = {p.relative_to(kit).as_posix(): {"bytes": p.stat().st_size, "sha256": sha(p)} for p in files}
    (kit / "FILES.sha256.json").write_text(json.dumps(inventory, ensure_ascii=False, indent=2) + "\n")
    destination = ROOT / "dist/Local-Quant-Workbench-0.2.0-second-mac.zip"
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(kit.rglob("*")):
            if path.is_file() and not path.is_symlink():
                archive.write(path, "second-mac-kit-v0.2/" + path.relative_to(kit).as_posix())
    report = {"file": str(destination.relative_to(ROOT)), "sha256": sha(destination), "bytes": destination.stat().st_size,
        "files": len(inventory) + 1, "source_sha256": manifest["source_sha256"], "device_results": "not_tested"}
    (ROOT / "evidence/round2/second-mac-kit.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
