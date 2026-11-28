"""Profile complete real-market windows without placing orders or sampling IDs."""
from __future__ import annotations

import argparse
from collections import Counter
import gc
import hashlib
import json
from pathlib import Path
import resource
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.contracts import ResearchBlocked
from lqw.store import Store,canonical
from lqw.v04_service import load_dataset
from lqw.v04_inputs import input_manifest
from lqw.v04_python import run_python
from lqw.v04_strategy import (evaluate_strategy,history_window_for_strategy,
                              normalize_strategy,test_strategy)
from v04_readiness_python_capacity import SOURCE


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def rss():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform=="darwin" else 1024)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace",required=True)
    parser.add_argument("--dataset",required=True)
    parser.add_argument("--kind",choices=("momentum","bbi_pullback","python"),required=True)
    parser.add_argument("--dates",required=True,help="Comma-separated real exchange dates, in order")
    parser.add_argument("--output",required=True)
    args=parser.parse_args(argv)
    dates=args.dates.split(",")
    if dates != sorted(set(dates)):
        parser.error("dates must be sorted and unique")
    target=Path(args.output)
    target.mkdir(parents=True,exist_ok=False)
    code_paths=[Path(__file__),*[ROOT/"lqw"/name for name in
        ("v04_inputs.py","v04_partitioned.py","v04_corporate_partitions.py","v04_immutable.py","v04_python.py","v04_python_child.py","v04_strategy.py","v04_service.py")]]
    code={path.name:sha(path) for path in code_paths}
    started=time.monotonic();store=Store(args.workspace)
    data=load_dataset(store,args.dataset)
    load_seconds=time.monotonic()-started
    initial_statistics=dict(data.statistics)
    spec=normalize_strategy(test_strategy(args.kind)) if args.kind != "python" else None
    window=history_window_for_strategy(spec) if spec else 80
    summary={"dataset_id":args.dataset,"dataset_sha256":data.identity,"dataset_row_count":data.row_count,
        "kind":args.kind,"history_window":window,"dates":dates,"load_seconds":load_seconds,
        "initial_reader_statistics":initial_statistics,"code_hashes":code,"steps":[],
        "limitations":["This profiles full declared decision windows and the actual native evaluator or controlled Python dispatch.",
            "It does not publish orders, maintain a trading account, establish complete historical event coverage, or certify a completed multi-year study."]}
    state={}
    failure=None
    try:
        for on in dates:
            step={"date":on,"status":"running"};before_stats=dict(data.statistics);step_started=time.monotonic()
            summary["steps"].append(step)
            before=time.monotonic();context=data.context(on,history_window=window,readonly_history=True)
            step["context_seconds"]=time.monotonic()-before
            expected=sorted(data.securities)
            if context["securities"] != expected:
                raise AssertionError("context changed the full declared security denominator")
            step.update(security_count=len(expected),history_row_count=sum(len(rows) for rows in context["history"].values()),
                        membership_counts=dict(Counter(row["status"] for row in context["membership"].values())),
                        current_rule_count=sum(bool((row or {}).get("rule")) for row in context["current"].values()),
                        current_next_session_count=sum(bool((row or {}).get("next_session")) for row in context["current"].values()))
            before=time.monotonic();manifest=input_manifest(context);step["manifest_seconds"]=time.monotonic()-before
            step.update(input_sha256=manifest["input_sha256"],source_count=len(manifest["sources"]),
                        source_resolution_complete=manifest["source_resolution_complete"],
                        unresolved_sources=[source for source in manifest["sources"] if source.get("origin_status")])
            before=time.monotonic()
            if spec:
                result=evaluate_strategy(spec,context,state=state)
                state=result["state"]
                if [row["security_id"] for row in result["universe_results"]] != expected:
                    raise AssertionError("native evaluator skipped a declared security")
                step.update(result_status_counts=dict(Counter(row["status"] for row in result["universe_results"])),
                            candidate_count=len(result["candidates"]),result_sha256=hashlib.sha256(canonical(result).encode()).hexdigest())
            else:
                result=run_python(SOURCE,context,{"window":window},state,resource_profile="market")
                proof=result["output"]["capacity_proof"]
                if proof != {"security_count":len(expected),"history_row_count":step["history_row_count"],"security_ids":expected,"decision_date":on}:
                    raise AssertionError("controlled Python did not consume the entire supplied window")
                if set(result["output"]["factors"]) != set(expected):
                    raise AssertionError("Python factor denominator changed")
                state=result["output"]["state"]
                step.update(python_provenance=result["provenance"],
                            result_status_counts=dict(Counter(row["status"] for row in result["output"]["factors"].values())))
            step.update(evaluate_seconds=time.monotonic()-before,total_seconds=time.monotonic()-step_started,
                        peak_resident_bytes=rss(),status="completed",
                        reader_statistics_delta={key:value-before_stats.get(key,0) for key,value in data.statistics.items()})
            (target/"summary.json").write_text(canonical(summary))
            print(json.dumps({key:value for key,value in step.items() if key not in {"python_provenance","unresolved_sources"}},ensure_ascii=False),flush=True)
            del context,manifest,result
            gc.collect()
    except ResearchBlocked as exc:
        failure=exc
        step.update(status="blocked",error_code=exc.code,error=str(exc),peak_resident_bytes=rss(),
                    total_seconds=time.monotonic()-step_started)
    finally:
        data.close()
        summary.update(status="blocked" if failure else "completed",total_seconds=time.monotonic()-started,
                       peak_resident_bytes=rss(),source_files_changed_during_run=[path.name for path in code_paths if sha(path)!=code[path.name]])
        (target/"summary.json").write_text(canonical(summary))
    if failure:
        raise failure
    return summary


if __name__=="__main__":
    main()
