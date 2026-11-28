"""Bounded, resumable research details; a partition never changes the universe."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import numpy as np

from .build_info import build_identity
from .contracts import ResearchBlocked, decimal
from .detail_store import DetailSink, DetailReader
from .store import digest
from .v04_inputs import Dataset
from .v04_strategy import normalize_factor, compute_factor
from .v04_research import validate_study, label_rows, diagnostics, date_block_uncertainty, split_by_label_intervals

PREVIEW_ROWS = 200


class DiagnosticAccumulator:
    """Only per-date statistics stay in memory; group membership is external."""
    def __init__(self, groups, dates, horizon):
        self.groups, self.dates, self.horizon = groups, dates, horizon
        self.daily, self.states = [], Counter()

    def add(self, rows, *, sink=None, kind="main"):
        part = diagnostics(rows, groups=self.groups, date_order=sorted({r["date"] for r in rows}), label_horizon=self.horizon)
        if sink is not None:
            for entry in part["daily"]:
                for group in entry["groups"]:
                    for sid in group.pop("members"):
                        sink.append("group_members", {"diagnostic": kind, "date": entry["date"], "group": group["group"], "security_id": sid})
                    group["members_table"] = "group_members"
                    group["members_diagnostic"] = kind
        self.merge(part)
        return {"daily": part["daily"], "sample_states": part["sample_states"]}

    def merge(self, part):
        self.daily.extend(part["daily"])
        self.states.update(part["sample_states"])

    def finish(self):
        result = diagnostics([], groups=self.groups, date_order=[], label_horizon=self.horizon)
        values = [row["rank_ic"] for row in self.daily if row["rank_ic"] is not None]
        result.update(daily=self.daily, sample_states=dict(self.states),
                      mean_rank_ic=sum(values)/len(values) if values else None, valid_ic_dates=len(values),
                      date_dependence=date_block_uncertainty(self.daily, date_order=self.dates, label_horizon=self.horizon))
        return result


def _factor_day(dataset, factor, study, day):
    label = study["label"]
    targets = {row["security_id"]: row for row in label_rows(dataset, [day],
        horizon=label["horizon"], as_of=label["as_of"], definition=label["definition"])}
    context = dataset.context(day, history_window=factor["window"] + 1, readonly_history=True)
    requested = [sid for sid in context["securities"] if context["membership"][sid]["status"] != "excluded"]
    python_runs = []
    values = compute_factor(factor, context, requested, provenance_sink=python_runs)
    rows, conditional = [], []
    for sid in requested:
        value, target = values[sid], targets[sid]
        member = context["membership"][sid]
        observed = deepcopy(value)
        if member["status"] == "unknown":
            value = {"status": "unknown_membership", "value": None, "reason": member["reason"]}
        rows.append({"date": day, "security_id": sid, "factor_status": value["status"], "factor_value": value["value"],
            "factor_reason": value.get("reason"), "label_status": target["status"], "label_value": target["value"],
            "label_reason": target["reason"], "label_start": target["label_start"], "label_end": target["label_end"],
            "membership_status": member["status"], "observed_factor_status": observed["status"],
            "observed_factor_value": observed["value"], "observed_label_status": target["observed_status"],
            "observed_label_value": target["observed_value"]})
        conditional.append({"date": day, "security_id": sid, "factor_status": observed["status"], "factor_value": observed["value"],
            "label_status": target["observed_status"], "label_value": target["observed_value"]})
    return rows, conditional, python_runs


def _ranks(rows):
    return [sid for _, sid in sorted(((decimal(row["factor_value"]), row["security_id"]) for row in rows
                                    if row["factor_status"] == "known"), key=lambda item: (-item[0], item[1]))]


def _distribution(rows, day):
    values = sorted(decimal(row["factor_value"]) for row in rows if row["factor_status"] == "known")
    n = len(values)
    return {"date": day, "requested": len(rows), "known": n,
        "mature": sum(row["label_status"] == "mature" for row in rows),
        "minimum": float(values[0]) if n else None, "maximum": float(values[-1]) if n else None,
        "median": float((values[(n-1)//2]+values[n//2])/2) if n else None}


def validate_factor_checkpoint(root, saved, *, security_count):
    """Reconcile a checkpoint against its complete, one-date source tables."""
    def check(condition):
        if not condition:
            raise ResearchBlocked("v04_factor_checkpoint", "因子检查点的完整样本、统计或分段与明细原件不一致。")
    reader = DetailReader(root / "research-details", saved["detail_refs"]["detail_id"])
    check(reader.refs == saved["detail_refs"])
    reader.verify()
    rows = list(reader.iter_rows("rows"))
    conditional = list(reader.iter_rows("conditional_rows"))
    coverage = list(reader.iter_rows("coverage"))
    day, study = saved["date"], saved["signature"]["study"]
    identifiers = [row["security_id"] for row in rows]
    check(len(set(identifiers)) == len(rows) <= security_count and all(row["date"] == day for row in rows))
    check(saved["row_count"] == len(rows)
          and saved["factors_complete"] == all(row["factor_status"] == "known" for row in rows)
          and saved["labels_complete"] == all(row["label_status"] == "mature" for row in rows)
          and saved["values_available"] == any(row["factor_status"] == "known" for row in rows))
    expected_conditional = [{"date": day, "security_id": row["security_id"],
        "factor_status": row["observed_factor_status"], "factor_value": row["observed_factor_value"],
        "label_status": row["observed_label_status"], "label_value": row["observed_label_value"]} for row in rows]
    check(conditional == expected_conditional)
    check(len(coverage) == len(rows) and {row["security_id"] for row in coverage} == set(identifiers)
          and all(row["date"] == day and row["status"] in {"covered", "missing", "unknown_membership"} for row in coverage))
    counts = Counter(row["status"] for row in coverage)
    if security_count > len(coverage):
        counts["excluded"] = security_count - len(coverage)
    summary = saved["coverage"]
    check(summary["counts"] == dict(counts) and summary["expected"] == len(coverage)
          and summary["covered"] == counts["covered"] and summary["rows"] == []
          and summary["complete"] == (len(coverage) > 0 and counts["covered"] == len(coverage))
          and summary["dataset_id"] == saved["signature"]["dataset_id"])
    members = []
    class MembershipSink:
        def append(self, table, row):
            check(table == "group_members")
            members.append(row)
    sink = MembershipSink()
    def part(values, kind):
        return DiagnosticAccumulator(study.get("groups", 5), [day], study["label"]["horizon"]).add(values, sink=sink, kind=kind)
    check(saved["main"] == part(rows, "main"))
    check(saved["conditional"] == part(conditional, "conditional"))
    split = study.get("split")
    expected_tables = {"rows", "conditional_rows", "coverage", "group_members"}
    if split:
        parts = split_by_label_intervals(rows, split["train_end"], split["validation_start"])
        expected = {}
        for name in ("training", "purged_overlap", "validation"):
            check(list(reader.iter_rows("split_" + name)) == parts[name])
            expected_tables.add("split_" + name)
            expected[name] = {"count": len(parts[name])}
            if name != "purged_overlap":
                expected[name]["diagnostics"] = part(parts[name], name)
        check(saved["splits"] == expected)
    else:
        check(saved["splits"] == {})
    check(list(reader.iter_rows("group_members")) == members and set(reader.tables) <= expected_tables)
    return reader, rows


def factor_study_streaming(data, factor, study, *, store, checkpoint_id=None, cancelled=None, progress=None):
    dataset = data if isinstance(data, Dataset) else Dataset(data)
    factor, registration = normalize_factor(factor), validate_study(study)
    days = [day for day in dataset.calendar if study["start_date"] <= day <= study["end_date"]]
    if not days:
        raise ResearchBlocked("study_dates", "研究期间没有已登记交易日。")
    label = study["label"]
    if not isinstance(label, dict) or not {"horizon", "as_of", "definition"} <= label.keys():
        raise ResearchBlocked("label_registration", "标签须明确期限、观察截止及价格口径。")
    signature = {"dataset_id": dataset.identity, "factor": factor, "study": study,
                 "source_sha256": build_identity()["source_sha256"], "checkpoint_id": checkpoint_id}
    session = digest(signature)
    groups, horizon = study.get("groups", 5), label["horizon"]
    main = DiagnosticAccumulator(groups, days, horizon)
    conditional_acc = DiagnosticAccumulator(groups, days, horizon)
    split = study.get("split")
    training = DiagnosticAccumulator(groups, [d for d in days if split and d <= split["train_end"]], horizon)
    validation = DiagnosticAccumulator(groups, [d for d in days if split and d >= split["validation_start"]], horizon)
    required = (factor["field"],) if factor["kind"] == "field" and factor["field"] != "circ_mv_yuan" else ("circ_mv",) if factor.get("field") == "circ_mv_yuan" else ("close",)
    if factor["price_basis"] == "adjusted" and factor["kind"] != "field":
        required += ("adj_factor",)
    preview, coverage_preview, daily_details, python_runs, turnover, distributions = [], [], [], [], [], []
    counts, split_counts, split_previews = Counter(), Counter(), {name: [] for name in ("training", "purged_overlap", "validation")}
    previous, total, factors_complete, labels_complete, values_available = None, 0, True, True, False
    for index, day in enumerate(days):
        if cancelled and cancelled():
            raise ResearchBlocked("cancelled", "研究已取消；已完成日期可恢复，未发布完整结果。")
        identity = "v04-factor-step-" + digest([session, day])
        try:
            saved = store.get_document(identity)
        except KeyError:
            saved = None
        if saved is None:
            sink = DetailSink(store.root / "research-details", compressed=True)
            try:
                rows, conditional_rows, py = _factor_day(dataset, factor, study, day)
                for row in rows:
                    sink.append("rows", row)
                for row in conditional_rows:
                    sink.append("conditional_rows", row)
                # Local accumulators prevent a crash before commit from adding
                # the same date twice to the final statistics after resumption.
                local = DiagnosticAccumulator(groups, [day], horizon)
                main_part = local.add(rows, sink=sink, kind="main")
                local = DiagnosticAccumulator(groups, [day], horizon)
                conditional_part = local.add(conditional_rows, sink=sink, kind="conditional")
                parts = split_by_label_intervals(rows, split["train_end"], split["validation_start"]) if split else None
                splits = {}
                if parts:
                    for name in ("training", "purged_overlap", "validation"):
                        for row in parts[name]:
                            sink.append("split_" + name, row)
                        part = {"count": len(parts[name])}
                        if name != "purged_overlap":
                            part["diagnostics"] = DiagnosticAccumulator(groups, [day], horizon).add(parts[name], sink=sink, kind=name)
                        splits[name] = part
                coverage = dataset.coverage([day], fields=required, row_sink=lambda row: sink.append("coverage", row), include_rows=False)
                refs = sink.finish()
                store.publish_detail_files(refs["detail_id"])
                saved = store.add_document("v04_factor_step", {"session_sha256": session, "signature": signature, "date": day,
                    "detail_refs": refs, "main": main_part, "conditional": conditional_part, "splits": splits,
                    "coverage": coverage, "python_runs": py, "row_count": len(rows),
                    "factors_complete": all(row["factor_status"] == "known" for row in rows),
                    "labels_complete": all(row["label_status"] == "mature" for row in rows),
                    "values_available": any(row["factor_status"] == "known" for row in rows)}, identity)
            except BaseException:
                sink.abort()
                raise
        if saved["kind"] != "v04_factor_step" or saved["session_sha256"] != session or saved["signature"] != signature or saved["date"] != day:
            raise ResearchBlocked("v04_factor_checkpoint", "因子研究检查点与本次输入、规则或源码不一致。")
        reader, rows = validate_factor_checkpoint(store.root, saved, security_count=len(dataset.securities))
        ordered = _ranks(rows)
        distributions.append(_distribution(rows, day))
        if previous is not None:
            common = sorted(set(previous) & set(ordered))
            stable = None
            if len(common) >= 3:
                before, after = {s:i for i,s in enumerate(previous)}, {s:i for i,s in enumerate(ordered)}
                stable = float(np.corrcoef([before[s] for s in common], [after[s] for s in common])[0, 1])
            turnover.append({"date": day, "common_count": len(common), "rank_stability": stable})
        previous = ordered
        preview.extend(rows[:max(0, PREVIEW_ROWS-len(preview))])
        if len(coverage_preview) < PREVIEW_ROWS:
            for row in reader.iter_rows("coverage"):
                if len(coverage_preview) < PREVIEW_ROWS:
                    coverage_preview.append(row)
        for name, part in saved["splits"].items():
            split_counts[name] += part["count"]
            if len(split_previews[name]) < PREVIEW_ROWS:
                for row in reader.iter_rows("split_" + name):
                    if len(split_previews[name]) < PREVIEW_ROWS:
                        split_previews[name].append(row)
        if saved["splits"]:
            training.merge(saved["splits"]["training"]["diagnostics"])
            validation.merge(saved["splits"]["validation"]["diagnostics"])
        main.merge(saved["main"])
        conditional_acc.merge(saved["conditional"])
        counts.update(saved["coverage"]["counts"])
        python_runs.extend(saved["python_runs"])
        total += saved["row_count"]
        factors_complete &= saved["factors_complete"]
        labels_complete &= saved["labels_complete"]
        values_available |= saved["values_available"]
        daily_details.append({"date": day, "checkpoint_id": identity, "detail_refs": saved["detail_refs"]})
        if progress:
            progress((index + 1) / len(days))
    expected = sum(count for status, count in counts.items() if status != "excluded")
    coverage = {"expected": expected, "covered": counts["covered"], "counts": dict(counts), "rows": coverage_preview,
        "rows_are_preview": True, "detail_table": "coverage", "complete": expected > 0 and counts["covered"] == expected,
        "evidence_kind": dataset.evidence, "dataset_id": dataset.identity}
    complete = coverage["complete"] and factors_complete and labels_complete
    from .v04_research import scope_membership_proven
    scope_proven = scope_membership_proven(dataset, study, days)
    split_report = None if not split else {**split_previews, "rows_are_preview": True, "row_counts": dict(split_counts),
        "detail_tables": {name: "split_" + name for name in split_previews},
        "policy": "actual_label_information_intervals_not_indicator_window", "training_diagnostics": training.finish(),
        "validation_diagnostics": validation.finish(), "claim": "固定时间分段的探索诊断；不宣称历史未见，不自动学习或调整参数"}
    return {"schema_version": "v04-factor-study-1", "status": "completed" if complete and scope_proven else "partial",
        "registration": registration, "dataset_id": dataset.identity, "evidence_kind": dataset.evidence, "factor": factor,
        "rows": preview, "rows_are_preview": True, "row_count": total, "detail_mode": "daily_artifacts", "daily_details": daily_details,
        "factor_distributions": distributions, "security_ids": sorted(dataset.securities),
        "python_runs": python_runs, "label_split": split_report, "coverage": coverage, "diagnostics": main.finish(),
        "rank_stability": turnover, "conditional_observation_diagnostics": {
            "scope": "已取得价格的条件性探索，资格未知仍留在主分母；不能称完整全市场或历史可投资股票池", "result": conditional_acc.finish()},
        "full_declared_scope_complete": bool(complete and scope_proven), "scope_evidence_missing": not scope_proven,
        "labels_complete": labels_complete, "daily_factor_values_available": values_available,
        "automatic_adoption": False, "conclusion": "待用户结合覆盖、样本依赖和反例形成结论，不自动采用。"}


def iter_detail_rows(store, result, table):
    """Every saved row in date order; previews are never export inputs."""
    if table in result.get("table_details", {}):
        for day in result["table_details"][table]:
            reader = DetailReader(store.root / "research-details", day["detail_refs"]["detail_id"])
            yield from reader.iter_rows(table)
    elif result.get("detail_mode") == "daily_artifacts":
        for day in result["daily_details"]:
            reader = DetailReader(store.root / "research-details", day["detail_refs"]["detail_id"])
            yield from reader.iter_rows(table)
    elif result.get("detail_refs") and table in result["detail_refs"]["tables"]:
        yield from DetailReader(store.root / "research-details", result["detail_refs"]["detail_id"]).iter_rows(table)
    else:
        yield from result.get(table, [])


def _layer_parts(rows, study, day, sink):
    groups, horizon, split = study.get("groups", 5), study["label"]["horizon"], study.get("split")
    base = DiagnosticAccumulator(groups, [day], horizon).add(rows, sink=sink, kind="base")
    retained = DiagnosticAccumulator(groups, [day], horizon).add([row for row in rows if row["retained_after_layer"]], sink=sink, kind="retained")
    splits = {}
    if split:
        parts = split_by_label_intervals(rows, split["train_end"], split["validation_start"])
        for name in ("training", "purged_overlap", "validation"):
            for row in parts[name]:
                sink.append("split_" + name, row)
            splits[name] = {"count": len(parts[name])}
            if name != "purged_overlap":
                splits[name]["diagnostics"] = DiagnosticAccumulator(groups, [day], horizon).add(parts[name], sink=sink, kind=name)
    return {"base": base, "retained": retained, "splits": splits, "row_count": len(rows)}


def validate_layer_checkpoint(root, saved):
    from .v04_objects import read_object
    signature = saved["signature"]
    reader = DetailReader(root / "research-details", saved["detail_refs"]["detail_id"])
    if reader.refs != saved["detail_refs"] or saved["session_sha256"] != digest(signature):
        raise ResearchBlocked("v04_layer_checkpoint", "策略因子诊断检查点身份不一致。")
    rows = list(reader.iter_rows("rows"))
    record = read_object(root, saved["record_ref"])
    layer = record.get("evaluation", {}).get("layer_results", [])[saved["layer_index"]]
    expected = [(sid, value["status"], value.get("value"), sid in set(layer.get("order_after", [])))
                for sid, value in sorted(layer.get("all_base_values", {}).items())]
    actual = [(row["security_id"], row["factor_status"], row.get("factor_value"), row["retained_after_layer"]) for row in rows]
    if (record["date"] != saved["date"] or layer["factor_version"] != saved["factor_version"]
            or layer.get("uses", []) != saved["uses"] or actual != expected or any(row["date"] != saved["date"] for row in rows)):
        raise ResearchBlocked("v04_layer_checkpoint", "策略因子样本与原始逐日决定不一致。")
    tables = {}
    class Sink:
        def append(self, table, row):
            tables.setdefault(table, []).append(row)
    recomputed = _layer_parts(rows, signature["study"], saved["date"], Sink())
    if any(saved.get(key) != value for key,value in recomputed.items()) or set(reader.tables) - {"rows", *tables}:
        raise ResearchBlocked("v04_layer_checkpoint", "策略因子统计或时间分段无法由完整样本重算。")
    for name, expected_rows in tables.items():
        if list(reader.iter_rows(name)) != expected_rows:
            raise ResearchBlocked("v04_layer_checkpoint", "策略因子的完整分组成员或分段样本不一致。")
    return reader, rows


def strategy_factor_diagnostics_streaming(dataset, daily, study, store, cancelled=None, checkpoint_id=None):
    dates = sorted({entry["date"] for entry in daily.entries}) if hasattr(daily, "entries") else sorted({record["date"] for record in daily})
    if not dates:
        return []
    label, groups, split = study["label"], study.get("groups", 5), study.get("split")
    layers = {}
    from .v04_objects import read_object, write_object
    signature = {"dataset_id": dataset.identity, "study": study, "source_sha256": build_identity()["source_sha256"], "checkpoint_id": checkpoint_id}
    session = digest(signature)
    entries = daily.entries if hasattr(daily, "entries") else [{"date": record["date"], "record_ref": write_object(store, record)} for record in daily]
    for entry in entries:
            record = read_object(store.root, entry["record_ref"])
            if cancelled and cancelled():
                raise ResearchBlocked("cancelled", "因子诊断已取消；连续账户检查点保留。")
            definitions = record.get("evaluation", {}).get("layer_results", [])
            if not definitions:
                continue
            labels = None
            for index, layer in enumerate(definitions):
                key = (index, layer["factor_version"])
                if key not in layers:
                    layers[key] = {"report": {"layer_index": index, "factor_version": layer["factor_version"], "uses": layer.get("uses", []),
                                             "rows": [], "rows_are_preview": True, "row_count": 0,
                                             "detail_mode": "daily_artifacts", "daily_details": []},
                        "base": DiagnosticAccumulator(groups, dates, label["horizon"]),
                        "retained": DiagnosticAccumulator(groups, dates, label["horizon"]),
                        "training": DiagnosticAccumulator(groups, [d for d in dates if split and d <= split["train_end"]], label["horizon"]),
                        "validation": DiagnosticAccumulator(groups, [d for d in dates if split and d >= split["validation_start"]], label["horizon"]),
                        "split_previews": {name: [] for name in ("training", "purged_overlap", "validation")}, "split_counts": Counter()}
                state = layers[key]
                identity = "v04-layer-step-" + digest([session, record["date"], index, layer["factor_version"]])
                try:
                    saved = store.get_document(identity)
                except KeyError:
                    saved = None
                if saved is None:
                    if labels is None:
                        labels = {row["security_id"]: row for row in label_rows(dataset, [record["date"]],
                            horizon=label["horizon"], as_of=label["as_of"], definition=label["definition"])}
                    kept, rows = set(layer.get("order_after", [])), []
                    for sid in sorted(layer.get("all_base_values", {})):
                        value = layer["all_base_values"][sid]
                        target = labels.get(sid, {"status": "missing", "value": None, "reason": "标签不在登记范围"})
                        rows.append({"date": record["date"], "security_id": sid, "factor_status": value["status"], "factor_value": value.get("value"),
                            "label_status": target["status"], "label_value": target.get("value"), "label_reason": target.get("reason"),
                            "retained_after_layer": sid in kept, "label_start": target.get("label_start"), "label_end": target.get("label_end")})
                    sink = DetailSink(store.root / "research-details", compressed=True)
                    try:
                        for row in rows:
                            sink.append("rows", row)
                        parts = _layer_parts(rows, study, record["date"], sink)
                        refs = sink.finish(); store.publish_detail_files(refs["detail_id"])
                        saved = store.add_document("v04_layer_step", {"signature": signature, "session_sha256": session,
                            "date": record["date"], "layer_index": index, "factor_version": layer["factor_version"], "uses": layer.get("uses", []),
                            "record_ref": entry["record_ref"], "detail_refs": refs, **parts}, identity)
                    except BaseException:
                        sink.abort(); raise
                if saved["signature"] != signature or saved["record_ref"] != entry["record_ref"]:
                    raise ResearchBlocked("v04_layer_checkpoint", "策略因子检查点绑定了不同输入或逐日决定。")
                reader, rows = validate_layer_checkpoint(store.root, saved)
                state["report"]["rows"].extend(rows[:max(0, PREVIEW_ROWS-len(state["report"]["rows"]))])
                state["report"]["row_count"] += len(rows)
                state["report"]["daily_details"].append({"date": record["date"], "checkpoint_id": identity, "detail_refs": saved["detail_refs"]})
                state["base"].merge(saved["base"])
                state["retained"].merge(saved["retained"])
                if split:
                    for name in ("training", "purged_overlap", "validation"):
                        state["split_counts"][name] += saved["splits"][name]["count"]
                        for row in reader.iter_rows("split_" + name):
                            if len(state["split_previews"][name]) < PREVIEW_ROWS:
                                state["split_previews"][name].append(row)
                        if name != "purged_overlap":
                            state[name].merge(saved["splits"][name]["diagnostics"])
    reports = []
    for state in layers.values():
            report = state["report"]
            report.update(base_hit_diagnostics=state["base"].finish(), retained_diagnostics=state["retained"].finish(),
                time_split=None if not split else {**state["split_previews"], "rows_are_preview": True,
                    "row_counts": dict(state["split_counts"]), "detail_tables": {name: "split_" + name for name in state["split_previews"]},
                    "policy": "actual_label_information_intervals_not_indicator_window", "training_diagnostics": state["training"].finish(),
                    "validation_diagnostics": state["validation"].finish(), "claim": "固定时间分段的探索诊断；不宣称历史未见，不自动学习或调整参数"},
                interpretation="基础命中与本层保留样本分别统计；标签仅供事后诊断，不进入当日策略，也不是账户净收益。")
            reports.append(report)
    return reports
