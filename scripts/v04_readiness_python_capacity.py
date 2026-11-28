"""Measure an actual preserved full-market decision window, without subsampling."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import resource
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.store import Store,canonical
from lqw.v04_service import load_dataset
from lqw.v04_inputs import input_manifest
from lqw.v04_python import run_python

SOURCE = '''def evaluate(context, parameters, state):
    factors = {}
    row_count = 0
    seen = []
    for sid in context["securities"]:
        bars = context["history"].get(sid, [])
        row_count += len(bars)
        seen.append(sid)
        if context["membership"][sid]["status"] != "included":
            factors[sid] = {"value":None,"status":"missing","reason":"outside_or_unproved_membership"}
        elif len(bars) != parameters["window"] or any(b.get("close") is None for b in bars):
            factors[sid] = {"value":None,"status":"missing","reason":"incomplete_price_window"}
        else:
            values = [float(b["close"]) for b in bars]
            factors[sid] = {"value":values[-1] / values[0] - 1,"status":"known"}
    return {"factors":factors,"state":{"calls":(state or {}).get("calls",0)+1},
        "capacity_proof":{"security_count":len(seen),"history_row_count":row_count,
                          "security_ids":seen,"decision_date":context["date"]}}
'''


def hash_file(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda:stream.read(1024*1024),b""):
            h.update(block)
    return h.hexdigest()


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace",required=True)
    p.add_argument("--dataset",required=True)
    p.add_argument("--date",required=True)
    p.add_argument("--window",type=int,default=80)
    p.add_argument("--output",required=True)
    args=p.parse_args(argv)
    target=Path(args.output)
    if target.exists():
        p.error("output already exists; preserve previous measurement")
    target.mkdir(parents=True)
    code_paths=[Path(__file__),*[ROOT/"lqw"/name for name in
        ("v04_inputs.py","v04_partitioned.py","v04_python.py","v04_python_child.py")]]
    code={path.name:hash_file(path)for path in code_paths}
    started=time.monotonic();store=Store(args.workspace)
    print(json.dumps({"phase":"cold_load_and_full_verify","dataset_id":args.dataset}),flush=True)
    data=load_dataset(store,args.dataset)
    cold_seconds=time.monotonic()-started
    cold_statistics=dict(data.statistics)
    validation_proof=data.export_validation_proof()
    (target/"validation-proof.json").write_text(canonical(validation_proof))
    before=time.monotonic()
    reopened=load_dataset(store,args.dataset)
    warm_seconds=time.monotonic()-before
    warm_statistics=dict(reopened.statistics)
    reopened.close()
    print(json.dumps({"phase":"build_complete_decision_window","cold_load_seconds":cold_seconds,
                      "warm_load_seconds":warm_seconds,"dataset_row_count":data.row_count}),flush=True)
    before=time.monotonic()
    context=data.context(args.date,history_window=args.window)
    context_seconds=time.monotonic()-before
    before=time.monotonic()
    manifest=input_manifest(context)
    manifest_seconds=time.monotonic()-before
    input_rows=sum(len(v)for v in context["history"].values())
    expected=list(context["securities"])
    print(json.dumps({"phase":"isolated_python","security_count":len(expected),"history_row_count":input_rows,
                      "context_seconds":context_seconds,"manifest_seconds":manifest_seconds,"source_count":len(manifest["sources"])}),flush=True)
    before=time.monotonic()
    result=run_python(SOURCE,context,{"window":args.window},{"calls":0},resource_profile="market")
    dispatch_seconds=time.monotonic()-before
    proof=result["output"]["capacity_proof"]
    if proof != {"security_count":len(expected),"history_row_count":input_rows,"security_ids":expected,"decision_date":args.date}:
        raise AssertionError("Python process did not consume the full declared context")
    if set(result["output"]["factors"]) != set(expected):
        raise AssertionError("factor denominator differs from declared security set")
    summary={"dataset_id":args.dataset,"dataset_logical_sha256":data.identity,"dataset_row_count":data.row_count,
        "dataset_evidence_kind":data.evidence,"decision_date":args.date,"history_window":args.window,
        "security_count":len(expected),"history_row_count":input_rows,
        "membership_counts":dict(Counter(v["status"]for v in context["membership"].values())),
        "factor_status_counts":dict(Counter(v["status"]for v in result["output"]["factors"].values())),
        "cold_load_seconds":cold_seconds,"cold_load_statistics":cold_statistics,
        "warm_load_seconds":warm_seconds,"warm_load_statistics":warm_statistics,
        "context_seconds":context_seconds,"manifest_seconds":manifest_seconds,"dispatch_seconds":dispatch_seconds,
        "input_manifest":manifest,"python_provenance":result["provenance"],
        "process_peak_resident_bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*(1 if sys.platform=="darwin" else 1024),
        "code_hashes":code,"source_files_changed_during_run":[path.name for path in code_paths if hash_file(path)!=code[path.name]],
        "total_seconds":time.monotonic()-started,
        "limitations":["This validates one actual full-market 80-bar dispatch and full stored dataset verification, not a completed multi-year study.",
            "The simple price-ratio factor is a capacity probe; no profitability or historical contemporaneous availability is claimed."]}
    (target/"summary.json").write_text(canonical(summary))
    (target/"python-output.json").write_text(canonical(result["output"]))
    (target/"factor.py").write_text(SOURCE)
    data.close()
    print(json.dumps({"phase":"completed","security_count":len(expected),"history_row_count":input_rows,
        "dispatch_seconds":dispatch_seconds,"total_seconds":summary["total_seconds"],
        "parent_peak_resident_bytes":summary["process_peak_resident_bytes"]}),flush=True)
    return summary


if __name__=="__main__":
    main()
