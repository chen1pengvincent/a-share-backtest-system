"""比较两次正式回测的结果是否一致（剔除随机标识与耗时等非经济字段）。

用法：.venv/bin/python source/scripts/m3_compare_runs.py RUN_A RUN_B --out m3/determinism.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

# 这些字段是运行标识、输出路径与耗时；文件级 sha 只随这些字段变化，经济内容由各文件自身摘要比对。
VOLATILE = {"generated_at", "elapsed_seconds", "run_id", "account_id", "created_at", "recorded_at",
            "updated_at", "workspace_id", "started_at", "finished_at", "last_clock",
            "account_workspace", "out", "files"}


def scrub(value):
    if isinstance(value, dict):
        return {key: scrub(item) for key, item in value.items() if key not in VOLATILE}
    if isinstance(value, list):
        return [scrub(item) for item in value]
    return value


def digest(value) -> str:
    return hashlib.sha256(json.dumps(scrub(value), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("a")
    parser.add_argument("b")
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    a, b = Path(args.a), Path(args.b)
    report: dict = {"schema": "m3-run-determinism-v1", "a": str(a), "b": str(b), "files": {}, "ok": True}
    for pattern in ("daily-*.jsonl", "closed-trades-*.jsonl", "corporate-*.jsonl", "final-account-*.json",
                    "summary-*.json", "open-positions-*.jsonl", "run_manifest.json", "resolved-strategy-*.json",
                    "execution-config-*.json"):
        file_a = next(a.glob(pattern), None)
        file_b = next(b.glob(pattern), None)
        if file_a is None or file_b is None:
            report["files"][pattern] = {"comparable": False, "reason": "文件缺失"}
            report["ok"] = False
            continue
        if file_a.suffix == ".jsonl":
            rows_a = [json.loads(line) for line in file_a.read_text().splitlines() if line.strip()]
            rows_b = [json.loads(line) for line in file_b.read_text().splitlines() if line.strip()]
            same = digest(rows_a) == digest(rows_b) and len(rows_a) == len(rows_b)
            detail = {"comparable": True, "rows": [len(rows_a), len(rows_b)], "sha": [digest(rows_a), digest(rows_b)]}
        else:
            payload_a, payload_b = json.loads(file_a.read_text()), json.loads(file_b.read_text())
            same = digest(payload_a) == digest(payload_b)
            detail = {"comparable": True, "sha": [digest(payload_a), digest(payload_b)]}
        detail["same"] = same
        report["files"][pattern] = detail
        report["ok"] = report["ok"] and same
    report["compared_files"] = len(report["files"])
    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    for name, detail in report["files"].items():
        print(f"[{'SAME' if detail.get('same') else 'DIFF'}] {name} {detail.get('rows') or ''}")
    print(f"[{'DETERMINISTIC' if report['ok'] else 'NOT_DETERMINISTIC'}]")
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
