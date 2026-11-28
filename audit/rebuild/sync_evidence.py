#!/usr/bin/env python3
"""Copy the run artefacts the report cites into `evidence/` under stable names.

Every number in `reports/16_交付级验收报告.md` resolves through this map, so a
reader can re-run the pipeline and re-point the report without guessing file
names.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import shutil

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
EVIDENCE = ROOT / "evidence"

MAP = {
    HERE / "out" / "a4-ledger.json": "a4-ledger.json",
    HERE / "out" / "c1-trace-full-capped5.json": "c1_traceability.json",
    HERE / "out" / "c2-stats-full-capped5.json": "c2_honesty_stats.json",
    HERE / "out" / "b5-tdx.json": "b5_tdx.json",
    HERE / "out-synth" / "a2-mutations.json": "16_mutations.json",
    HERE / "out-synth" / "a3-truth.json": "a3_truth.json",
    HERE / "out" / "summary-full-capped5.json": "run_summary_full_capped5.json",
    HERE / "out" / "report-full-capped5.json": "run_report_full_capped5.json",
    HERE / "out" / "summary-full-base.json": "run_summary_full_base.json",
    HERE / "out" / "report-full-base.json": "run_report_full_base.json",
    ROOT / "evidence" / "parity_20261106.json": "parity_20261106.json",
    ROOT / "evidence" / "parity_final_20261106.json": "parity_final_20261106.json",
    ROOT / "evidence" / "parity_tax_adjusted.json": "parity_tax_adjusted.json",
    ROOT / "evidence" / "b3" / "jq_nav_precise.csv": "b3/jq_nav_precise.csv",
    ROOT / "evidence" / "b3" / "jq_xr_check.csv": "b3/jq_xr_check.csv",
    ROOT / "evidence" / "parity_xr_check.json": "parity_xr_check.json",
}

# evidence-native files the report cites but that are not copied from out/
KEEP_IN_PLACE = {
    "parity_20261106.json",
    "parity_final_20261106.json",
    "parity_tax_adjusted.json",
    "b3/jq_nav_precise.csv",
    "b3/jq_xr_check.csv",
    "parity_xr_check.json",
    "b1_residual_attribution.json",
    "b1_b2_compare.json",
    "b5_gbbq.json",
    "c4_tolerance_matrix.json",
    "claims_consistency.json",
}


def main():
    EVIDENCE.mkdir(exist_ok=True)
    index = {}
    for source, name in MAP.items():
        if source == EVIDENCE / name:
            index[name] = {"source": str(source.relative_to(ROOT)),
                           "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                           "bytes": source.stat().st_size}
            continue
        if not source.exists():
            print("missing", source)
            continue
        target = EVIDENCE / name
        shutil.copyfile(source, target)
        index[name] = {"source": str(source.relative_to(ROOT)),
                       "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                       "bytes": target.stat().st_size}
    (EVIDENCE / "artifact_index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1))
    print(json.dumps({name: row["sha256"][:16] for name, row in index.items()}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
