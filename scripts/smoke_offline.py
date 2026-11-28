"""Deny all networking for the actual bundle smoke process tree on macOS."""
from pathlib import Path
import json
import os
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PROFILE = "(version 1) (allow default) (deny network*)"


def main():
    destination = ROOT / "evidence/round2/offline-enforcement.json"
    evidence = {"status": "running", "mechanism": "macOS sandbox-exec deny network*",
        "scope": "test_process_tree_only", "system_network_settings_changed": False,
        "physical_network_disconnected": False, "profile": PROFILE}
    prefix = ["/usr/bin/sandbox-exec", "-p", PROFILE]
    env = {key: value for key, value in os.environ.items() if key in {"HOME", "TMPDIR", "LANG", "USER", "LOGNAME"}}
    env["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
    try:
        probe = subprocess.run([*prefix, sys.executable, "-c", """
import errno,json,socket
try:
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as connection:
        connection.settimeout(2)
        connection.connect(('127.0.0.1',9))
except OSError as exc:
    denied=exc.errno in {errno.EPERM,errno.EACCES}
    print(json.dumps({'network_permission_denied':denied,'errno':exc.errno}))
    raise SystemExit(0 if denied else 2)
raise SystemExit(3)
"""], cwd="/private/tmp", env=env, capture_output=True, text=True, timeout=20)
        evidence["probe_exit_code"] = probe.returncode
        if probe.returncode != 0:
            raise RuntimeError("Operating-system network denial could not be established")
        evidence["network_probe"] = json.loads(probe.stdout)
        if evidence["network_probe"]["network_permission_denied"] is not True:
            raise RuntimeError("The offline probe did not observe a permission denial")
        report = ROOT / "evidence/round2/offline-bundle-smoke.json"
        with (ROOT / "evidence/round2/offline-bundle-smoke.log").open("w") as log:
            process = subprocess.run([*prefix, sys.executable, str(ROOT / "scripts/smoke_bundle.py"),
                "--app", str(ROOT / "dist/Local Quant Workbench.app"), "--report", str(report)],
                cwd="/private/tmp", env=env, stdout=log, stderr=subprocess.STDOUT, timeout=600)
        evidence["bundle_exit_code"] = process.returncode
        if process.returncode != 0:
            raise RuntimeError("The frozen bundle did not finish under network denial")
        result = json.loads(report.read_text())
        if result["status"] != "passed" or result["replay_after_import"]["exact_match"] is not True:
            raise RuntimeError("Offline replay did not pass")
        evidence.update(status="passed", actual_bundle_steps=len(result["steps"]),
            source_sha256=result["expected_source_sha256"],
            packaged=result["account"]["provenance"]["packaged"],
            difference_count=result["replay_after_import"]["difference_count"], report=str(report))
    finally:
        if evidence["status"] != "passed":
            evidence["status"] = "failed"
        destination.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(evidence, ensure_ascii=False))


if __name__ == "__main__":
    main()
