"""Bind the fixed real-data studies to saved inputs, then use the normal queue.

This script never adopts a strategy, changes an account, sends market requests,
or manually marks a task running/succeeded. The application worker owns that.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from lqw.store import Store, canonical, digest, utcnow
from lqw import v04_service as service
from lqw.v04_research import validate_study

REGISTRATION = ROOT / "evidence/v04-readiness/study-registration-v1.json"
REGISTRATION_SHA = "178d07bc7fb037d6e1bab8e897692f5c2416a9726e6e832d6995e668a42ac773"
TYPES = ("factor", "effects", "python_strategy", "python_factor", "bbi")


def bounded_calendar_days(data, boundary, *, history_window):
    """Calendar coverage includes holidays; observation rows contain open days."""
    coverage = data.data.get("calendar_coverage") or {}
    if (not coverage.get("source_refs") or not isinstance(coverage.get("start_date"), str)
            or not isinstance(coverage.get("end_date"), str)
            or coverage["start_date"] > boundary["start_date"] or coverage["end_date"] < boundary["end_date"]):
        raise ValueError("BBI交易所日历依据尚未覆盖登记的完整边界")
    days = [day for day in data.calendar if boundary["start_date"] <= day <= boundary["end_date"]]
    if not days or data.calendar.index(days[-1]) + 1 >= len(data.calendar):
        raise ValueError("BBI资料没有覆盖完整研究区间及最后信号的下一交易日")
    if data.calendar.index(days[0]) + 1 < history_window:
        raise ValueError("BBI首个研究日以前缺少完整指标预热日历；不能缩短研究起点")
    return days


def bind(store, dataset_id, selected):
    raw = REGISTRATION.read_bytes()
    if hashlib.sha256(raw).hexdigest() != REGISTRATION_SHA:
        raise ValueError("原研究登记已变化，不能据运行结果重新选参")
    registration = json.loads(raw)
    data_record = service.document(store, dataset_id, "v04_dataset")
    if data_record["evidence_kind"] == "synthetic" or not data_record.get("source_evidence_id"):
        raise ValueError("真实研究必须绑定保留原件的资料，不能使用合成或未封存资料")
    data = service.load_dataset(store, dataset_id)
    definitions = [service.save_strategy(store, value) for value in registration["strategies"]]
    python = service.save_strategy(store, registration["python_strategy"])
    bbi = service.save_strategy(store, registration["bbi"])
    account_study = deepcopy(registration["study"])
    if any(name in selected for name in ("effects", "python_strategy")):
        last = account_study["end_date"]
        if last not in data.calendar or data.calendar.index(last) + 1 >= len(data.calendar):
            raise ValueError("连续账户研究缺少最后信号日的下一交易日观察")
        account_study["execution_observation_end"] = data.calendar[data.calendar.index(last) + 1]
    base = {"dataset_id": dataset_id, "study": account_study,
            "initial_cash": registration["initial_cash"], "corporate_policy": registration["corporate_policy"]}
    requests = {
        "factor": {"type": "factor", "dataset_id": dataset_id, "study": registration["study"], "factor": registration["factor"]},
        "effects": {**base, "type": "compare", "strategy_id": definitions[0]["id"], "variant_strategy_ids": [v["id"] for v in definitions[1:]]},
        "python_strategy": {**base, "type": "backtest", "strategy_id": python["id"]},
        "python_factor": {"type": "factor", "dataset_id": dataset_id, "study": registration["study"], "factor": registration["python_factor"]},
    }
    if "bbi" in selected:
        boundary = registration["bbi_interval"]
        days = bounded_calendar_days(data, boundary, history_window=registration["bbi"]["entry"]["window"])
        study = deepcopy(registration["study"])
        study.update(start_date=days[0], end_date=days[-1], split=boundary["split"],
            question="固定BBI新版在2012年至2026年10月1日边界内的连续账户、费用、权益和未完成范围",
            control="固定已登记BBI参数和严格B执行，连续账户按2012—2021及之后分别报告",
            selection_process="沿用原登记BBI版本与完整日期范围；只按已保存交易所日历确定首末交易日，不按结果选参")
        study["label"]["as_of"] = data.calendar[-1]
        study["execution_observation_end"] = data.calendar[data.calendar.index(days[-1]) + 1]
        requests["bbi"] = {**base, "type": "backtest", "strategy_id": bbi["id"], "study": study}
    requests = {name: requests[name] for name in selected}
    for name, request in requests.items():
        study = request["study"]
        validate_study(study, request["type"])
        if study["start_date"] not in data.calendar or study["end_date"] not in data.calendar or study["label"]["as_of"] not in data.calendar:
            raise ValueError(name + "：资料没有覆盖登记的完整研究日期和标签观察日")
    identity = build_identity()
    value = {"schema_version": "v04-readiness-research-binding-1", "registration_sha256": REGISTRATION_SHA,
        "registration_time": registration["registered_at"], "dataset_id": dataset_id,
        "source_evidence_id": data_record["source_evidence_id"], "data_file_sha256": data_record["file_sha256"],
        "evidence_kind": data_record["evidence_kind"], "candidate_count": len(data.securities),
        "requests": requests, "implementation": {key: identity[key] for key in ("source_sha256", "python", "sqlite", "architecture")},
        "parameters_reselected": False, "automatic_adoption": False}
    if hasattr(data, "close"):
        data.close()
    return store.add_document("v04_research_registration", value, "v04-readiness-binding-" + digest(value))


def dispatch(store, binding):
    identity = build_identity()
    if binding["implementation"] != {key: identity[key] for key in binding["implementation"]}:
        raise ValueError("绑定后源码或运行环境变化，须保留旧绑定并重新登记，不能混用结果")
    source = service.document(store, binding["dataset_id"], "v04_dataset")
    if source["file_sha256"] != binding["data_file_sha256"]:
        raise ValueError("绑定资料身份不一致")
    return {name: store.enqueue("v04_research", request, "readiness-study-" + digest([binding["id"], name]))
            for name, request in binding["requests"].items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--types", nargs="+", choices=TYPES, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--dispatch", action="store_true", help="执行已登记范围，通过正式队列派发；须先完成资源额度登记")
    args = parser.parse_args()
    store = Store(args.workspace.resolve())
    binding = bind(store, args.dataset_id, list(dict.fromkeys(args.types)))
    result = {"bound_at": utcnow(), "binding": binding, "tasks": dispatch(store, binding) if args.dispatch else {},
              "dispatched": args.dispatch, "real_market_cycle_observed": False}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        stream.write(canonical(result))
    print(json.dumps({"binding_id": binding["id"], "dispatched": args.dispatch,
        "tasks": {key: value["id"] for key, value in result["tasks"].items()}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
