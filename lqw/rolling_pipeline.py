"""Finite, preregistered 3/1/1 rolling evaluation with isolated factor fitting."""
from __future__ import annotations

import bisect
from copy import deepcopy
from decimal import Decimal, localcontext
import hashlib
from itertools import combinations, product
import json
import math
import re

from .contracts import ResearchBlocked, TargetPortfolio, decimal, decision_clock
from .corporate_actions import corporate_policy
from .engine import make_view, iter_history_contexts, iter_market_contexts, run_backtest
from .factors import FactorPipeline, fit_factor_rules, needs_fit, normalize_factor, normalize_factor_strategy
from .labels import LabelError, build_label_report
from .research import ResearchError, _protocol, compare_returns, make_label_ends, rolling_splits
from .research_policy import (assess_adoption, normalize_adoption_criteria, normalize_risk_constraints,
                              normalize_selection, selection_evaluation)
from .strategies import history_requirement, load_strategy, normalize_python_strategy, strategy_universe

VERSION = "train-isolated-rolling-3-1-1-v4"
HORIZONS = [1, 3, 5, 7, 10]
EXECUTION_FIELDS = {"initial_cash", "commission_rate", "minimum_commission", "slippage_bps", "max_participation"}
STAT_FIELDS = {"bootstrap_samples", "resamples", "block_length", "sensitivity_blocks", "seed",
               "min_observations", "alpha", "time_series_assumptions_confirmed"}
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class _RollingBlocked(ResearchBlocked):
    """Only fixed, local validation messages; never arbitrary strategy text."""


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise ResearchBlocked("rolling_json", "研究协议必须是有限且可序列化的 JSON。") from None


def _digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _fail(code, message):
    raise _RollingBlocked(code, message)


def _identifier(value):
    if type(value) is not str or not ID.fullmatch(value):
        _fail("rolling_identifier", "研究、基线与候选名称须为 1 至 64 位英文、数字、点、短横线或下划线。")
    return value


def _lookback(value):
    if type(value) is not int or not 2 <= value <= 252:
        _fail("rolling_lookback", "固定均线窗口必须是 2 至 252 个交易日的整数。")
    return value


def _strategy(config):
    if not isinstance(config, dict):
        _fail("rolling_strategy", "策略必须是明确的对象。")
    kind = config.get("kind")
    if kind == "factor_rules":
        if "fitted_state" in config:
            _fail("rolling_external_fit", "滚动研究不接受外带拟合结果，所有参数必须在本折训练期重新生成并留证。")
        return normalize_factor_strategy(config, allow_unfitted=True)
    if kind == "python":
        return normalize_python_strategy(config, require_window=True)
    common = {"kind", "weights", "priority", "price_basis"}
    allowed = {"buy_hold": common, "constant_weight": common, "moving_average": common | {"lookback"},
               "moving_average_all": common | {"lookbacks"}}
    if type(kind) is not str or kind not in allowed:
        _fail("rolling_strategy_unsupported", "滚动管线支持已登记固定规则、factor_rules和无拟合的可信Python账户策略；未实现其他训练生命周期。")
    if set(config) - allowed[kind] or config.get("price_basis", "raw") != "raw":
        _fail("rolling_strategy_parameter", "策略包含未知参数或未实现的复权口径。")
    if not isinstance(config.get("weights"), dict) or not config["weights"] or any(type(k) is not str or not k for k in config["weights"]):
        _fail("rolling_weights", "策略必须明确稳定证券身份与权重。")
    target = TargetPortfolio(config["weights"], config.get("priority", []))
    normalized = {"kind": kind, "weights": {key: str(value) for key, value in target.weights.items()},
                  "priority": list(target.priority), "price_basis": "raw"}
    if kind == "moving_average":
        normalized["lookback"] = _lookback(config.get("lookback", 20))
    if kind == "moving_average_all":
        values = config.get("lookbacks")
        if not isinstance(values, list) or not 2 <= len(values) <= 4:
            _fail("rolling_combination", "均线组合需要 2 至 4 个明确且不重复的窗口。")
        values = [_lookback(value) for value in values]
        if len(set(values)) != len(values):
            _fail("rolling_combination", "组合不能重复同一个均线因子。")
        normalized["lookbacks"] = sorted(values)
    elif kind != "constant_weight":
        load_strategy(normalized)
    return normalized


def _apply_grid(config, parameters):
    changed = deepcopy(config)
    for key, value in parameters.items():
        if key.startswith("parameters/"):
            parts = key.split("/")
            if changed.get("kind") != "python" or len(parts) != 2 or not parts[1]:
                _fail("rolling_parameter_grid", "固定Python网格路径须为parameters/参数名，不能变更源码、股票池或生命周期。")
            changed["parameters"][parts[1]] = value
        elif key in {"condition", "preprocessing"}:
            changed[key] = value
        elif key.startswith("factor/"):
            parts = key.split("/")
            if len(parts) not in (3, 4):
                _fail("rolling_parameter_grid", "因子网格路径须为 factor/名称/lookback 或 factor/名称/parameters/参数名。")
            factor = next((factor for factor in changed.get("factors", []) if factor["id"] == parts[1]), None)
            if factor is None:
                _fail("rolling_parameter_grid", "因子网格引用了未登记的因子。")
            if len(parts) == 3 and parts[2] == "lookback" and "lookback" in factor:
                previous = factor["lookback"] if factor["kind"] == "moving_average_gap" else factor["lookback"] + 1
                if factor.get("warmup") == previous:
                    factor.pop("warmup", None)
                factor["lookback"] = value
            elif len(parts) == 4 and parts[2] == "parameters" and factor["kind"] == "python" and parts[3]:
                factor.setdefault("parameters", {})[parts[3]] = value
            else:
                _fail("rolling_parameter_grid", "网格只可改变已支持的因子窗口或受信任 Python 参数。")
        else:
            changed[key] = value
    return _strategy(changed)


def _ablation_components(config):
    """Comparable gates; a removal must leave every surviving gate identical."""
    kind = config["kind"]
    if kind == "constant_weight":
        return {}
    if kind in {"moving_average", "moving_average_all"}:
        windows = config.get("lookbacks", [config["lookback"]] if "lookback" in config else [])
        return {str(window): _digest({"kind": "moving_average_gap", "lookback": window, "op": ">", "threshold": "0"}) for window in windows}
    if kind != "factor_rules":
        return None
    condition = config["condition"]
    leaves = condition.get("all", [condition])
    if any(not isinstance(leaf, dict) or set(leaf) != {"factor", "op", "threshold"} for leaf in leaves):
        return None
    by_name = {leaf["factor"]: leaf for leaf in leaves}
    if len(by_name) != len(leaves) or set(by_name) != {factor["id"] for factor in config["factors"]}:
        return None
    return {factor["id"]: _digest({"factor": factor, "condition": by_name[factor["id"]],
             "preprocessing": config["preprocessing"][factor["id"]], "invalid_policy": config["invalid_policy"]}) for factor in config["factors"]}


def _freeze(protocol):
    if not isinstance(protocol, dict):
        _fail("rolling_protocol", "滚动研究必须提供完整协议。")
    expected = {"family_id", "baseline", "candidates", "execution", "training_mode", "selection",
                "label_horizons", "budget", "statistics"}
    if set(protocol) - {"ablation_edges", "risk_constraints", "adoption_criteria"} != expected:
        _fail("rolling_protocol_fields", "滚动协议字段缺失或包含未实现字段，不能按默认值猜测研究。")
    frozen = json.loads(_canonical(protocol))
    _identifier(frozen["family_id"])
    if frozen["training_mode"] not in {"fixed_no_fit", "train_only"}:
        _fail("rolling_training_mode", "训练模式须明确为 fixed_no_fit 或 train_only，不能在调参或测试期拟合。")
    frozen["selection"] = normalize_selection(frozen["selection"])
    frozen["risk_constraints"] = normalize_risk_constraints(frozen.get("risk_constraints", {}))
    frozen["adoption_criteria"] = normalize_adoption_criteria(frozen.get("adoption_criteria", {}))
    if frozen["label_horizons"] != HORIZONS or any(type(h) is not int for h in frozen["label_horizons"]):
        _fail("rolling_horizons", "须明确登记 1/3/5/7/10 个交易日标签，顺序固定。")
    execution = frozen["execution"]
    if not isinstance(execution, dict) or set(execution) - {"decision_time", "corporate_action_policy"} != EXECUTION_FIELDS:
        _fail("rolling_execution", "请完整登记统一资金、佣金、最低佣金、滑点及参与率；日期由滚动区间决定。")
    decision_clock(execution.get("decision_time", "21:30"))
    values = {key: decimal(execution[key], key) for key in EXECUTION_FIELDS}
    if values["initial_cash"] <= 0 or not 0 <= values["commission_rate"] <= 1 or values["minimum_commission"] < 0 \
            or not 0 <= values["slippage_bps"] < 5000 or not 0 < values["max_participation"] <= 1:
        _fail("rolling_execution", "执行参数不合法或加倍滑点无法核验。")
    frozen["execution"] = {key: str(value) for key, value in values.items()}
    frozen["execution"]["decision_time"] = execution.get("decision_time", "21:30")
    if "corporate_action_policy" in execution:
        frozen["execution"]["corporate_action_policy"] = corporate_policy(execution["corporate_action_policy"])
    budget = frozen["budget"]
    limits = {"max_candidates": 30, "max_parameter_variants": 100, "max_account_runs": 1000}
    if not isinstance(budget, dict) or set(budget) != set(limits) or any(type(budget[key]) is not int or not 1 <= budget[key] <= maximum for key, maximum in limits.items()):
        _fail("rolling_budget", "预算须登记候选数、全部参数变体数及账户运行次数，且不超过本版硬上限。")
    baseline = frozen["baseline"]
    if not isinstance(baseline, dict) or set(baseline) != {"id", "strategy"}:
        _fail("rolling_baseline", "基线只接受明确名称和固定策略，不能参与调参。")
    _identifier(baseline["id"])
    baseline["strategy"] = _strategy(baseline["strategy"])
    candidates = frozen["candidates"]
    if not isinstance(candidates, list) or not candidates:
        _fail("rolling_candidates", "完整候选家族不能为空。")
    if len(candidates) > budget["max_candidates"]:
        _fail("rolling_budget_exceeded", "登记候选数超过预算，已停止，未截断家族。")
    names, variants = {baseline["id"]}, []
    for candidate in candidates:
        if not isinstance(candidate, dict) or set(candidate) != {"id", "strategy", "parameter_grid"}:
            _fail("rolling_candidate", "每个候选须完整登记名称、策略及参数网格。")
        name = _identifier(candidate["id"])
        if name in names:
            _fail("rolling_duplicate_candidate", "基线和各候选名称不能重复。")
        names.add(name)
        candidate["strategy"] = _strategy(candidate["strategy"])
        grid = candidate["parameter_grid"]
        kind = candidate["strategy"]["kind"]
        allowed_grid = {"buy_hold": set(), "constant_weight": set(), "moving_average": {"lookback"}, "moving_average_all": {"lookbacks"}, "factor_rules": {"condition", "preprocessing"}, "python": set()}[kind]
        if not isinstance(grid, dict) or any(type(key) is not str or (key not in allowed_grid
                and not (kind == "factor_rules" and key.startswith("factor/"))
                and not (kind == "python" and key.startswith("parameters/"))) for key in grid):
            _fail("rolling_parameter_grid", "网格只能改变已支持的窗口、条件、预处理、因子参数或固定Python的parameters/参数名。")
        if any(not isinstance(items, list) or not items or len(items) > 100 for items in grid.values()):
            _fail("rolling_parameter_grid", "网格每项须为非空有限列表；不得动态生成或静默截断。")
        keys = sorted(grid)
        count = math.prod(len(grid[key]) for key in keys)
        if len(variants) + count > budget["max_parameter_variants"]:
            _fail("rolling_budget_exceeded", "全部参数组合超过预算，已停止，未减少候选或组合。")
        seen = set()
        for index, combination in enumerate(product(*(grid[key] for key in keys))):
            parameters = dict(zip(keys, combination))
            config = _apply_grid(candidate["strategy"], parameters)
            config_hash = _digest(config)
            if config_hash in seen:
                _fail("rolling_duplicate_variant", "同一候选网格出现重复策略；请先明确完整且不重复的研究家族。")
            seen.add(config_hash)
            variants.append({"candidate_id": name, "variant_id": f"{name}/v{index + 1:03d}",
                             "grid_index": index, "parameters": parameters, "strategy": config, "strategy_sha256": config_hash})
    fitting = any(config.get("kind") == "factor_rules" and needs_fit(config) for config in [baseline["strategy"], *(variant["strategy"] for variant in variants)])
    if fitting and frozen["training_mode"] != "train_only":
        _fail("rolling_fit_mode_required", "家族包含训练预处理或阈值，须登记 train_only，不能冒称固定不拟合。")
    if frozen["training_mode"] == "train_only" and not fitting:
        _fail("rolling_no_fit_registered", "train_only 必须至少登记一个实际拟合的处理；固定规则应使用 fixed_no_fit。")
    stats = frozen["statistics"]
    if not isinstance(stats, dict) or set(stats) - STAT_FIELDS:
        _fail("rolling_statistics", "统计参数不能覆盖账户核验、候选家族或测试日期；这些必须由实际运行产生。")
    if "time_series_assumptions_confirmed" not in stats or type(stats["time_series_assumptions_confirmed"]) is not bool:
        _fail("rolling_statistics", "须明确时间序列假设确认状态。")
    # Validate before spending the account budget, including unknown/mistyped values.
    _protocol({**stats, "candidate_family": [c["id"] for c in candidates]}, [c["id"] for c in candidates])
    edges = frozen.get("ablation_edges", [])
    if not isinstance(edges, list) or len(edges) > 100:
        _fail("rolling_ablation_edges", "消融关系须为不超过 100 项的明确列表。")
    seen_edges = set()
    members = {baseline["id"]: {**baseline, "parameter_grid": {}}, **{candidate["id"]: candidate for candidate in candidates}}
    for edge in edges:
        if not isinstance(edge, dict) or set(edge) != {"from_candidate", "to_candidate", "added_factor", "comparison"}:
            _fail("rolling_ablation_edges", "消融关系须明确起点、终点、增加的因子与比较口径。")
        if any(type(edge[key]) is not str or edge[key] not in names for key in ("from_candidate", "to_candidate")) \
                or edge["from_candidate"] == edge["to_candidate"] or edge["comparison"] != "addition_or_removal_ablation":
            _fail("rolling_ablation_edges", "消融关系必须引用本次完整家族里不同的两个版本。")
        _identifier(edge["added_factor"])
        before, after = (members[edge[key]] for key in ("from_candidate", "to_candidate"))
        left, right = _ablation_components(before["strategy"]), _ablation_components(after["strategy"])
        if before["parameter_grid"] or after["parameter_grid"] or left is None or right is None or "buy_hold" in (before["strategy"]["kind"], after["strategy"]["kind"]) \
                or any(before["strategy"][key] != after["strategy"][key] for key in ("weights", "priority", "price_basis")) \
                or not set(left) < set(right) or len(set(right) - set(left)) != 1 \
                or any(left[key] != right[key] for key in left):
            _fail("rolling_ablation_contract", "消融边须保留相同权重和每日再平衡规则，终点恰好增加一个同时满足的因子；调参、改动其他条件或买入持有都不能冒称单因子消融。")
        if after["strategy"]["kind"] == "factor_rules" and edge["added_factor"] not in set(right) - set(left):
            _fail("rolling_ablation_contract", "消融标签须准确指向实际增加的因子。")
        identity = (edge["from_candidate"], edge["to_candidate"], edge["added_factor"])
        if identity in seen_edges:
            _fail("rolling_ablation_edges", "消融关系不能重复。")
        seen_edges.add(identity)
    frozen["ablation_edges"] = edges
    return frozen, variants


def _compile_strategy(config, view, days):
    # Strategies consume the same bounded, past-only context in the account.
    # A precomputed date × security target table is both unnecessary memory and
    # a second execution path whose publication semantics can drift.
    return deepcopy(config)


def _returns(result):
    previous = decimal(result["assumptions"]["initial_cash"])
    rows = []
    with localcontext() as context:
        context.prec = 40
        for row in result["equity_curve"]:
            equity = decimal(row["equity"])
            rows.append({"date": row["date"], "return": float(equity / previous - 1)})
            previous = equity
    return rows


def _factor_correlations(frozen, folds, view, check_cancel):
    """Streaming Pearson on jointly valid same-date, same-security values."""
    import numpy as np
    by_fold, names = [], set()
    for fold in folds:
        configs = {frozen["baseline"]["id"]: fold["baseline_strategy"],
                   **{name: selected["strategy"] for name, selected in fold["selection"].items()}}
        configs = {name: config for name, config in configs.items() if config["kind"] == "factor_rules"}
        by_fold.append(configs)
        names.update(name + "/" + factor["id"] for name, config in configs.items() for factor in config["factors"])
    columns = sorted(names)
    moments = {(left, right): {"n": 0, "excluded": 0, "mx": 0., "my": 0., "xx": 0., "yy": 0., "xy": 0., "finite": True}
               for left, right in combinations(columns, 2)}
    definitions = []
    for fold, configs in zip(folds, by_fold):
        if not configs:
            continue
        pipelines = {name: FactorPipeline(config) for name, config in configs.items()}
        universe = set().union(*(set(config["weights"]) for config in configs.values()))
        window = max(history_requirement(config) for config in configs.values())
        definitions.append({"test_year": fold["test_year"], "strategies": {name: {"strategy_sha256": _digest(config),
                            "factors": config["factors"], "fitted_model_sha256": config.get("fitted_state", {}).get("model_sha256")} for name, config in configs.items()}})
        contexts = iter_history_contexts(view, fold["account_dates"]["test"], universe, window, decision_time=frozen["execution"]["decision_time"])
        for context in contexts:
            check_cancel()
            values, raw_cache = {}, {}
            for name, pipeline in pipelines.items():
                selected = tuple(sid for sid in context.securities if sid in configs[name]["weights"])
                values.update({name + "/" + factor: items for factor, items in pipeline.values(context, selected, raw_cache=raw_cache).items()})
            # One day's securities are the bounded batch. Pairwise missingness
            # is preserved; Chan merging avoids a Python row × pair loop and
            # never materializes all date-security observations.
            arrays, valid = {}, {}
            for column in columns:
                items = [values.get(column, {}).get(sid) for sid in context.securities]
                valid[column] = np.array([item is not None and item.valid for item in items], dtype=bool)
                arrays[column] = np.array([float(item.value) if item is not None and item.valid else 0. for item in items], dtype=float)
            with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
                for (left, right), state in moments.items():
                    eligible = valid[left] & valid[right]
                    finite = np.isfinite(arrays[left]) & np.isfinite(arrays[right])
                    if np.any(eligible & ~finite):
                        state["finite"] = False
                    selected = eligible & finite
                    count = int(np.count_nonzero(selected))
                    state["excluded"] += len(context.securities) - count
                    if not count:
                        continue
                    x, y = arrays[left][selected], arrays[right][selected]
                    mx, my = float(np.mean(x)), float(np.mean(y))
                    centered_x, centered_y = x - mx, y - my
                    xx, yy, xy = float(np.dot(centered_x, centered_x)), float(np.dot(centered_y, centered_y)), float(np.dot(centered_x, centered_y))
                    before, total = state["n"], state["n"] + count
                    dx, dy = mx - state["mx"], my - state["my"]
                    weight = before * count / total
                    state["xx"] += xx + dx * dx * weight
                    state["yy"] += yy + dy * dy * weight
                    state["xy"] += xy + dx * dy * weight
                    state["mx"] += dx * count / total
                    state["my"] += dy * count / total
                    state["n"] = total
    output = []
    for (left, right), state in moments.items():
        reason, value = None, None
        if not state["finite"] or not all(math.isfinite(state[key]) for key in ("xx", "yy", "xy")):
            reason = "数值超出有限相关性范围"
        elif state["n"] < 2:
            reason = "共同有效观察值不足两个"
        elif state["xx"] <= 0 or state["yy"] <= 0:
            reason = "至少一列在共同样本中为常数"
        else:
            value = max(-1., min(1., state["xy"] / math.sqrt(state["xx"]) / math.sqrt(state["yy"])))
        output.append({"left": left, "right": right, "pearson": value, "observations": state["n"], "excluded_not_jointly_valid": state["excluded"], "unavailable_reason": reason})
    return {"columns": columns, "pairs": output, "definitions_by_fold": definitions,
            "definition": "在相同测试日、相同证券的共同有效因子值上计算 Pearson；应用该折冻结预处理，按证券日等权汇总；只作描述，不提供显著性。"}


def _account_cost(days):
    # run_backtest computes its main account, each built-in independent period,
    # plus zero/double slippage. Budget every actual _core execution.
    periods = [("2012-01-01", "2014-12-31"), ("2015-01-01", "2017-12-31"),
               ("2018-01-01", "2021-12-31"), ("2022-01-01", "9999-12-31")]
    return 3 + sum(any(start <= day <= end for day in days) for start, end in periods)


def _correlation(left, right):
    """Scale first so large finite returns cannot overflow a covariance sum."""
    if len(left) < 2:
        return None, "fewer_than_two_observations"
    if any(not math.isfinite(value) for value in [*left, *right]):
        return None, "nonfinite_account_return"
    scales = [max(abs(value) for value in values) for values in (left, right)]
    if not all(scales):
        return None, "zero_return_variance"
    centered = []
    for values, scale in zip((left, right), scales):
        scaled = [value / scale for value in values]
        average = math.fsum(scaled) / len(scaled)
        centered.append([value - average for value in scaled])
    variances = [math.fsum(value * value for value in values) for values in centered]
    if not all(variances):
        return None, "zero_return_variance"
    coefficient = math.fsum(a * b for a, b in zip(*centered)) / math.sqrt(variances[0] * variances[1])
    return min(1.0, max(-1.0, coefficient)), None


def _descriptive(frozen, folds, attempts, baseline_returns, candidate_returns, detail_sinks=None):
    """Complete-date return descriptions; no p-value is assigned to an edge."""
    names = [frozen["baseline"]["id"], *(candidate["id"] for candidate in frozen["candidates"])]
    returns = {names[0]: baseline_returns, **candidate_returns}
    dates = [row["date"] for row in baseline_returns]
    if any([row["date"] for row in returns[name]] != dates for name in names):
        _fail("rolling_descriptive_dates", "描述性比较必须使用完整相同测试日期，不允许按交集删日。")
    pairs = list(combinations(names, 2))
    target_counts = {name: 0 for name in names}
    intersections = {pair: 0 for pair in pairs}
    summaries, metrics = [], {}
    for name in names:
        nav, peak, drawdown, cost = Decimal(1), Decimal(1), Decimal(0), Decimal(0)
        with localcontext() as context:
            context.prec = 40
            for fold in folds:
                account = attempts[fold["test_runs"][name]]["result"]
                initial = decimal(account["assumptions"]["initial_cash"])
                prior_year_nav = nav
                for row in account["equity_curve"]:
                    nav = prior_year_nav * decimal(row["equity"]) / initial
                    peak = max(peak, nav)
                    drawdown = max(drawdown, 1 - nav / peak)
                cost += decimal(account["metrics"]["total_cost"])
            gain = nav - 1
        metrics[name] = {"return": gain, "drawdown": drawdown, "cost": cost}
        number = float(gain)
        summaries.append({"id": name, "observations": len(dates), "annual_accounts": len(folds),
                          "total_return": number if math.isfinite(number) else None,
                          "max_drawdown": float(drawdown), "total_cost": str(cost),
                          "return_unavailable_reason": None if math.isfinite(number) else "compound_return_overflow"})
    # Hold only the current target sets, not a market-wide (date, security) set.
    # The count is mathematically the same Jaccard over these date-security pairs.
    for fold in folds:
        current = {name: set() for name in names}  # every account resets in cash
        signals = {}
        for name in names:
            trial = fold["test_runs"][name]
            source = detail_sinks[trial].iter_rows("signals") if detail_sinks and trial in detail_sinks else attempts[trial]["result"].get("signals", [])
            signals[name] = iter(source)
        for day in fold["account_dates"]["test"]:
            for name in names:
                signal = next(signals[name], None)
                if signal is None or signal["date"] != day:
                    _fail("rolling_descriptive_signals", "目标意向比较缺少完整测试日信号，不能以缺失当空仓。")
                if signal["rebalance"]:
                    current[name] = {sid for sid, weight in signal["weights"].items() if decimal(weight) > 0}
                target_counts[name] += len(current[name])
            for pair in pairs:
                intersections[pair] += len(current[pair[0]] & current[pair[1]])
        if any(next(iterator, None) is not None for iterator in signals.values()):
            _fail("rolling_descriptive_signals", "目标意向比较存在额外测试日信号。")
    comparisons = []
    for left, right in pairs:
        correlation, reason = _correlation([row["return"] for row in returns[left]], [row["return"] for row in returns[right]])
        common = intersections[left, right]
        union = target_counts[left] + target_counts[right] - common
        comparisons.append({"left": left, "right": right, "observations": len(dates),
                            "return_pearson_correlation": correlation, "correlation_unavailable_reason": reason,
                            "signal_overlap": {"left_count": target_counts[left], "right_count": target_counts[right],
                                               "intersection_count": common, "union_count": union,
                                               "jaccard": common / union if union else None,
                                               "unavailable_reason": None if union else "no_positive_target_intentions"}})
    ablations = []
    for edge in frozen.get("ablation_edges", []):
        before, after = metrics[edge["from_candidate"]], metrics[edge["to_candidate"]]
        difference = float(after["return"] - before["return"])
        ablations.append({**edge, "observations": len(dates), "total_return_difference": difference if math.isfinite(difference) else None,
                          "max_drawdown_difference": float(after["drawdown"] - before["drawdown"]),
                          "total_cost_difference": str(after["cost"] - before["cost"]), "p_value_available": False,
                          "return_unavailable_reason": None if math.isfinite(difference) else "compound_return_overflow"})
    return {"observations": len(dates), "series_summary": summaries, "pairwise_comparisons": comparisons,
            "ablation_comparisons": ablations,
            "return_basis": "descriptive_compounding_of_independent_annual_account_returns",
            "cost_basis": "sum_of_independent_annual_account_fees_and_slippage_CNY",
            "signal_basis": "positive_last_explicit_target_carried_forward_by_date_security_reset_each_year",
            "warnings": ["相关性为完整共同日期的账户收益相关性，不是因子原值相关性，不能代替增量证据。",
                         "目标重合延续上一明确目标，rebalance=false 时不更新；每年重新清空。它描述持有意向，不等于实际持仓或成交重合。",
                         "普通买入持有与每日权重策略还存在再平衡差异；两者的收益差不能单独归因于新增因子。",
                         "消融差按终点减起点计算；收益、回撤为独立年度收益的描述性复利指数，成本为年度独立账户人民币成本之和。",
                         "消融差不附 p 值；正式检验仍只对完整候选家族相对共同基线的日收益均值差进行。"]}


def run_rolling_research(protocol, snapshot, *, cancelled=None, on_attempt=None, detail_sink_factory=None):
    """Return completed OOS evidence or blocked evidence retaining every attempt."""
    attempts, outputs, detail_sinks = [], [], {}
    result = {"status": "blocked", "version": VERSION, "significance_available": False,
              "attempts": attempts, "folds": outputs}
    try:
        if on_attempt is not None and not callable(on_attempt):
            _fail("rolling_attempt_callback", "试验记录回调必须是明确的本地保存函数。")
        if detail_sink_factory is not None and not callable(detail_sink_factory):
            _fail("rolling_detail_sink", "明细输出必须提供明确的本地分片工厂。")
        frozen, variants = _freeze(protocol)
        result.update(protocol=frozen, protocol_sha256=_digest(frozen), registered_variants=variants,
                      candidate_family=[c["id"] for c in frozen["candidates"]], family_id=frozen["family_id"])
        view = make_view(snapshot)
        account_source = snapshot if isinstance(snapshot, dict) else view
        result.update(snapshot_id=view.identity, snapshot_sha256=view.input_hash, evidence=view.evidence)
        configs = [frozen["baseline"]["strategy"], *(v["strategy"] for v in variants)]
        universe = set().union(*(strategy_universe(config) for config in configs))
        if any(config["kind"] == "python" for config in configs):
            result["python_lifecycle"] = {"fit_interface": False, "training_code_executed": False,
                "independent_accounts": "fresh_instance_per_account_including_tune_test_period_and_slippage",
                "continuous_account": "same_definition_carries_state_changed_definition_starts_new_instance_account_continues",
                "history": "each_model_own_finite_window_and_warmup", "parameters": "preregistered_finite_grid_only"}
        if universe - view.securities.keys():
            _fail("rolling_unknown_security", "预登记家族引用了快照中不存在的证券身份。")
        splits = {h: rolling_splits(view.calendar, make_label_ends(view.calendar, h)) for h in HORIZONS}
        folds = splits[1]
        if not folds:
            _fail("rolling_insufficient_years", "没有完整连续五年的日历与行情，不能生成三年训练、一年调参、一年测试。")
        planned_primary, planned_accounts, planned_fits = 0, 0, 0
        for fold in folds:
            phase_days = {phase: [day for day in view.calendar if start <= day < end]
                          for phase, (start, end) in fold["ranges"].items()}
            fold["account_dates"] = phase_days
            planned_primary += len(variants) + len(frozen["candidates"]) + 1
            planned_accounts += len(variants) * _account_cost(phase_days["tune"]) + (len(frozen["candidates"]) + 1) * _account_cost(phase_days["test"])
            planned_fits += sum(config.get("kind") == "factor_rules" and needs_fit(config) for config in configs)
        continuous_days = [day for fold in folds for day in fold["account_dates"]["test"]]
        planned_continuous = len(frozen["candidates"]) + 1
        planned_primary += planned_continuous
        planned_accounts += planned_continuous * _account_cost(continuous_days)
        result["budget"] = {**frozen["budget"], "registered_candidates": len(frozen["candidates"]),
                            "registered_parameter_variants": len(variants), "planned_primary_runs": planned_primary,
                            "planned_account_runs": planned_accounts, "attempted_primary_runs": 0,
                            "completed_primary_runs": 0, "completed_account_runs": 0,
                            "planned_fit_runs": planned_fits, "attempted_fit_runs": 0, "completed_fit_runs": 0,
                            "planned_continuous_primary_runs": planned_continuous, "completed_continuous_primary_runs": 0,
                            "account_run_definition": "main + independent-period + zero/double-slippage accounts"}
        if planned_accounts > frozen["budget"]["max_account_runs"]:
            _fail("rolling_budget_exceeded", "完整滚动家族连同期间和滑点复跑超过账户预算，已停止，未少跑年份或候选。")
        baseline_returns, candidate_returns, used_test = [], {c["id"]: [] for c in frozen["candidates"]}, set()

        def check_cancel():
            if cancelled and cancelled():
                _fail("rolling_cancelled", "滚动研究已取消；已尝试记录保留，不生成完整家族结论。")

        def record_attempt(attempt):
            if on_attempt is not None:
                try:
                    on_attempt(deepcopy(attempt))
                except Exception:
                    _fail("rolling_attempt_persistence", "试验事件未能保存，整项研究已停止；不会忽略存储失败后继续试验。")

        def account(fold, phase, name, variant, config):
            check_cancel()
            days = fold["account_dates"][phase]
            attempt = {"attempt_index": len(attempts), "test_year": fold["test_year"], "phase": phase,
                       "candidate_id": name, "variant_id": variant, "strategy": config,
                       "protocol_sha256": result["protocol_sha256"], "snapshot_sha256": view.input_hash,
                       "strategy_sha256": _digest(config), "start_date": days[0], "end_date": days[-1], "status": "running"}
            if phase == "continuous_test":
                attempt["attempt_kind"] = "continuous_account"
            attempts.append(attempt)
            result["budget"]["attempted_primary_runs"] += 1
            # The durable running event precedes any account work. A hard kill
            # then leaves an explicit started-but-unfinished trial, never a
            # silently missing attempt. Callback failures are outside the run
            # exception handler so they cannot trigger a second write attempt.
            record_attempt(attempt)
            try:
                spec = {**frozen["execution"], "strategy": _compile_strategy(config, view, days),
                        "start_date": days[0], "end_date": days[-1]}
                if detail_sink_factory is None:
                    value = run_backtest(spec, account_source)
                else:
                    sink = detail_sink_factory(deepcopy(attempt))
                    value = run_backtest(spec, account_source, detail_sink=sink)
                    detail_sinks[attempt["attempt_index"]] = sink
                if value.get("accounting_validated") is not True or value.get("status") != "completed":
                    _fail("rolling_account_invalid", "账户未完成或账本尚未核验。")
                if [row["date"] for row in value["equity_curve"]] != days:
                    _fail("rolling_account_dates", "账户收益缺少已冻结的日期，不能静默取交集。")
                value_hash = _digest(value)
            except ResearchBlocked as error:
                attempt.update(status="blocked", reason=error.code)
                record_attempt(attempt)
                raise
            except Exception:
                attempt.update(status="failed", reason="rolling_account_failed")
                record_attempt(attempt)
                _fail("rolling_account_failed", "账户执行失败，完整家族研究已停止；已保存尝试事件，不保留未经审核的异常原文。")
            attempt.update(status="completed", result=value, result_sha256=value_hash)
            result["budget"]["completed_primary_runs"] += 1
            result["budget"]["completed_account_runs"] += _account_cost(days)
            if phase == "continuous_test":
                result["budget"]["completed_continuous_primary_runs"] += 1
            record_attempt(attempt)
            check_cancel()
            return value

        def train(fold, output, name, variant, config, retained):
            if config.get("kind") != "factor_rules" or not needs_fit(config):
                return config
            check_cancel()
            dates = fold["account_dates"]["train"]
            attempt = {"attempt_index": len(attempts), "attempt_kind": "factor_fit", "test_year": fold["test_year"], "phase": "train",
                       "candidate_id": name, "variant_id": variant, "strategy": config,
                       "protocol_sha256": result["protocol_sha256"], "snapshot_sha256": view.input_hash,
                       "strategy_sha256": _digest(config), "start_date": dates[0], "end_date": dates[-1], "status": "running"}
            attempts.append(attempt)
            result["budget"]["attempted_fit_runs"] += 1
            record_attempt(attempt)
            try:
                contexts = iter_market_contexts(view, retained, config, decision_time=frozen["execution"]["decision_time"])
                fitted = fit_factor_rules(config, contexts, training={"start_date": dates[0], "end_date": dates[-1],
                    "snapshot_sha256": view.input_hash, "decision_time": frozen["execution"]["decision_time"],
                    "label_horizons": HORIZONS, "purged_dates": sorted(set(dates) - set(retained)),
                    "purge_boundary": fold["ranges"]["tune"][0], "purge_contract": "all_registered_label_ends_before_tune"})
                value = {"kind": "factor_fit", "fitted_strategy": fitted, "model_sha256": fitted["fitted_state"]["model_sha256"],
                         "training_input_sha256": fitted["fitted_state"]["training"]["input_sha256"]}
            except ResearchBlocked as error:
                attempt.update(status="blocked", reason=error.code)
                record_attempt(attempt)
                raise
            except Exception:
                attempt.update(status="failed", reason="rolling_fit_failed")
                record_attempt(attempt)
                _fail("rolling_fit_failed", "训练拟合失败，完整家族已停止；不能静默删除失败参数。")
            attempt.update(status="completed", result=value, result_sha256=_digest(value))
            result["budget"]["completed_fit_runs"] += 1
            record_attempt(attempt)
            output["training"]["fits"].append({"attempt_index": attempt["attempt_index"], "candidate_id": name, "variant_id": variant,
                "model_sha256": value["model_sha256"], "training_input_sha256": value["training_input_sha256"],
                "artifact_sha256": fitted["fitted_state"]["sha256"]})
            check_cancel()
            return fitted

        for index, fold in enumerate(folds):
            check_cancel()
            dates = fold["account_dates"]
            if used_test & set(dates["test"]):
                _fail("rolling_duplicate_test_dates", "外层测试日期重复，研究已阻断。")
            used_test.update(dates["test"])
            view.validate_days(dates["train"])
            required = max(history_requirement(config) for config in configs)
            training = {"mode": frozen["training_mode"], "fit_performed": False, "fits": [],
                        "purpose": "train_only_transforms" if frozen["training_mode"] == "train_only" else "data_completeness_and_past_only_warmup", "trading_days": len(dates["train"]),
                        "maximum_lookback": required,
                        "warmup_at_training_end": {sid: {"published_rows": view.history_count(sid, dates["train"][-1], required, frozen["execution"]["decision_time"]),
                                                       "required": required} for sid in sorted(universe)}}
            output = {"test_year": fold["test_year"], "ranges": fold["ranges"], "account_dates": dates,
                      "training": training, "label_partitions": {}, "label_reports": {}, "selection": {}, "test_runs": {}}
            outputs.append(output)
            for horizon in HORIZONS:
                split = splits[horizon][index]
                output["label_partitions"][str(horizon)] = {phase: {"retained_anchors": split[phase], "purged_anchors": split["purged"][phase]}
                                                          for phase in ("train", "tune", "test")}
            for phase in ("train", "tune"):
                check_cancel()
                output["label_reports"][phase] = build_label_report(snapshot, as_of=dates[phase][-1],
                    anchor_start=dates[phase][0], anchor_end=dates[phase][-1], horizons=HORIZONS, include_rows=False, cancelled=cancelled, decision_time=frozen["execution"]["decision_time"])
            retained = sorted(set.intersection(*(set(output["label_partitions"][str(horizon)]["train"]["retained_anchors"]) for horizon in HORIZONS)))
            trained_baseline = train(fold, output, frozen["baseline"]["id"], None, frozen["baseline"]["strategy"], retained)
            output["baseline_strategy"] = trained_baseline
            trained_variants = {variant["variant_id"]: train(fold, output, variant["candidate_id"], variant["variant_id"], variant["strategy"], retained) for variant in variants}
            training["fit_performed"] = bool(training["fits"])
            training["retained_anchors"] = retained
            selections = {}
            # Complete every registered tuning variant before deciding whether
            # a candidate has any eligible choice. A failed risk gate is evidence,
            # not permission to remove that candidate from the statistical family.
            for candidate in frozen["candidates"]:
                scored = []
                output["selection"][candidate["id"]] = {"selected_variant_id": None, "scores": scored,
                    "selection_dates": [dates["tune"][0], dates["tune"][-1]], "status": "evaluating",
                    "objective": frozen["selection"], "risk_constraints": frozen["risk_constraints"],
                    "frozen_before_test": False}
                for variant in [variant for variant in variants if variant["candidate_id"] == candidate["id"]]:
                    config = trained_variants[variant["variant_id"]]
                    value = account(fold, "tune", candidate["id"], variant["variant_id"], config)
                    row = {"variant_id": variant["variant_id"], "grid_index": variant["grid_index"],
                           "strategy_sha256": variant["strategy_sha256"]}
                    scored.append(row)
                    try:
                        row.update(selection_evaluation(value, frozen["selection"], frozen["risk_constraints"]))
                    except ResearchBlocked as error:
                        row.update(eligible=None, status="blocked", reason=error.code)
                        output["selection"][candidate["id"]]["status"] = "blocked"
                        raise
            ineligible = []
            for candidate in frozen["candidates"]:
                selection = output["selection"][candidate["id"]]
                eligible = [row for row in selection["scores"] if row["eligible"]]
                if not eligible:
                    selection.update(status="blocked", reason="rolling_no_eligible_variant")
                    ineligible.append(candidate["id"])
                    continue
                choose = max if frozen["selection"]["direction"] == "maximize" else min
                winner = choose(eligible, key=lambda row: decimal(row["objective_value"]))
                selected = next(variant for variant in variants if variant["variant_id"] == winner["variant_id"])
                selections[candidate["id"]] = {**selected, "strategy": trained_variants[selected["variant_id"]]}
                selection.update(selected_variant_id=selected["variant_id"], strategy=trained_variants[selected["variant_id"]],
                                 status="selected", frozen_before_test=True)
            if ineligible:
                output["ineligible_candidates"] = ineligible
                _fail("rolling_no_eligible_variant", "至少一个预登记候选没有符合调参风险门槛的变体；完整家族已停止，不能删去它后继续测试或统计。")
            output["selection_sha256"] = _digest(output["selection"])
            # No test account or test-label report is computed before every
            # candidate's winner has been frozen for this fold.
            check_cancel()
            output["label_reports"]["test"] = build_label_report(snapshot, as_of=dates["test"][-1],
                anchor_start=dates["test"][0], anchor_end=dates["test"][-1], horizons=HORIZONS, include_rows=False, cancelled=cancelled, decision_time=frozen["execution"]["decision_time"])
            baseline = frozen["baseline"]
            value = account(fold, "test", baseline["id"], None, trained_baseline)
            baseline_returns.extend(_returns(value))
            output["test_runs"][baseline["id"]] = len(attempts) - 1
            for candidate in frozen["candidates"]:
                selected = selections[candidate["id"]]
                value = account(fold, "test", candidate["id"], selected["variant_id"], selected["strategy"])
                candidate_returns[candidate["id"]].extend(_returns(value))
                output["test_runs"][candidate["id"]] = len(attempts) - 1
        check_cancel()
        test_dates = sorted(used_test)
        if test_dates != [day for day in view.calendar if test_dates[0] <= day <= test_dates[-1]]:
            _fail("rolling_continuous_gap", "连续资金账户的外层测试日存在空档，不能跨过缺失交易日。")
        continuous = {"status": "running", "account_mode": "continuous_capital", "initial_reset_count": 1,
                      "dates": test_dates, "runs": {}, "summary": [], "model_schedules": {},
                      "year_boundary_cost_included": True, "forced_year_end_liquidation": False,
                      "definition": "全测试期从一笔初始现金起算，现金、持仓、未结权益和待执行订单跨年延续；新年度模型在上一交易日收盘决策时接管，实际换仓按原账户规则计税费和滑点。"}
        result["continuous_accounts"] = continuous
        pseudo_fold = {"test_year": None, "account_dates": {"continuous_test": test_dates}}
        for name in [frozen["baseline"]["id"], *(candidate["id"] for candidate in frozen["candidates"])]:
            schedule = []
            for index, fold in enumerate(outputs):
                first = fold["account_dates"]["test"][0]
                decision_from = first if index == 0 else view.calendar[view.index[first] - 1]
                selected_through = fold["account_dates"]["tune"][-1]
                strategy = fold["baseline_strategy"] if name == frozen["baseline"]["id"] else fold["selection"][name]["strategy"]
                schedule.append({"decision_from": decision_from, "selected_through": selected_through, "strategy": deepcopy(strategy)})
            config = {"kind": "scheduled_models", "segments": schedule}
            value = account(pseudo_fold, "continuous_test", name, None, config)
            continuous["runs"][name] = len(attempts) - 1
            continuous["model_schedules"][name] = schedule
            continuous["summary"].append({"id": name, "metrics": value["metrics"], "observations": len(test_dates)})
        continuous["status"] = "completed"
        baseline_account = attempts[continuous["runs"][frozen["baseline"]["id"]]]["result"]
        assessments = [{"candidate_id": candidate["id"], **assess_adoption(frozen["adoption_criteria"],
            attempts[continuous["runs"][candidate["id"]]]["result"], baseline_account, account_mode="continuous_capital")}
            for candidate in frozen["candidates"]]
        result["adoption_assessment"] = {"criteria": frozen["adoption_criteria"], "account_mode": "continuous_capital",
            "status": "not_registered" if not frozen["adoption_criteria"] else "blocked" if any(row["status"] == "blocked" for row in assessments) else "completed",
            "candidates": assessments, "automatic_adoption": False, "significance_used": False,
            "definition": "对已冻结年度选择的连续资金账户执行预登记数值门槛；不参与调参、不删除统计候选、不等于日收益均值显著性。"}
        descriptive = _descriptive(frozen, outputs, attempts, baseline_returns, candidate_returns, detail_sinks)
        descriptive["factor_correlations"] = _factor_correlations(frozen, outputs, view, check_cancel)
        statistics = compare_returns({**frozen["statistics"], "candidate_family": result["candidate_family"],
                                      "accounting_validated": True, "evaluation_dates": test_dates}, baseline_returns, candidate_returns)
        result.update(status="completed", significance_available=statistics["significance_available"], statistics=statistics, descriptive=descriptive,
                      out_of_sample={"dates": test_dates, "baseline": baseline_returns, "candidates": candidate_returns,
                                     "account_mode": "independent_annual_reset", "continuous_tradable_account": False,
                                     "year_boundary_cost_included": False,
                                     "definition": "每年按相同初始现金独立起算；拼接日收益用于统计，不模拟跨年清仓、换仓或资金转移。"},
                      warnings=["训练期先完成预登记的拟合并冻结；调参和测试期只应用冻结参数。" if frozen["training_mode"] == "train_only" else "固定规则未拟合；训练期仅核验数据并提供当时可知预热。",
                                "调参年选择参数，测试年只评估冻结选择；所有网格试验和候选都保留。",
                                "标签清除只影响标签锚点，不删除完整测试账户的末尾日收益。",
                                "年度独立账户拼接用于统计；另列连续资金账户真实保留跨年持仓及换仓成本，两种结果不能混称。",
                                "历史滚动属于回顾性研究；重复查看外层测试后改家族，需要新协议，不能称全新确认实验。"])
        result["warnings"].append("调参目标和风险门槛只用调参账户；采用门槛另用连续资金账户，既有p值只用于完整家族的年度重置日收益均值增量。")
        if view.evidence == "synthetic":
            result["warnings"].append("合成数据仅用于验证软件流程，不构成真实市场有效性证据。")
    except (ResearchBlocked, ResearchError, LabelError) as error:
        code = error.code if isinstance(error, ResearchBlocked) else (error.args[0] if isinstance(error, ResearchError) else "rolling_labels_invalid")
        message = str(error) if isinstance(error, _RollingBlocked) else "滚动研究未形成完整可检验家族，已停止；请查看原因与已保留的尝试。"
        result.update(status="blocked", reason=code, message=message, significance_available=False)
    return result


def generate_factor_family(*, family_id, weights, factors, max_depth=2, priority=None):
    """Full preregistered singles/pairs and exact removal edges; no silent trim."""
    _identifier(family_id)
    if type(max_depth) is not int or max_depth not in (1, 2):
        _fail("factor_depth", "本版组合只支持单因子及两因子同时满足。")
    if not isinstance(factors, list) or not 1 <= len(factors) <= 7:
        _fail("factor_budget", "因子清单须有 1 至 7 个明确因子，所有单因子和组合都会登记。")
    priority = [] if priority is None else priority
    baseline = {"id": "baseline", "strategy": _strategy({"kind": "constant_weight", "weights": weights, "priority": priority})}
    legacy = all(isinstance(factor, dict) and set(factor) == {"id", "kind", "lookback"} and factor.get("kind") == "moving_average" for factor in factors)
    if not legacy:
        prepared, names, definitions = [], set(), set()
        for factor in factors:
            if not isinstance(factor, dict):
                _fail("factor_unsupported", "因子生成器须接收完整、明确的因子规格。")
            raw = {key: value for key, value in factor.items() if key not in {"op", "threshold", "preprocessing"}}
            if raw.get("kind") == "moving_average":
                raw["kind"] = "moving_average_gap"
            normalized = normalize_factor(raw)
            config = _strategy({"kind": "factor_rules", "weights": weights, "priority": priority,
                "factors": [normalized], "condition": {"factor": normalized["id"], "op": factor.get("op", ">"), "threshold": factor.get("threshold", "0")},
                "preprocessing": {normalized["id"]: factor.get("preprocessing", {})}, "invalid_policy": "cash"})
            identity = _digest({"factor": {key: value for key, value in normalized.items() if key != "id"},
                               "condition": {key: value for key, value in config["condition"].items() if key != "factor"},
                               "preprocessing": config["preprocessing"][normalized["id"]]})
            if normalized["id"] in names or identity in definitions:
                _fail("factor_duplicate", "因子名称与完整条件定义不能重复。")
            names.add(normalized["id"])
            definitions.add(identity)
            prepared.append(config)
        candidates, edges, identities = [], [], {(): "baseline"}
        for depth in range(1, min(max_depth, len(prepared)) + 1):
            for indices in combinations(range(len(prepared)), depth):
                identity = "candidate-" + "-".join(str(index + 1) for index in indices)
                identities[indices] = identity
                selected = [prepared[index] for index in indices]
                config = _strategy({"kind": "factor_rules", "weights": weights, "priority": priority,
                    "factors": [item["factors"][0] for item in selected], "condition": {"all": [item["condition"] for item in selected]},
                    "preprocessing": {name: transform for item in selected for name, transform in item["preprocessing"].items()}, "invalid_policy": "cash"})
                candidates.append({"id": identity, "strategy": config, "parameter_grid": {}})
                for removed in indices:
                    retained = tuple(index for index in indices if index != removed)
                    edges.append({"from_candidate": identities[retained], "to_candidate": identity,
                                  "added_factor": prepared[removed]["factors"][0]["id"], "comparison": "addition_or_removal_ablation"})
        return {"family_id": family_id, "baseline": baseline, "candidates": candidates, "factors": deepcopy(factors),
                "ablation_edges": edges, "max_depth": max_depth, "combination_rule": "all_preregistered_factor_conditions",
                "training_mode": "train_only" if any(needs_fit(candidate["strategy"]) for candidate in candidates) else "fixed_no_fit",
                "candidate_count": len(candidates), "family_sha256": _digest({"baseline": baseline, "candidates": candidates, "factors": factors, "edges": edges})}
    names, windows = set(), set()
    for factor in factors:
        if not isinstance(factor, dict) or set(factor) != {"id", "kind", "lookback"} or factor["kind"] != "moving_average":
            _fail("factor_unsupported", "当前生成器仅支持明确的均线因子；未知因子不能猜测实现。")
        _identifier(factor["id"])
        window = _lookback(factor["lookback"])
        if factor["id"] in names or window in windows:
            _fail("factor_duplicate", "因子名称与均线窗口必须不重复。")
        names.add(factor["id"])
        windows.add(window)
    candidates, edges, identities = [], [], {(): "baseline"}
    for depth in range(1, min(max_depth, len(factors)) + 1):
        for indices in combinations(range(len(factors)), depth):
            identity = "candidate-" + "-".join(str(index + 1) for index in indices)
            identities[indices] = identity
            config = {"kind": "moving_average" if depth == 1 else "moving_average_all", "weights": weights, "priority": priority}
            config["lookback" if depth == 1 else "lookbacks"] = factors[indices[0]]["lookback"] if depth == 1 else [factors[i]["lookback"] for i in indices]
            candidates.append({"id": identity, "strategy": _strategy(config), "parameter_grid": {}})
            for removed in indices:
                retained = tuple(index for index in indices if index != removed)
                edges.append({"from_candidate": identities[retained], "to_candidate": identity,
                              "added_factor": factors[removed]["id"], "comparison": "addition_or_removal_ablation"})
    return {"family_id": family_id, "baseline": baseline, "candidates": candidates, "factors": deepcopy(factors),
            "ablation_edges": edges, "max_depth": max_depth, "combination_rule": "all_factors_positive",
            "candidate_count": len(candidates), "family_sha256": _digest({"baseline": baseline, "candidates": candidates, "factors": factors, "edges": edges})}
