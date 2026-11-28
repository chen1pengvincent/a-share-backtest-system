"""Factor diagnostics, label provenance and independent macro research.

Grouped label returns are statistical diagnostics, never account net returns.
No path in this module adopts a strategy or sends a brokerage order.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from decimal import Decimal
import math

import numpy as np
from scipy.stats import rankdata

from .contracts import ResearchBlocked, decimal, integer, iso_date
from .store import digest
from .v04_inputs import Dataset, cutoff, timestamp
from .v04_strategy import compute_factor, normalize_factor


def validate_study(spec, kind="factor"):
    if not isinstance(spec, dict):
        raise ResearchBlocked("study", "研究须先登记问题和比较方法。")
    required = {"question", "hypothesis", "control", "seen_history", "selection_process", "conclusion_policy"}
    missing = [key for key in required if key not in spec or spec[key] in (None, "", [])]
    if missing:
        raise ResearchBlocked("study_registration", "研究开始前缺少：" + "、".join(sorted(missing)))
    if kind != "macro":
        for key in ("start_date", "end_date", "label", "scope"):
            if key not in spec:
                raise ResearchBlocked("study_registration", "研究缺少" + key)
        if iso_date(spec["start_date"]) > iso_date(spec["end_date"]):
            raise ResearchBlocked("study_dates", "研究起止日期倒置。")
        if spec["scope"] not in {"declared_full_shsz", "declared_subset"}:
            raise ResearchBlocked("study_scope", "须明确完整沪深应纳范围或主动选择的局部范围。")
    if "execution_observation_end" in spec:
        if kind not in {"backtest", "compare"}:
            raise ResearchBlocked("study_execution_boundary", "执行观察尾日仅用于连续账户回放，不能改变因子标签窗口。")
        if iso_date(spec["execution_observation_end"]) <= iso_date(spec["end_date"]):
            raise ResearchBlocked("study_execution_boundary", "执行观察尾日须晚于最后信号日。")
    result = deepcopy(spec)
    split = spec.get("split")
    if split is not None:
        if not isinstance(split, dict) or not {"train_end", "validation_start"} <= split.keys():
            raise ResearchBlocked("research_split", "训练验证切分须明确边界。")
        if iso_date(split["train_end"]) >= iso_date(split["validation_start"]):
            raise ResearchBlocked("research_split", "训练边界须早于验证起点。")
    # This platform does not certify unseen evidence based on free-text claims.
    result["validation_claim"] = "exploratory_or_previously_seen"
    result["kind"] = kind
    result["registration_sha256"] = digest(spec)
    return result


def backtest_dates(calendar, study):
    """Separate signal dates from the explicitly registered final observation."""
    days = [day for day in calendar if study["start_date"] <= day <= study["end_date"]]
    if not days:
        raise ResearchBlocked("v04_backtest_dates", "研究区间没有交易日。")
    observation_end = study.get("execution_observation_end")
    decisions = days if observation_end else days[:-1]
    if observation_end:
        next_index = calendar.index(days[-1]) + 1
        if next_index >= len(calendar) or calendar[next_index] != observation_end:
            raise ResearchBlocked("v04_backtest_execution_boundary", "执行观察尾日须为最后信号日紧邻的下一交易日，且已有日历和资料范围；不能跳日或延长信号范围。")
        days = [*days, observation_end]
    return days, decisions


def scope_membership_proven(dataset, study, days):
    if study["scope"] != "declared_full_shsz":
        return True
    from .v04_scope import membership_bound
    proof = dataset.data.get("full_shsz_membership_evidence", {})
    return bool(days and isinstance(proof, dict) and proof.get("status") == "verified"
        and membership_bound(dataset)
        and isinstance(proof.get("source_refs"), list) and bool(proof["source_refs"])
        and proof.get("security_ids_sha256") == digest(sorted(s for s,m in dataset.securities.items() if m["market"] in {"SSE", "SZSE"}))
        and proof.get("start_date", "9999-12-31") <= days[0]
        and proof.get("end_date", "0001-01-01") >= days[-1]
        and dataset.evidence != "synthetic")


def label_rows(dataset, days, *, horizon, as_of, definition="next_open_adjusted_close"):
    horizon = integer(horizon, "label horizon", 1)
    if horizon > 252:
        raise ResearchBlocked("label_horizon", "标签期限超过252交易日，须明确缩小研究。")
    iso_date(as_of)
    if definition not in {"next_open_adjusted_close", "next_open_raw_close"}:
        raise ResearchBlocked("label_definition", "标签价格口径未实现，不能改用另一种结果。")
    rows = []
    for day in days:
        index = dataset.calendar.index(day)
        entry_index, end_index = index + 1, index + horizon
        start = dataset.calendar[entry_index] if entry_index < len(dataset.calendar) else None
        end = dataset.calendar[end_index] if end_index < len(dataset.calendar) else None
        for sid in sorted(dataset.securities):
            membership = dataset.membership(sid, day)
            if membership["status"] == "excluded":
                continue
            result = {"date": day, "security_id": sid, "label_start": start, "label_end": end,
                      "horizon": horizon, "definition": definition, "value": None, "status": "not_mature", "reason": None}
            if end is None or end > as_of:
                result["reason"] = "标签观察窗口尚未成熟或超过登记日历边界"
            else:
                # The evaluator alone sees these future prices. They are never
                # copied into the factor or strategy context.
                opening = dataset.at(sid, start)
                closing = dataset.at(sid, end)
                if opening is None or closing is None:
                    result.update(status="missing", reason="标签价格缺失；不默认退市收益或补零")
                elif opening.get("suspended") is not False or closing.get("suspended") is not False:
                    result.update(status="missing", reason="标签端点停牌或停牌状态未知")
                elif opening.get("open") is None or closing.get("close") is None:
                    result.update(status="missing", reason="标签端点价格未知")
                else:
                    factor = Decimal(1)
                    if definition == "next_open_adjusted_close":
                        if opening.get("adj_factor") is None or closing.get("adj_factor") is None:
                            result.update(status="missing", reason="标签复权依据缺失")
                        else:
                            factor = decimal(closing["adj_factor"]) / decimal(opening["adj_factor"])
                    if result["status"] != "missing":
                        value = decimal(closing["close"]) * factor / decimal(opening["open"]) - 1
                        result.update(status="mature", value=str(value), reason=None,
                                      entry_price=opening["open"], exit_price=closing["close"], adjustment_ratio=str(factor))
            result["observed_status"], result["observed_value"] = result["status"], result["value"]
            if membership["status"] == "unknown":
                result.update(status="unknown_membership", value=None, reason=membership["reason"])
            rows.append(result)
    return rows


def date_block_uncertainty(daily, *, date_order=None, label_horizon=None):
    """One fixed exploratory estimate; securities never become bootstrap units."""
    seed, repetitions = 20261023, 2000
    dates = list(date_order) if date_order is not None else [row["date"] for row in daily]
    if dates != sorted(set(dates)):
        raise ResearchBlocked("diagnostic_calendar", "日期依赖诊断须使用递增且不重复的业务日历。")
    values = {row["date"]: row.get("rank_ic") for row in daily}
    # Missing IC dates break dependence runs; no artificial adjacency across gaps.
    segments, current = [], []
    for day in dates:
        if values.get(day) is None:
            if current:
                segments.append(current); current = []
        else:
            current.append(day)
    if current:
        segments.append(current)
    selected = max(segments, key=lambda segment: len(segment), default=[])
    selected_set = set(selected)
    n = len(selected)
    output = {"method": "circular_date_block_bootstrap_v1", "status": "insufficient_dates",
        "target": "mean_daily_rank_ic_on_longest_contiguous_valid_segment", "seed": seed,
        "resamples": repetitions, "confidence_level": 0.95, "interval": None,
        "label_horizon_sessions": label_horizon, "observed_dates": len(dates),
        "valid_dates": sum(values.get(day) is not None for day in dates), "selected_dates": selected,
        "excluded_dates": [day for day in dates if day not in selected_set], "segment_lengths": [len(s) for s in segments],
        "mean_on_selected_dates": sum(values[day] for day in selected) / n if n else None,
        "block_length_policy": "max(label_horizon,ceil(selected_date_count**(1/3))); not optimized on returns",
        "segment_policy": "longest contiguous valid segment; earliest on ties; missing dates split segments",
        "independent_sample_count": None, "independent_samples_claimed": False,
        "assumptions": ["选定日期段近似平稳且主要依赖能由日期区块保留。", "标签重叠长度只是区块长度下限，不能保证捕捉全部长期依赖。"],
        "limitations": ["区间为探索性日期依赖诊断，不校正多次研究筛选。", "若有缺失，区间只对应明确列出的连续日期段，不对应全部日期均值。", "日期数或可分区块数不等于已证明独立的样本数。"],
        "reference": "https://bashtage.github.io/arch/bootstrap/timeseries-bootstraps.html"}
    if type(label_horizon) is not int or not 1 <= label_horizon <= 252 or date_order is None:
        output.update(status="missing_dependence_inputs", reason="缺少明确标签期限或业务日历，不能推定相邻独立日期。")
        return output
    length = max(label_horizon, math.ceil(n ** (1 / 3))) if n else label_horizon
    minimum = max(20, 5 * length)
    output.update(block_length_sessions=length, minimum_dates=minimum, complete_nonoverlapping_blocks=n // length)
    if n < minimum:
        output["reason"] = "最长连续有效日期不足20日或不足5个区块，不计算不确定性区间。"
        return output
    series = np.asarray([values[day] for day in selected], dtype=float)
    generator = np.random.default_rng(seed)
    block_count = math.ceil(n / length)
    means = []
    offsets = np.arange(length)
    for _ in range(repetitions):
        starts = generator.integers(0, n, size=block_count)
        indices = ((starts[:, None] + offsets) % n).reshape(-1)[:n]
        means.append(float(series[indices].mean()))
    low, high = np.quantile(means, [0.025, 0.975], method="linear")
    output.update(status="estimated", reason=None, interval={"lower": float(low), "upper": float(high)},
                  standard_error=float(np.std(means, ddof=1)), random_generator="NumPy PCG64",
                  numpy_version=np.__version__)
    return output


def diagnostics(rows, *, groups=5, date_order=None, label_horizon=None):
    groups = integer(groups, "groups", 2)
    if groups > 20:
        raise ResearchBlocked("groups", "诊断分组最多20组。")
    by_date, states = defaultdict(list), Counter()
    for row in rows:
        if row.get("factor_status") == "known" and row.get("label_status") == "mature":
            by_date[row["date"]].append(row)
            states["valid"] += 1
        else:
            states["factor:" + str(row.get("factor_status"))] += 1
            states["label:" + str(row.get("label_status"))] += 1
            by_date.setdefault(row["date"], [])
    output = []
    for day, items in sorted(by_date.items()):
        entry = {"date": day, "valid_samples": len(items), "rank_ic": None, "groups": [], "high_minus_low": None, "status": "insufficient_samples"}
        if len(items) < max(3, groups):
            entry["reason"] = "该日有效样本不足以计算相关及分组"
            output.append(entry)
            continue
        ordered = sorted(items, key=lambda row: (decimal(row["factor_value"]), row["security_id"]))
        # Establish exact Decimal order before the bounded floating point
        # correlation. Converting prices first can collapse distinct ranks.
        def exact_ranks(values):
            positions, result = sorted(range(len(values)), key=lambda i: values[i]), [0.0] * len(values)
            start = 0
            while start < len(positions):
                end = start + 1
                while end < len(positions) and values[positions[end]] == values[positions[start]]:
                    end += 1
                rank = (start + 1 + end) / 2
                for index in positions[start:end]:
                    result[index] = rank
                start = end
            return np.asarray(result)
        xr = exact_ranks([decimal(row["factor_value"]) for row in ordered])
        yr = exact_ranks([decimal(row["label_value"]) for row in ordered])
        if float(np.ptp(xr)) == 0 or float(np.ptp(yr)) == 0:
            entry.update(status="undefined_ic", reason="常数因子或常数标签的相关系数未定义")
        else:
            entry.update(status="calculated", rank_ic=float(np.corrcoef(xr, yr)[0, 1]), reason=None)
        # Stable equal-count partition; ties keep the declared security-ID order.
        for number in range(groups):
            left, right = number * len(ordered) // groups, (number + 1) * len(ordered) // groups
            members = ordered[left:right]
            mean = sum(decimal(row["label_value"]) for row in members) / len(members)
            entry["groups"].append({"group": number + 1, "members": [r["security_id"] for r in members], "count": len(members), "mean_label_return": str(mean)})
        entry["high_minus_low"] = str(decimal(entry["groups"][-1]["mean_label_return"]) - decimal(entry["groups"][0]["mean_label_return"]))
        output.append(entry)
    values = [row["rank_ic"] for row in output if row["rank_ic"] is not None]
    return {"daily": output, "sample_states": dict(states), "mean_rank_ic": sum(values) / len(values) if values else None,
            "valid_ic_dates": len(values), "independent_sample_count": None,
            "date_dependence": date_block_uncertainty(output, date_order=date_order, label_horizon=label_horizon),
            "return_kind": "statistical_label_diagnostic_not_tradable_net_return",
            "tie_policy": "average_ranks_for_IC_security_id_for_equal_count_groups",
            "warnings": ["同日股票及重叠标签并非独立样本；未把股票数乘日期数当独立样本。", "分组标签收益未扣可执行账户费用，不能称可交易净收益。"]}


def split_by_label_intervals(rows, train_end, validation_start):
    train_end, validation_start = iso_date(train_end), iso_date(validation_start)
    if train_end >= validation_start:
        raise ResearchBlocked("research_split", "训练边界必须早于验证起点。")
    training, removed, validation = [], [], []
    for row in rows:
        if row["date"] <= train_end:
            if row.get("label_end") is None or row["label_end"] >= validation_start:
                removed.append({**row, "split_reason": "实际标签窗口跨越验证起点"})
            else:
                training.append(row)
        elif row["date"] >= validation_start:
            validation.append(row)
    return {"training": training, "purged_overlap": removed, "validation": validation,
            "policy": "actual_label_information_intervals_not_indicator_window"}


def time_split_diagnostics(rows, study, *, date_order=None):
    if not study.get("split"):
        return None
    parts = split_by_label_intervals(rows, study["split"]["train_end"], study["split"]["validation_start"])
    horizon = study.get("label", {}).get("horizon")
    training_dates = [d for d in date_order if d <= study["split"]["train_end"]] if date_order is not None else None
    validation_dates = [d for d in date_order if d >= study["split"]["validation_start"]] if date_order is not None else None
    return {**parts, "training_diagnostics": diagnostics(parts["training"], groups=study.get("groups",5), date_order=training_dates, label_horizon=horizon),
        "validation_diagnostics": diagnostics(parts["validation"], groups=study.get("groups",5), date_order=validation_dates, label_horizon=horizon),
        "claim": "固定时间分段的探索诊断；不宣称历史未见，不自动学习或调整参数"}


def factor_study(data, factor, study, *, cancelled=None, detail_store=None, checkpoint_id=None, progress=None):
    if detail_store is not None:
        from .v04_streaming import factor_study_streaming
        return factor_study_streaming(data, factor, study, store=detail_store, checkpoint_id=checkpoint_id,
                                      cancelled=cancelled, progress=progress)
    dataset = data if isinstance(data, Dataset) else Dataset(data)
    factor = normalize_factor(factor)
    registration = validate_study(study)
    days = [d for d in dataset.calendar if study["start_date"] <= d <= study["end_date"]]
    if not days:
        raise ResearchBlocked("study_dates", "研究期间没有已登记交易日。")
    label = study["label"]
    if not isinstance(label, dict) or not {"horizon", "as_of", "definition"} <= label.keys():
        raise ResearchBlocked("label_registration", "标签须明确期限、观察截止及价格口径。")
    all_rows, conditional_rows, previous_ranks, turnover, python_runs = [], [], None, [], []
    for day in days:
        if cancelled and cancelled():
            raise ResearchBlocked("cancelled", "研究已取消，未把部分结果标为完整。")
        label_map = {(row["date"], row["security_id"]): row for row in label_rows(dataset, [day],
            horizon=label["horizon"], as_of=label["as_of"], definition=label["definition"])}
        context = dataset.context(day, history_window=factor["window"] + 1, readonly_history=True)
        requested = [sid for sid in context["securities"] if context["membership"][sid]["status"] != "excluded"]
        values = compute_factor(factor, context, requested, provenance_sink=python_runs)
        known = []
        for sid in requested:
            value, label_value = values[sid], label_map[day, sid]
            member = context["membership"][sid]
            observed_factor = deepcopy(value)
            if member["status"] == "unknown":
                value = {"status": "unknown_membership", "value": None, "reason": member["reason"]}
            all_rows.append({"date": day, "security_id": sid, "factor_status": value["status"], "factor_value": value["value"],
                             "factor_reason": value["reason"], "label_status": label_value["status"], "label_value": label_value["value"],
                             "label_reason": label_value["reason"], "label_start": label_value["label_start"], "label_end": label_value["label_end"],
                             "membership_status": member["status"], "observed_factor_status": observed_factor["status"], "observed_factor_value": observed_factor["value"],
                             "observed_label_status": label_value["observed_status"], "observed_label_value": label_value["observed_value"]})
            conditional_rows.append({"date": day, "security_id": sid, "factor_status": observed_factor["status"], "factor_value": observed_factor["value"],
                                     "label_status": label_value["observed_status"], "label_value": label_value["observed_value"]})
            if value["status"] == "known":
                known.append((decimal(value["value"]), sid))
        ordered = [sid for _, sid in sorted(known, key=lambda item: (-item[0], item[1]))]
        if previous_ranks is not None:
            common = sorted(set(previous_ranks) & set(ordered))
            stable = None
            if len(common) >= 3:
                before, after = {s:i for i,s in enumerate(previous_ranks)}, {s:i for i,s in enumerate(ordered)}
                stable = float(np.corrcoef([before[s] for s in common], [after[s] for s in common])[0, 1])
            turnover.append({"date": day, "common_count": len(common), "rank_stability": stable})
        previous_ranks = ordered
    report = diagnostics(all_rows, groups=study.get("groups", 5), date_order=days, label_horizon=label["horizon"])
    required_fields = (factor["field"],) if factor["kind"] == "field" and factor["field"] != "circ_mv_yuan" else ("circ_mv",) if factor.get("field") == "circ_mv_yuan" else ("close",)
    if factor["price_basis"] == "adjusted" and factor["kind"] != "field":
        required_fields += ("adj_factor",)
    coverage = dataset.coverage(days, fields=required_fields)
    factors_complete = all(row["factor_status"] == "known" for row in all_rows)
    labels_complete = all(row["label_status"] == "mature" for row in all_rows)
    complete = coverage["complete"] and factors_complete and labels_complete
    scope_proven = scope_membership_proven(dataset, study, days)
    status = "completed" if complete and scope_proven else "partial"
    split = study.get("split")
    split_report = time_split_diagnostics(all_rows, study, date_order=days)
    return {"schema_version": "v04-factor-study-1", "status": status, "registration": registration,
            "dataset_id": dataset.identity, "evidence_kind": dataset.evidence, "factor": factor, "rows": all_rows,
            "python_runs": python_runs, "label_split": split_report,
            "coverage": coverage, "diagnostics": report, "rank_stability": turnover,
            "conditional_observation_diagnostics": {"scope": "已取得价格的条件性探索，资格未知仍留在主分母；不能称完整全市场或历史可投资股票池",
                "result": diagnostics(conditional_rows, groups=study.get("groups", 5), date_order=days, label_horizon=label["horizon"])},
            "full_declared_scope_complete": bool(complete and scope_proven),
            "scope_evidence_missing": not scope_proven, "labels_complete": labels_complete,
            "daily_factor_values_available": any(row["factor_status"] == "known" for row in all_rows),
            "automatic_adoption": False, "conclusion": "待用户结合覆盖、样本依赖和反例形成结论，不自动采用。"}


def strategy_factor_diagnostics(dataset, daily, study, *, detail_store=None, cancelled=None, checkpoint_id=None):
    """Evaluate future labels only after all account decisions are frozen."""
    if detail_store is not None:
        from .v04_streaming import strategy_factor_diagnostics_streaming
        return strategy_factor_diagnostics_streaming(dataset, daily, study, detail_store, cancelled=cancelled, checkpoint_id=checkpoint_id)
    dates = sorted({r["date"] for r in daily})
    if not dates:
        return []
    label = study["label"]
    labels = {(r["date"],r["security_id"]):r for r in label_rows(dataset, dates,
        horizon=label["horizon"],as_of=label["as_of"],definition=label["definition"])}
    layers = {}
    for record in daily:
        for index, layer in enumerate(record.get("evaluation",{}).get("layer_results",[])):
            key = (index,layer["factor_version"])
            report = layers.setdefault(key,{"layer_index":index,"factor_version":layer["factor_version"],"uses":layer.get("uses",[]),"rows":[]})
            kept = set(layer.get("order_after",[]))
            for sid in sorted(layer.get("all_base_values", {})):
                value = layer["all_base_values"][sid]
                target=labels.get((record["date"],sid),{"status":"missing","value":None,"reason":"标签不在登记范围"})
                report["rows"].append({"date":record["date"],"security_id":sid,"factor_status":value["status"],"factor_value":value.get("value"),
                    "label_status":target["status"],"label_value":target.get("value"),"label_reason":target.get("reason"),
                    "retained_after_layer":sid in kept,"label_start":target.get("label_start"),"label_end":target.get("label_end")})
    for report in layers.values():
        report["base_hit_diagnostics"]=diagnostics(report["rows"],groups=study.get("groups",5),date_order=dates,label_horizon=label["horizon"])
        report["retained_diagnostics"]=diagnostics([r for r in report["rows"] if r["retained_after_layer"]],groups=study.get("groups",5),date_order=dates,label_horizon=label["horizon"])
        report["time_split"]=time_split_diagnostics(report["rows"],study,date_order=dates)
        report["interpretation"]="基础命中与本层保留样本分别统计；标签仅供事后诊断，不进入当日策略，也不是账户净收益。"
    return list(layers.values())


def validate_macro_observations(observations):
    if not isinstance(observations, list) or not observations:
        raise ResearchBlocked("macro_observations", "宏观研究须提供原始发布资料。")
    output, seen = [], set()
    for item in observations:
        required = {"series", "period", "value", "unit", "published_at", "acquired_at", "source_url", "source_text", "evidence_kind", "revision"}
        if not isinstance(item, dict) or required - item.keys():
            raise ResearchBlocked("macro_observation", "宏观资料须区分观察期、发布、取得、版本、单位和原文。")
        if item["evidence_kind"] not in {"recorded", "reconstructed", "latest_series"}:
            raise ResearchBlocked("macro_evidence", "宏观资料证据等级无效。")
        published, acquired = timestamp(item["published_at"]), timestamp(item["acquired_at"])
        if acquired < published:
            raise ResearchBlocked("macro_times", "取得时间不能早于该原件发布时间。")
        if not all(isinstance(item[k], str) and item[k].strip() for k in ("series", "period", "unit", "source_url", "source_text", "revision")):
            raise ResearchBlocked("macro_source", "来源、原文和单位不能留空。")
        key = (item["series"], item["period"], item["revision"])
        if key in seen:
            raise ResearchBlocked("macro_revision", "宏观版本重复。")
        seen.add(key)
        result = deepcopy(item)
        result["value"] = str(decimal(item["value"]))
        result["source_content_sha256"] = digest(item["source_text"])
        result["id"] = digest({k: v for k, v in result.items() if k != "id"})
        output.append(result)
    return output


def macro_as_of(observations, at, *, require_recorded=False):
    instant, chosen = timestamp(at), {}
    for item in validate_macro_observations(observations):
        if timestamp(item["published_at"]) > instant:
            continue
        if require_recorded and (item["evidence_kind"] != "recorded" or timestamp(item["acquired_at"]) > instant):
            continue
        key = (item["series"], item["period"])
        old = chosen.get(key)
        if old and timestamp(old["published_at"]) == timestamp(item["published_at"]):
            raise ResearchBlocked("macro_revision_conflict", "同一宏观时点存在冲突版本，须核对原件。")
        if old is None or timestamp(item["published_at"]) > timestamp(old["published_at"]):
            chosen[key] = item
    return [chosen[key] for key in sorted(chosen)]


def macro_study(observations, study):
    registration = validate_study(study, "macro")
    required = {"as_of", "supporting_evidence", "opposing_evidence", "limitations", "conclusion", "not_applicable"}
    if required - study.keys():
        raise ResearchBlocked("macro_study", "独立宏观研究须有支持、反证、局限、结论及不适用字段说明。")
    for key in ("supporting_evidence", "opposing_evidence", "limitations"):
        if not isinstance(study[key], list) or not study[key]:
            raise ResearchBlocked("macro_study", "必须记录支持、反证和局限，不能只保留支持性材料。")
    originals = validate_macro_observations(observations)
    selected = macro_as_of(originals, study["as_of"])
    if not selected:
        raise ResearchBlocked("macro_asof_empty", "所选历史时点没有可证明已发布的宏观资料。")
    return {"schema_version": "v04-macro-study-1", "status": "completed", "registration": registration,
            "observations": originals, "as_of_observations": selected,
            "observation_period_count": len({x["period"] for x in selected}),
            "conclusion": study["conclusion"], "supporting_evidence": study["supporting_evidence"],
            "opposing_evidence": study["opposing_evidence"], "limitations": study["limitations"],
            "not_applicable": study["not_applicable"], "formal_macro_rule": None,
            "linked_strategy_verified": False, "automatic_adoption": False}
