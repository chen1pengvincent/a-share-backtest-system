"""M3 红队测试：在真实 r020 数据上制造三类错误，确认门禁失败关闭。

1) 索引里删掉公告记录      → 应报 evidence_not_indexed / 字段缺覆盖
2) 事件里伪造复核值 0.25   → 应报 evidence_claim_value_mismatch
3) 证据库里的 PDF 被改一字节 → 应报证据摘要不符，不得放行

每个用例都在临时目录里构造，绝不改动 m2/data2-r020-supplemented 与 m3/evidence-store。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

M3ROOT = Path(__file__).resolve().parents[2]
M3 = M3ROOT / "m3"
DATA = M3ROOT / "m2" / "data2-r020-supplemented"
STORE = M3 / "evidence-store"
RUNNER = M3ROOT / "source" / "audit" / "rebuild" / "run_backtest.py"
STRATEGY = M3ROOT / "source" / "audit" / "expanded-20261107" / "strategies" / "ma20.json"
CODES = M3 / "holdout-2018.codes"
OUTPUT = M3 / "redteam-results.json"


def sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def clone(target: Path, *, store_root: Path) -> dict:
    target.mkdir(parents=True)
    for name in ("bars.npz", "day_index.npz", "meta.json", "300329-verified-distribution.json",
                 "share-exchange-input.json", "data-integrity-repair.json", "provenance-report.json",
                 "supplement-report.json"):
        source = DATA / name
        if source.is_file():
            os.link(source, target / name)
    shutil.copy2(DATA / "corporate.json", target / "corporate.json")
    shutil.copy2(DATA / "evidence-index.json", target / "evidence-index.json")
    index = json.loads((target / "evidence-index.json").read_text())
    for record in index["records"]:
        try:
            relative = Path(record["local_path"]).relative_to(STORE)
        except ValueError:
            continue  # 28 份基线原件仍指向 STAGE 证据库，保持原路径
        record["local_path"] = str(store_root / relative)
    (target / "evidence-index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    return index


def seal(target: Path) -> None:
    manifest = json.loads((DATA / "manifest.json").read_text())
    manifest["files_sha256"] = {path.name: sha256(path) for path in target.iterdir()
                                if path.is_file() and path.suffix in {".npz", ".json"}
                                and path.name != "manifest.json"}
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def preflight(data: Path, out: Path) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    command = [str(M3ROOT / ".venv" / "bin" / "python"), str(RUNNER),
               "--start", "2018-05-02", "--end", "2018-09-28", "--tag", "redteam", "--cash", "10000000",
               "--strategy", str(STRATEGY), "--data", str(data), "--codes-file", str(CODES),
               "--point-in-time-mode", "latest_exploration", "--preflight-only", "--out", str(out)]
    completed = subprocess.run(command, capture_output=True, text=True)
    report_path = next(out.glob("preflight-*.json"), None)
    if report_path is None:
        return {"status": "NO_REPORT", "returncode": completed.returncode,
                "stderr": (completed.stderr or "")[-400:]}
    report = json.loads(report_path.read_text())
    return {"status": report["status"], "passed": report["passed"],
            "blocking_units": report["blocking_units"],
            "kinds": sorted({finding["kind"] for finding in report["findings"]})}


def main() -> None:
    results = []
    with tempfile.TemporaryDirectory() as temporary:
        print(f"[workdir] {temporary}")
        root = Path(temporary)
        store = root / "store"
        shutil.copytree(STORE, store)

        # 1) 删掉公告证据记录
        case = root / "case-missing-evidence"
        index = clone(case, store_root=store)
        announcement = [record["evidence_id"] for record in index["records"]
                        if record["source_type"] == "issuer_announcement"]
        index["records"] = [record for record in index["records"] if record["source_type"] != "issuer_announcement"]
        (case / "evidence-index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
        seal(case)
        results.append({"case": "index_record_removed", "removed": len(announcement),
                        "observed": preflight(case, root / "out1")})

        # 2) 伪造复核值
        case = root / "case-forged-claim"
        index = clone(case, store_root=store)
        corporate = json.loads((case / "corporate.json").read_text())
        changed = 0
        for event in corporate["distributions"]:
            for source in event.get("sources") or []:
                if source.get("kind") == "issuer_announcement" and "cash_gross_per_share" in (source.get("verified_claims") or {}):
                    source["verified_claims"]["cash_gross_per_share"] = "0.25"
                    changed += 1
        assert changed == 4, changed
        (case / "corporate.json").write_text(json.dumps(corporate, ensure_ascii=False, sort_keys=True))
        seal(case)
        results.append({"case": "forged_claim_value", "changed": changed,
                        "observed": preflight(case, root / "out2")})

        # 3) 证据库 PDF 被改一字节
        case = root / "case-tampered-original"
        index = clone(case, store_root=store)
        pdfs = [Path(record["local_path"]) for record in index["records"]
                if record["source_type"] == "issuer_announcement"]
        victim = pdfs[0]
        # 安全检查：只允许篡改临时副本，绝不碰真实证据库
        assert store in victim.parents, victim
        payload = bytearray(victim.read_bytes())
        payload[-1] ^= 0xFF
        victim.write_bytes(bytes(payload))
        seal(case)
        results.append({"case": "original_byte_flipped", "file": victim.name,
                        "observed": preflight(case, root / "out3")})

    expectations = {"index_record_removed": {"MISSING"},
                    "forged_claim_value": {"CONFLICT"},
                    "original_byte_flipped": {"MISSING", "CONFLICT", "INVALID", "ERROR"}}
    for row in results:
        observed = row["observed"]
        expected = expectations[row["case"]]
        row["expected_status"] = sorted(expected)
        row["ok"] = observed.get("status") in expected and observed.get("passed") is False
    passed = all(row["ok"] for row in results)
    payload = {"schema": "m3-redteam-v1", "passed": passed, "cases": results,
               "note": "在真实 r020 的临时副本上制造错误；原始数据与证据库未被修改"}
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    for row in results:
        print(f"[{'PASS' if row['ok'] else 'FAIL'}] {row['case']} -> {row['observed'].get('status')} "
              f"{row['observed'].get('kinds')}")
        if row["observed"].get("status") == "NO_REPORT":
            print(f"    returncode={row['observed'].get('returncode')} stderr={row['observed'].get('stderr')}")
    print(f"[{'ALL_BLOCKED' if passed else 'LEAK'} ] 结果写入 {OUTPUT}")
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
