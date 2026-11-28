"""Frozen-family, joint-date bootstrap of net account return increments.

The p-value concerns only the mean increment; no transfer to Sharpe or win rate.
"""
from __future__ import annotations

from datetime import date
import hashlib
import importlib.metadata
import json
import math

RESEARCH_VERSION = "joint-stationary-centered-mean-holm-v1"


class ResearchError(ValueError):
    pass


def _date(value):
    if type(value) is not str:
        raise ResearchError("INVALID_DATE")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise ResearchError("INVALID_DATE") from None
    if parsed.isoformat() != value:
        raise ResearchError("INVALID_DATE")
    return parsed


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def rolling_splits(dates: list[str], label_ends: dict[str, str | None]) -> list[dict]:
    """3 calendar years train, 1 tune, 1 test; purge using actual label end.

    Returned folds retain all same-day securities in the same partition.
    Missing label end is an unknown target, not a guessed fixed-day horizon.
    Partial boundary years never masquerade as a complete training/test year.
    """
    if not isinstance(dates, list) or not dates or any(type(day) is not str for day in dates) or dates != sorted(set(dates)) or not isinstance(label_ends, dict):
        raise ResearchError("INVALID_DATE_CALENDAR")
    parsed = [_date(day) for day in dates]
    if set(label_ends) != set(dates):
        raise ResearchError("LABEL_END_COVERAGE_MISMATCH")
    for day, end in label_ends.items():
        if end is not None and _date(end) < _date(day):
            raise ResearchError("LABEL_END_PRECEDES_SIGNAL")
    # A calendar is provided by the data layer. Coverage must reach both ends of
    # a year; early-January / late-December accommodate exchange holiday dates.
    years = {}
    for day, parsed_day in zip(dates, parsed):
        years.setdefault(parsed_day.year, []).append(day)
    complete = {year for year, items in years.items()
                if len(items) >= 200 and items[0][5:] <= "01-10" and items[-1][5:] >= "12-20"}
    folds, used_test = [], set()
    for test_year in sorted(years):
        if not set(range(test_year - 4, test_year + 1)) <= complete:
            continue
        ranges = {"train": (f"{test_year-4}-01-01", f"{test_year-1}-01-01"),
                  "tune": (f"{test_year-1}-01-01", f"{test_year}-01-01"),
                  "test": (f"{test_year}-01-01", f"{test_year+1}-01-01")}
        fold = {"test_year": test_year, "ranges": ranges, "purged": {}, "kind": "retrospective_rolling",
                "calendar_validation": "requires_data_layer_evidence", "annual_minimum_date_guard": 200}
        for name, (start, boundary) in ranges.items():
            candidates = [day for day in dates if start <= day < boundary]
            fold[name] = [day for day in candidates if label_ends[day] is not None and label_ends[day] < boundary]
            fold["purged"][name] = [day for day in candidates if label_ends[day] is None or label_ends[day] >= boundary]
        if set(fold["test"]) & used_test:
            raise ResearchError("DUPLICATE_OUTER_TEST_DATE")
        used_test.update(fold["test"])
        folds.append(fold)
    return folds


def make_label_ends(dates: list[str], horizon: int) -> dict[str, str | None]:
    """T+1 open to T+horizon close; unavailable future sessions stay immature."""
    if type(horizon) is not int or horizon not in {1, 3, 5, 7, 10}:
        raise ResearchError("UNSUPPORTED_LABEL_HORIZON")
    if not isinstance(dates, list) or not dates or any(type(day) is not str for day in dates) or dates != sorted(set(dates)):
        raise ResearchError("INVALID_DATE_CALENDAR")
    for day in dates:
        _date(day)
    return {day: dates[index + horizon] if index + horizon < len(dates) else None
            for index, day in enumerate(dates)}


def _parse_returns(rows):
    if not isinstance(rows, list) or not rows:
        raise ResearchError("RETURN_SERIES_EMPTY")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ResearchError("RETURN_ROW_INVALID")
        day = row.get("date")
        _date(day)
        if day in result:
            raise ResearchError("DUPLICATE_RETURN_DATE")
        value = row.get("return")
        if value is None or isinstance(value, bool):
            raise ResearchError("RETURN_MISSING_OR_NONFINITE")
        try:
            value = float(value)
        except (ValueError, TypeError, OverflowError):
            raise ResearchError("RETURN_MISSING_OR_NONFINITE") from None
        if not math.isfinite(value) or value < -1:
            raise ResearchError("RETURN_MISSING_OR_NONFINITE")
        result[day] = value
    if list(result) != sorted(result):
        raise ResearchError("RETURN_DATES_UNSORTED")
    return result


BLOCK_MESSAGES = {
    "UNSUPPORTED_PROTOCOL_FIELD": "协议包含尚未实现的字段；训练、调参和滚动测试不能通过添加 JSON 字段自动生效。",
    "PROTOCOL_CONTRACT_MISMATCH": "协议改变了本版固定的检验目标或方法，当前不能执行该检验。",
    "BOOTSTRAP_BUDGET_CONFLICT": "两个重复抽样次数字段给出了不同值，请只保留一个明确预算。",
    "NUMERICAL_SCALE_UNSUPPORTED": "收益数值尺度导致统计计算溢出；已停止检验，未生成显著性结论。",
    "CANDIDATE_FAMILY_INCOMPLETE_OR_UNFROZEN": "候选集合与冻结的完整研究家族不一致；不得省略失败或缺失成员。",
    "COMMON_DATES_INCOMPLETE": "基线与全部候选缺少共同日期，不能静默删掉缺失样本。",
    "INSUFFICIENT_OBSERVATIONS": "有效日账户收益样本不足，暂不提供显著性结论。",
    "ACCOUNTING_NOT_VALIDATED": "账本尚未完成平衡核验，暂不提供显著性结论。",
    "TIME_SERIES_ASSUMPTIONS_NOT_CONFIRMED": "请先明确确认时间序列检验假设；确认本身不保证假设成立。",
    "DEGENERATE_DIFFERENCE": "候选相对基线的收益差没有足够变化，无法进行此抽样检验。",
    "RETURN_MISSING_OR_NONFINITE": "收益序列存在缺失、无穷值或不合法的数值。",
    "DUPLICATE_RETURN_DATE": "同一收益序列存在重复日期。",
    "RETURN_DATES_UNSORTED": "收益日期未按先后排列。",
    "BLOCK_LENGTH_CONTRACT_MISMATCH": "本版主检验块长固定为 20 日，同时报告 10 / 40 日敏感性。",
}


def _blocked(code, **details):
    return {"status": "blocked", "version": RESEARCH_VERSION, "reason": code,
            "significance_available": False, "message": BLOCK_MESSAGES.get(code, "研究输入未通过核验：" + code), **details}


def _protocol(protocol, candidate_names):
    if not isinstance(protocol, dict):
        raise ResearchError("PROTOCOL_REQUIRED")
    fixed = {"metric": "mean_net_daily_account_return_difference", "alternative": "greater_than_zero",
             "p_value": "(1 + count(centered_bootstrap_mean >= observed_mean)) / (samples + 1)",
             "joint_date_resampling": True, "multiple_testing": "holm", "version": RESEARCH_VERSION}
    supported = {"candidate_family", "bootstrap_samples", "resamples", "block_length", "sensitivity_blocks", "seed",
                 "min_observations", "alpha", "accounting_validated", "time_series_assumptions_confirmed", "evaluation_dates"}
    if set(protocol) - supported - fixed.keys():
        raise ResearchError("UNSUPPORTED_PROTOCOL_FIELD")
    if any(key in protocol and (type(protocol[key]) is not type(value) or protocol[key] != value) for key, value in fixed.items()):
        raise ResearchError("PROTOCOL_CONTRACT_MISMATCH")
    if "bootstrap_samples" in protocol and "resamples" in protocol and protocol["bootstrap_samples"] != protocol["resamples"]:
        raise ResearchError("BOOTSTRAP_BUDGET_CONFLICT")
    family = protocol.get("candidate_family")
    if not isinstance(family, list) or not family or any(type(name) is not str or not name for name in family) \
            or len(family) != len(set(family)) or set(family) != set(candidate_names):
        raise ResearchError("CANDIDATE_FAMILY_INCOMPLETE_OR_UNFROZEN")
    samples = protocol.get("bootstrap_samples", protocol.get("resamples", 9999))
    block = protocol.get("block_length", 20)
    sensitivity = protocol.get("sensitivity_blocks", [10, 40])
    seed = protocol.get("seed", 20261004)
    minimum = protocol.get("min_observations", 252)
    alpha = protocol.get("alpha", 0.05)
    if type(samples) is not int or not 99 <= samples <= 100000:
        raise ResearchError("INVALID_BOOTSTRAP_BUDGET")
    if type(block) is not int or block != 20 or sensitivity != [10, 40]:
        raise ResearchError("BLOCK_LENGTH_CONTRACT_MISMATCH")
    if type(seed) is not int or not 0 <= seed < 2**32:
        raise ResearchError("INVALID_RANDOM_SEED")
    if type(minimum) is not int or minimum < 252 or minimum > 100000:
        raise ResearchError("INVALID_MINIMUM_OBSERVATIONS")
    if not isinstance(alpha, (int, float)) or isinstance(alpha, bool) or not math.isfinite(alpha) or not 0 < alpha < 1:
        raise ResearchError("INVALID_ALPHA")
    return {"candidate_family": family, "bootstrap_samples": samples, "block_length": block,
            "sensitivity_blocks": sensitivity, "seed": seed, "min_observations": minimum, "alpha": float(alpha),
            **fixed,
            "accounting_validated": protocol.get("accounting_validated") is True,
            "time_series_assumptions_confirmed": protocol.get("time_series_assumptions_confirmed") is True}


def _joint_bootstrap(differences, *, block_length, samples, seed, alpha):
    import numpy as np
    from arch.bootstrap import StationaryBootstrap
    from statsmodels.stats.multitest import multipletests
    with np.errstate(over="ignore", invalid="ignore"):
        observed = differences.mean(axis=0)
        centered = differences - observed
    if not np.isfinite(observed).all() or not np.isfinite(centered).all():
        raise ResearchError("NUMERICAL_SCALE_UNSUPPORTED")
    counts = np.zeros(differences.shape[1], dtype=np.int64)
    bootstrap = StationaryBootstrap(block_length, centered, seed=seed)
    for sampled, _ in bootstrap.bootstrap(samples):
        # One matrix is resampled: columns can never get independent date draws.
        counts += sampled[0].mean(axis=0) >= observed
    raw = (counts + 1) / (samples + 1)
    reject, adjusted, _, _ = multipletests(raw, alpha=alpha, method="holm", is_sorted=False)
    return {"block_length": block_length, "observed_mean": observed.tolist(), "tail_counts": counts.tolist(),
            "raw_p": raw.tolist(), "holm_p": adjusted.tolist(), "reject": reject.tolist()}


def compare_returns(protocol: dict, baseline: list[dict], candidates: dict[str, list[dict]]) -> dict:
    try:
        if not isinstance(candidates, dict) or not candidates:
            raise ResearchError("CANDIDATES_REQUIRED")
        frozen = _protocol(protocol, candidates)
        baseline_map = _parse_returns(baseline)
        candidate_maps = {name: _parse_returns(candidates[name]) for name in frozen["candidate_family"]}
        declared_dates = protocol.get("evaluation_dates", list(baseline_map))
        if not isinstance(declared_dates, list) or not declared_dates or any(type(day) is not str for day in declared_dates) or declared_dates != sorted(set(declared_dates)):
            raise ResearchError("EVALUATION_DATES_INVALID")
        if any(list(series) != declared_dates for series in [baseline_map, *candidate_maps.values()]):
            raise ResearchError("COMMON_DATES_INCOMPLETE")
        if len(declared_dates) < frozen["min_observations"]:
            return _blocked("INSUFFICIENT_OBSERVATIONS", observations=len(declared_dates), required=frozen["min_observations"])
        if protocol.get("accounting_validated") is not True:
            return _blocked("ACCOUNTING_NOT_VALIDATED")
        if protocol.get("time_series_assumptions_confirmed") is not True:
            return _blocked("TIME_SERIES_ASSUMPTIONS_NOT_CONFIRMED")
    except ResearchError as exc:
        return _blocked(exc.args[0])
    import numpy as np
    array = np.array([[candidate_maps[name][day] - baseline_map[day]
                       for name in frozen["candidate_family"]] for day in declared_dates], dtype=np.float64)
    if not np.isfinite(array).all():
        return _blocked("NONFINITE_DIFFERENCE")
    with np.errstate(over="ignore", invalid="ignore"):
        means = np.mean(array, axis=0)
        centered = array - means
        spreads = np.ptp(array, axis=0)
        standard_deviations = np.std(array, axis=0)
    if not all(np.isfinite(value).all() for value in (means, centered, spreads, standard_deviations)):
        return _blocked("NUMERICAL_SCALE_UNSUPPORTED")
    for index, name in enumerate(frozen["candidate_family"]):
        values = array[:, index]
        # Centering removes a constant path; bootstrap then has no empirical noise.
        if spreads[index] <= 1e-14 or standard_deviations[index] <= 1e-14:
            return _blocked("DEGENERATE_DIFFERENCE", candidate=name)
    outputs = {block: _joint_bootstrap(array, block_length=block, samples=frozen["bootstrap_samples"],
                                      seed=frozen["seed"], alpha=frozen["alpha"])
               for block in [frozen["block_length"], *frozen["sensitivity_blocks"]]}
    rows = []
    for index, name in enumerate(frozen["candidate_family"]):
        primary = outputs[frozen["block_length"]]
        rows.append({"candidate": name, "mean_increment": primary["observed_mean"][index],
                     "raw_p": primary["raw_p"][index], "holm_p": primary["holm_p"][index],
                     "reject_null": primary["reject"][index], "tail_count": primary["tail_counts"][index],
                     "sensitivity": [{"block_length": block, "raw_p": outputs[block]["raw_p"][index],
                                      "holm_p": outputs[block]["holm_p"][index], "reject_null": outputs[block]["reject"][index]}
                                     for block in frozen["sensitivity_blocks"]]})
    return {"status": "completed", "version": RESEARCH_VERSION, "significance_available": True,
            "protocol": frozen, "protocol_sha256": _digest(frozen),
            "input_sha256": _digest({"baseline": baseline, "candidates": candidates, "dates": declared_dates}),
            "observations": len(declared_dates), "start_date": declared_dates[0], "end_date": declared_dates[-1],
            "candidates": rows, "family_size": len(rows),
            "libraries": {name: importlib.metadata.version(name) for name in ("numpy", "arch", "statsmodels")},
            "warnings": ["此检验只针对税费后日账户收益均值差，不证明胜率、夏普或回撤显著改善。",
                         "时间序列假设由研究者确认；不能把重复查看同一历史数据当成新的确认实验。",
                         "10 / 40 日块长仅为预登记敏感性，不允许根据结果替换 20 日主检验。"]}
