"""Fast actual-window sizing while a separate whole-dataset audit continues.

This deliberately does not certify the full stored history. It verifies the
registered file SHA, immutable metadata and every block actually read. The
separate v04_readiness_python_capacity command performs full logical audit.
"""
import argparse
from collections import Counter
import importlib.util
from pathlib import Path
import resource
import sys
import time
import json

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.store import Store,canonical
from lqw.v04_partitioned import open_partitioned,file_sha256
from lqw.v04_python import run_python
spec=importlib.util.spec_from_file_location("capacity_source",Path(__file__).with_name("v04_readiness_python_capacity.py"))
source=importlib.util.module_from_spec(spec);spec.loader.exec_module(source)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("workspace","dataset","date","output"):
        p.add_argument("--"+name,required=True)
    args=p.parse_args(argv)
    target=Path(args.output);target.mkdir(parents=True,exist_ok=False)
    store=Store(args.workspace);record=store.get_document(args.dataset)
    path=store.root/record["data_file"]
    if not path.resolve().is_relative_to(store.root.resolve()):
        raise ValueError("input path outside registered workspace")
    started=time.monotonic()
    if file_sha256(path)!=record["file_sha256"]:
        raise ValueError("registered file SHA mismatch")
    data=open_partitioned(path,expected_identity=record["dataset_sha256"],verify=False)
    phase=time.monotonic()
    context=data.context(args.date,history_window=80)
    context_seconds=time.monotonic()-phase
    count=sum(len(rows)for rows in context["history"].values())
    print(json.dumps({"phase":"dispatch","context_seconds":context_seconds,"securities":len(context["securities"]),"history_rows":count}),flush=True)
    phase=time.monotonic()
    result=run_python(source.SOURCE,context,{"window":80},{"calls":0},resource_profile="market")
    dispatch_seconds=time.monotonic()-phase
    expected={"security_count":len(context["securities"]),"history_row_count":count,"security_ids":context["securities"],"decision_date":args.date}
    if result["output"]["capacity_proof"]!=expected:
        raise AssertionError("full input population was not retained")
    if file_sha256(path)!=record["file_sha256"]:
        raise ValueError("file changed during capacity measurement")
    summary={"dataset_id":args.dataset,"file_sha256":record["file_sha256"],"decision_date":args.date,
        "scope":"actual complete declared security set, 80 effective bars; no sampling",
        "whole_dataset_validation":"not_granted_by_this_capacity_probe; separate full logical audit required",
        "security_count":len(context["securities"]),"history_row_count":count,
        "membership_counts":dict(Counter(v["status"]for v in context["membership"].values())),
        "context_seconds":context_seconds,"dispatch_seconds":dispatch_seconds,"python_provenance":result["provenance"],
        "source_resolution_unresolved":[s["id"]for s in context.get("input_sources",[])if s.get("origin_status")],
        "read_statistics":data.statistics,"total_seconds":time.monotonic()-started,
        "parent_peak_resident_bytes":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*(1 if sys.platform=="darwin" else 1024)}
    (target/"summary.json").write_text(canonical(summary))
    (target/"python-output.json").write_text(canonical(result["output"]))
    print(json.dumps({k:summary[k]for k in("security_count","history_row_count","context_seconds","dispatch_seconds","parent_peak_resident_bytes")}),flush=True)
    data.close()
    return summary


if __name__=="__main__":
    main()
