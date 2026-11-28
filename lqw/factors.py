"""Versioned market factors, three-valued conditions and train-only transforms.

This is a research contract for trusted local code, not a Python sandbox.  The
factor context has no snapshot pointer, future rows or account balances.  A
fitted transform is immutable JSON and cannot refit while an account is running.
"""
from __future__ import annotations

from array import array
from copy import deepcopy
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
import hashlib
import json
import math
import re
from types import MappingProxyType
from typing import Mapping

import numpy as np

from .contracts import Context, FactorValue, ResearchBlocked, TargetPortfolio, decimal, integer

FACTOR_VERSION = "market-factors-v1"
FIT_VERSION = "train-only-factor-transforms-v1"
FIELDS = {"open", "high", "low", "close", "volume"}
COMPARISONS = {">", ">=", "<", "<=", "==", "!="}
IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError):
        raise ResearchBlocked("factor_json", "因子规格必须使用有限、可序列化的 JSON。") from None


def digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _name(value):
    if type(value) is not str or not IDENTIFIER.fullmatch(value):
        raise ResearchBlocked("factor_identifier", "因子名称须为 1 至 64 位英文、数字、点、短横线或下划线。")
    return value


@dataclass(frozen=True)
class MarketContext:
    """The same past-only market view in training and in an account."""
    date: str
    securities: tuple[str, ...]
    decision_time: str = "21:30"
    _history: Mapping = field(default_factory=dict, repr=False)

    def history(self, security_id, count=None):
        if security_id not in self.securities:
            raise ResearchBlocked("unknown_security", "证券不在当前已上市股票池。")
        rows = self._history.get(security_id, ())
        if count is None:
            return rows
        return rows[-integer(count, "history count", 1):]


def market_context(context, securities=None):
    chosen = tuple(context.securities if securities is None else securities)
    if set(chosen) - set(context.securities):
        raise ResearchBlocked("factor_universe", "因子不能查看当前股票池以外的证券。")
    return MarketContext(context.date, chosen, getattr(context, "decision_time", "21:30"),
                         MappingProxyType({sid: context.history(sid) for sid in chosen}))


def normalize_factor(spec):
    if not isinstance(spec, dict):
        raise ResearchBlocked("factor_spec", "每个因子必须有明确规格。")
    spec = json.loads(_canonical(spec))
    common = {"id", "kind", "price_basis", "warmup", "required_fields", "availability"}
    parameters = {
        "field": {"field"}, "momentum": {"lookback"}, "moving_average_gap": {"lookback"},
        "volatility": {"lookback"}, "volume_ratio": {"lookback"},
        "python": {"source", "parameters", "trusted_code_ack", "history_window"},
    }
    kind = spec.get("kind")
    if type(kind) is not str or kind not in parameters or set(spec) - common - parameters[kind]:
        raise ResearchBlocked("factor_kind", "因子类型或参数尚无明确实现，不能猜测计算。")
    output = {"id": _name(spec.get("id")), "kind": kind, "price_basis": spec.get("price_basis", "raw"),
              "availability": spec.get("availability", "after_publication")}
    if output["price_basis"] != "raw" or output["availability"] != "after_publication":
        raise ResearchBlocked("factor_availability", "本版市场因子使用明确公开后的原始日线，其他口径须独立实现。")
    if kind == "field":
        requested = spec.get("field")
        if requested not in FIELDS:
            raise ResearchBlocked("factor_field", "字段因子只接受已公开的开高低收或成交量。")
        output["field"] = requested
        minimum, required = 1, [requested]
    elif kind == "python":
        if spec.get("trusted_code_ack") is not True:
            raise ResearchBlocked("trusted_code_required", "Python 因子属于受信任本地代码，必须明确确认；接口不是安全沙箱。")
        if not isinstance(spec.get("source"), str) or not spec["source"].strip():
            raise ResearchBlocked("factor_source", "Python 因子须提供 create_factor(parameters) 源码。")
        if not isinstance(spec.get("parameters", {}), dict):
            raise ResearchBlocked("factor_parameters", "Python 因子参数必须是对象。")
        if "warmup" not in spec or "required_fields" not in spec or "history_window" not in spec:
            raise ResearchBlocked("factor_declaration", "Python 因子须明确字段、预热和有限历史窗口。")
        minimum = integer(spec["warmup"], "factor warmup", 1)
        window = integer(spec["history_window"], "factor history_window", minimum)
        required = spec["required_fields"]
        output.update(source=spec["source"], parameters=spec.get("parameters", {}), trusted_code_ack=True, history_window=window)
    else:
        lookback = integer(spec.get("lookback"), "factor lookback", 2 if kind in {"moving_average_gap", "volatility"} else 1)
        if lookback > 10000:
            raise ResearchBlocked("factor_lookback", "因子窗口超过显式上限 10000 个已公开观察值。")
        output["lookback"] = lookback
        minimum = lookback if kind == "moving_average_gap" else lookback + 1
        required = ["volume"] if kind == "volume_ratio" else ["close"]
    if not isinstance(required, list) or not required or any(type(x) is not str for x in required) or len(required) != len(set(required)) or set(required) - FIELDS:
        raise ResearchBlocked("factor_fields", "因子须声明不重复、已支持的市场字段。")
    if kind != "python" and "required_fields" in spec and (not isinstance(spec["required_fields"], list) or any(type(value) is not str for value in spec["required_fields"]) or sorted(spec["required_fields"]) != sorted(required)):
        raise ResearchBlocked("factor_fields", "内置因子声明字段必须与实际计算一致。")
    output["required_fields"] = sorted(required)
    output["warmup"] = integer(spec.get("warmup", minimum), "factor warmup", minimum)
    if kind == "python" and output["history_window"] < output["warmup"]:
        raise ResearchBlocked("factor_history", "历史窗口不能短于预热期。")
    return output


def _condition(value, names, depth=0):
    if not isinstance(value, dict) or depth > 8:
        raise ResearchBlocked("factor_condition", "条件必须是明确对象，嵌套不得超过 8 层。")
    if set(value) in ({"all"}, {"any"}):
        operator = next(iter(value))
        children = value[operator]
        if not isinstance(children, list) or not 1 <= len(children) <= 32:
            raise ResearchBlocked("factor_condition", "all/any 必须包含 1 至 32 个条件。")
        return {operator: [_condition(child, names, depth + 1) for child in children]}
    if set(value) == {"not"}:
        return {"not": _condition(value["not"], names, depth + 1)}
    if set(value) != {"factor", "op", "threshold"} or type(value["factor"]) is not str or value["factor"] not in names or type(value["op"]) is not str or value["op"] not in COMPARISONS:
        raise ResearchBlocked("factor_condition", "比较必须引用已声明因子、明确运算符和阈值。")
    threshold = value["threshold"]
    if isinstance(threshold, dict):
        if set(threshold) != {"train_quantile"}:
            raise ResearchBlocked("factor_threshold", "拟合阈值只支持预登记的训练分位数。")
        quantile = decimal(threshold["train_quantile"], "train_quantile")
        if not Decimal(0) <= quantile <= Decimal(1):
            raise ResearchBlocked("factor_threshold", "训练分位数必须在 0 至 1 之间。")
        threshold = {"train_quantile": format(quantile.normalize(), "f")}
    else:
        threshold = str(decimal(threshold, "factor threshold"))
    return {"factor": value["factor"], "op": value["op"], "threshold": threshold}


def _quantiles(condition, output=None):
    output = {} if output is None else output
    if "factor" in condition:
        if isinstance(condition["threshold"], dict):
            output.setdefault(condition["factor"], set()).add(condition["threshold"]["train_quantile"])
    elif "not" in condition:
        _quantiles(condition["not"], output)
    else:
        for child in next(iter(condition.values())):
            _quantiles(child, output)
    return output


def normalize_factor_strategy(config, *, allow_unfitted=False):
    allowed = {"kind", "weights", "priority", "price_basis", "factors", "condition", "invalid_policy", "preprocessing", "fitted_state"}
    if not isinstance(config, dict) or config.get("kind") != "factor_rules" or set(config) - allowed:
        raise ResearchBlocked("factor_strategy", "条件策略含未知字段或缺少 factor_rules 类型。")
    target = TargetPortfolio(config.get("weights", {}), config.get("priority", []))
    if not target.weights or config.get("price_basis", "raw") != "raw":
        raise ResearchBlocked("factor_strategy", "条件策略须明确股票权重并使用原始价格。")
    specs = config.get("factors")
    if not isinstance(specs, list) or not 1 <= len(specs) <= 32:
        raise ResearchBlocked("factor_count", "条件策略须登记 1 至 32 个因子。")
    factors = [normalize_factor(spec) for spec in specs]
    names = [spec["id"] for spec in factors]
    if len(names) != len(set(names)):
        raise ResearchBlocked("factor_duplicate", "同一策略中的因子名称不能重复。")
    preprocessing = config.get("preprocessing", {})
    if not isinstance(preprocessing, dict) or set(preprocessing) - set(names):
        raise ResearchBlocked("factor_preprocessing", "预处理只能引用本策略已登记因子。")
    transforms = {}
    for name in names:
        transform = preprocessing.get(name, {})
        if not isinstance(transform, dict) or set(transform) - {"missing", "standardize"}:
            raise ResearchBlocked("factor_preprocessing", "预处理只支持明确的缺失值和标准化合同。")
        transform = {"missing": transform.get("missing", "invalid"), "standardize": transform.get("standardize", "none")}
        if type(transform["missing"]) is not str or type(transform["standardize"]) is not str or transform["missing"] not in {"invalid", "train_median"} or transform["standardize"] not in {"none", "train_zscore"}:
            raise ResearchBlocked("factor_preprocessing", "预处理方式尚未实现，不能默认替换。")
        transforms[name] = transform
    invalid = config.get("invalid_policy", "cash")
    if type(invalid) is not str or invalid not in {"cash", "block"}:
        raise ResearchBlocked("factor_invalid_policy", "无效条件须明确选择留现金或阻断。")
    normalized = {"kind": "factor_rules", "price_basis": "raw", "weights": {sid: str(weight) for sid, weight in target.weights.items()},
                  "priority": list(target.priority), "factors": factors, "condition": _condition(config.get("condition"), set(names)),
                  "invalid_policy": invalid, "preprocessing": transforms}
    if "fitted_state" in config:
        normalized["fitted_state"] = json.loads(_canonical(config["fitted_state"]))
        _validate_fit(normalized)
    elif needs_fit(normalized) and not allow_unfitted:
        raise ResearchBlocked("factor_fit_required", "训练期预处理或阈值尚未拟合，不能拿测试数据补算。")
    return normalized


def definition(config):
    return {key: value for key, value in config.items() if key != "fitted_state"}


def needs_fit(config):
    return bool(_quantiles(config["condition"])) or any(value["missing"] != "invalid" or value["standardize"] != "none" for value in config["preprocessing"].values())


def _validate_fit(config):
    fitted = config["fitted_state"]
    required = {"version", "definition_sha256", "training", "features", "model_sha256", "sha256"}
    if not isinstance(fitted, dict) or set(fitted) != required or fitted["version"] != FIT_VERSION \
            or fitted["definition_sha256"] != digest(definition(config)) or fitted["sha256"] != digest({key: value for key, value in fitted.items() if key != "sha256"}):
        raise ResearchBlocked("factor_fit_identity", "拟合参数与策略定义不匹配或内容校验失败。")
    if fitted["model_sha256"] != digest({"definition_sha256": fitted["definition_sha256"], "features": fitted["features"]}):
        raise ResearchBlocked("factor_fit_identity", "拟合模型内容校验失败。")
    training = fitted["training"]
    if not isinstance(training, dict) or not {"start_date", "end_date", "snapshot_sha256", "input_sha256", "observations", "context", "decision_time", "retained_dates"} <= set(training):
        raise ResearchBlocked("factor_fit_provenance", "拟合参数缺少训练区间和输入证据。")
    from .contracts import iso_date
    if iso_date(training["start_date"]) > iso_date(training["end_date"]) or training["context"] != "market_only" or integer(training["observations"], "training observations", 1) < 1:
        raise ResearchBlocked("factor_fit_provenance", "训练区间或训练上下文不合法。")
    retained = training["retained_dates"]
    if not isinstance(retained, list) or not retained or any(type(day) is not str for day in retained) or retained != sorted(set(retained)) or any(not training["start_date"] <= iso_date(day) <= training["end_date"] for day in retained):
        raise ResearchBlocked("factor_fit_provenance", "拟合产物须保留实际训练日期，不能事后改换锚点。")
    features = fitted["features"]
    names = {factor["id"] for factor in config["factors"]}
    if not isinstance(features, dict) or set(features) != names:
        raise ResearchBlocked("factor_fit_features", "拟合参数没有覆盖完整因子集合。")
    quantiles = _quantiles(config["condition"])
    for spec in config["factors"]:
        name, parameters = spec["id"], features[spec["id"]]
        if not isinstance(parameters, dict) or set(parameters) != {"definition_sha256", "valid_observations", "missing_observations", "median", "mean", "scale", "quantiles"} \
                or parameters["definition_sha256"] != digest(spec):
            raise ResearchBlocked("factor_fit_features", "单因子拟合参数与已冻结定义不一致。")
        integer(parameters["valid_observations"], "valid observations", 1)
        integer(parameters["missing_observations"], "missing observations")
        for key in ("median", "mean", "scale"):
            if parameters[key] is not None:
                decimal(parameters[key], key)
        transform = config["preprocessing"][name]
        if transform["missing"] == "train_median" and parameters["median"] is None:
            raise ResearchBlocked("factor_fit_features", "训练中位数缺失，不能临时填零。")
        if transform["standardize"] == "train_zscore" and (parameters["mean"] is None or parameters["scale"] is None or decimal(parameters["scale"]) <= 0):
            raise ResearchBlocked("factor_fit_features", "训练标准差缺失或非正。")
        if not isinstance(parameters["quantiles"], dict) or set(parameters["quantiles"]) != quantiles.get(name, set()):
            raise ResearchBlocked("factor_fit_features", "阈值未覆盖预登记的训练分位数。")
        for threshold in parameters["quantiles"].values():
            decimal(threshold, "fitted threshold")


class BuiltinFactor:
    def __init__(self, spec):
        self.spec = spec

    def compute(self, context, securities):
        result = {}
        spec, kind = self.spec, self.spec["kind"]
        for sid in securities:
            rows = context.history(sid, spec["warmup"])
            if len(rows) < spec["warmup"] or rows[-1]["date"] != context.date:
                result[sid] = FactorValue(None, False, "预热不足或当日市场数据尚未公开")
                continue
            if any(row.get(key) is None for row in rows for key in spec["required_fields"]):
                result[sid] = FactorValue(None, False, "声明字段存在明确空值")
                continue
            with localcontext() as context_precision:
                context_precision.prec = 40
                if kind == "field":
                    value = decimal(rows[-1][spec["field"]])
                elif kind == "moving_average_gap":
                    window = rows[-spec["lookback"]:]
                    value = decimal(rows[-1]["close"]) / (sum(decimal(row["close"]) for row in window) / len(window)) - 1
                elif kind == "momentum":
                    value = decimal(rows[-1]["close"]) / decimal(rows[-spec["lookback"] - 1]["close"]) - 1
                elif kind == "volume_ratio":
                    window = rows[-spec["lookback"] - 1:-1]
                    average = sum(decimal(row["volume"]) for row in window) / len(window)
                    if average <= 0:
                        result[sid] = FactorValue(None, False, "此前成交量均值为零")
                        continue
                    value = decimal(rows[-1]["volume"]) / average
                else:
                    window = rows[-spec["lookback"] - 1:]
                    returns = [decimal(current["close"]) / decimal(previous["close"]) - 1 for previous, current in zip(window, window[1:])]
                    mean = sum(returns) / len(returns)
                    value = (sum((item - mean) ** 2 for item in returns) / (len(returns) - 1)).sqrt()
            result[sid] = FactorValue(value, True)
        return result


def load_factor(spec):
    spec = normalize_factor(spec)
    if spec["kind"] != "python":
        return BuiltinFactor(spec)
    namespace = {"FactorValue": FactorValue, "Decimal": Decimal}
    try:
        exec(compile(spec["source"], "<versioned-user-factor>", "exec"), namespace)
        factory = namespace.get("create_factor")
        if not callable(factory):
            raise ResearchBlocked("factor_factory", "Python 因子必须定义 create_factor(parameters)。")
        value = factory(deepcopy(spec["parameters"]))
    except ResearchBlocked:
        raise
    except Exception:
        raise ResearchBlocked("factor_factory", "Python 因子初始化失败；未保留未经审核的异常原文。") from None
    if not callable(getattr(value, "compute", None)):
        raise ResearchBlocked("factor_interface", "Python 因子须实现 compute(context, securities)。")
    return value


def checked_factor_values(values, securities):
    if not isinstance(values, Mapping) or set(values) != set(securities):
        raise ResearchBlocked("factor_return", "因子须为每个请求证券返回数值、有效性和不可计算原因，不能遗漏或增加证券。")
    output = {}
    for sid, value in values.items():
        if isinstance(value, dict) and not (set(value) - {"value", "valid", "reason"}) and {"value", "valid"} <= set(value):
            value = FactorValue(**value)
        if not isinstance(value, FactorValue):
            raise ResearchBlocked("factor_return", "因子值须使用 FactorValue 或完整等价对象。")
        output[sid] = value
    return output


class FactorPipeline:
    def __init__(self, config, *, allow_unfitted=False):
        self.config = normalize_factor_strategy(config, allow_unfitted=allow_unfitted)
        self.factors = {spec["id"]: load_factor(spec) for spec in self.config["factors"]}

    def raw_values(self, context, securities, *, cache=None):
        context = market_context(context, securities)
        output = {}
        for spec in self.config["factors"]:
            cache_key = (context.date, context.decision_time, digest(spec), tuple(securities)) if cache is not None and spec["kind"] != "python" else None
            if cache_key is not None and cache_key in cache:
                output[spec["id"]] = dict(cache[cache_key])
                continue
            # One factor cannot gain an undeclared larger history window from a
            # neighbouring factor in the same strategy.
            window = spec.get("history_window", spec["warmup"])
            fields = set(spec["required_fields"]) | {"date", "security_id"}
            selected = MarketContext(context.date, tuple(securities), context.decision_time,
                                     MappingProxyType({sid: tuple(MappingProxyType({key: value for key, value in row.items() if key in fields}) for row in context.history(sid, window)) for sid in securities}))
            try:
                values = self.factors[spec["id"]].compute(selected, tuple(securities))
            except ResearchBlocked:
                raise
            except Exception:
                raise ResearchBlocked("factor_compute", "因子计算失败；完整研究已停止，不能悄悄删除这个候选。") from None
            output[spec["id"]] = checked_factor_values(values, securities)
            if cache_key is not None:
                cache[cache_key] = dict(output[spec["id"]])
        return output

    def values(self, context, securities, *, raw_cache=None):
        output = self.raw_values(context, securities, cache=raw_cache)
        fitted = self.config.get("fitted_state")
        if needs_fit(self.config) and fitted is None:
            raise ResearchBlocked("factor_fit_required", "拟合参数不存在，账户中不能临时训练。")
        if fitted is not None:
            training = fitted["training"]
            if context.date <= training["end_date"]:
                raise ResearchBlocked("factor_fit_lookahead", "拟合参数只能用于训练结束之后的决策日期。")
            if getattr(context, "decision_time", "21:30") != training["decision_time"]:
                raise ResearchBlocked("factor_fit_clock", "应用时点与冻结的训练时点不同。")
        for name, values in output.items():
            transform = self.config["preprocessing"][name]
            parameters = fitted["features"][name] if fitted is not None else None
            for sid, item in list(values.items()):
                if not item.valid:
                    if transform["missing"] != "train_median":
                        continue
                    value = decimal(parameters["median"])
                else:
                    value = item.value
                if transform["standardize"] == "train_zscore":
                    value = (value - decimal(parameters["mean"])) / decimal(parameters["scale"])
                values[sid] = FactorValue(value, True)
        return output


def evaluate_condition(condition, values, sid, fitted=None):
    """Kleene logic: notably NOT unknown stays unknown instead of buying."""
    if "all" in condition or "any" in condition:
        operator = "all" if "all" in condition else "any"
        children = [evaluate_condition(child, values, sid, fitted) for child in condition[operator]]
        if operator == "all":
            return False if False in children else (None if None in children else True)
        return True if True in children else (None if None in children else False)
    if "not" in condition:
        value = evaluate_condition(condition["not"], values, sid, fitted)
        return None if value is None else not value
    item = values[condition["factor"]][sid]
    if not item.valid:
        return None
    threshold = condition["threshold"]
    if isinstance(threshold, dict):
        if fitted is None:
            raise ResearchBlocked("factor_fit_required", "训练分位数不存在，不能在当前数据临时选择阈值。")
        threshold = fitted["features"][condition["factor"]]["quantiles"][threshold["train_quantile"]]
    threshold = decimal(threshold)
    return {">": item.value > threshold, ">=": item.value >= threshold, "<": item.value < threshold,
            "<=": item.value <= threshold, "==": item.value == threshold, "!=": item.value != threshold}[condition["op"]]


class FactorRuleStrategy:
    def __init__(self, config):
        self.pipeline = FactorPipeline(config)
        self.config = self.pipeline.config
        self.last_diagnostics = {}

    def on_close(self, context):
        eligible = tuple(sid for sid in self.config["weights"] if sid in context.securities)
        values = self.pipeline.values(context, eligible)
        weights, invalid = {}, 0
        for sid in eligible:
            selected = evaluate_condition(self.config["condition"], values, sid, self.config.get("fitted_state"))
            if selected is None:
                invalid += 1
                if self.config["invalid_policy"] == "block":
                    raise ResearchBlocked("factor_invalid", "当日条件包含不可计算因子，按预登记规则停止账户。")
            weights[sid] = self.config["weights"][sid] if selected is True else "0"
        self.last_diagnostics = {"version": FACTOR_VERSION, "invalid_conditions": invalid,
                                 "eligible_securities": len(eligible), "selected_securities": sum(decimal(weight) > 0 for weight in weights.values()),
                                 "invalid_factors": {name: sum(not item.valid for item in output.values()) for name, output in values.items()},
                                 "fit_sha256": self.config.get("fitted_state", {}).get("sha256")}
        return TargetPortfolio(weights, [sid for sid in self.config["priority"] if sid in weights])


def fit_factor_rules(config, contexts, *, training):
    """Fit only from supplied, purged training contexts; never from an account.

    Numeric fitting uses finite float64, population standard deviation (ddof=0)
    and linear quantile interpolation. The transform values are frozen decimal
    strings. This numerical contract is distinct from exact-cent accounting.
    """
    normalized = normalize_factor_strategy(config, allow_unfitted=True)
    if "fitted_state" in normalized:
        raise ResearchBlocked("factor_refit", "训练输入不能携带旧拟合参数，须从冻结的原始定义重新拟合。")
    if not needs_fit(normalized):
        return normalized
    from .contracts import iso_date
    metadata = deepcopy(training)
    if not isinstance(metadata, dict) or not {"start_date", "end_date", "snapshot_sha256", "decision_time"} <= set(metadata):
        raise ResearchBlocked("factor_training", "训练须明确区间、快照身份及决策时点。")
    start, end = iso_date(metadata["start_date"]), iso_date(metadata["end_date"])
    if start > end:
        raise ResearchBlocked("factor_training", "训练结束早于开始。")
    pipeline = FactorPipeline(normalized, allow_unfitted=True)
    samples = {spec["id"]: array("d") for spec in normalized["factors"]}
    input_hash, count, previous, retained = hashlib.sha256(), 0, None, []
    for context in contexts:
        if not start <= context.date <= end or (previous is not None and context.date <= previous):
            raise ResearchBlocked("factor_training_boundary", "训练日期越界、重复或逆序；不能把调参/测试日期混入拟合。")
        if getattr(context, "decision_time", "21:30") != metadata["decision_time"]:
            raise ResearchBlocked("factor_training_clock", "训练数据公开截止时点与登记不一致。")
        previous = context.date
        retained.append(context.date)
        eligible = tuple(sorted(sid for sid in normalized["weights"] if sid in context.securities))
        values = pipeline.raw_values(context, eligible)
        for sid in eligible:
            row = {"date": context.date, "security_id": sid, "values": {}}
            for name in samples:
                item = values[name][sid]
                value = float(item.value) if item.valid else math.nan
                if item.valid and not math.isfinite(value):
                    raise ResearchBlocked("factor_training_number", "因子值超出训练数值范围。")
                samples[name].append(value)
                row["values"][name] = {"value": str(item.value) if item.valid else None, "valid": item.valid, "reason": item.reason}
            input_hash.update((_canonical(row) + "\n").encode())
            count += 1
    if not count:
        raise ResearchBlocked("factor_training_empty", "训练期没有可核对的证券观察值。")
    features, quantiles = {}, _quantiles(normalized["condition"])
    for spec in normalized["factors"]:
        name = spec["id"]
        data = np.asarray(samples.pop(name), dtype=np.float64)
        valid = np.isfinite(data)
        valid_count, missing_count = int(valid.sum()), int((~valid).sum())
        if not valid_count:
            raise ResearchBlocked("factor_training_empty", "至少一个因子在训练期全部不可计算，不能用零代替。")
        observed = data[valid]
        transform = normalized["preprocessing"][name]
        median = float(np.quantile(observed, 0.5, method="linear")) if transform["missing"] == "train_median" else None
        if median is not None:
            data[~valid] = median
        else:
            data = observed
        mean = scale = None
        if transform["standardize"] == "train_zscore":
            with np.errstate(over="ignore", invalid="ignore"):
                mean, scale = float(np.mean(data)), float(np.std(data, ddof=0))
            if not math.isfinite(mean) or not math.isfinite(scale) or scale <= 0:
                raise ResearchBlocked("factor_training_scale", "训练标准差为零或数值溢出，不能制造标准化信号。")
            data = (data - mean) / scale
        thresholds = {q: float(np.quantile(data, float(q), method="linear")) for q in sorted(quantiles.get(name, set()))}
        if any(not math.isfinite(value) for value in thresholds.values()):
            raise ResearchBlocked("factor_training_number", "训练分位数不是有限值。")
        features[name] = {"definition_sha256": digest(spec), "valid_observations": valid_count, "missing_observations": missing_count,
                          "median": str(median) if median is not None else None, "mean": str(mean) if mean is not None else None,
                          "scale": str(scale) if scale is not None else None, "quantiles": {q: str(value) for q, value in thresholds.items()}}
    metadata.update(input_sha256=input_hash.hexdigest(), observations=count, context="market_only", retained_dates=retained,
                    numerical_contract="float64; population_std_ddof0; linear_quantile")
    fitted = {"version": FIT_VERSION, "definition_sha256": digest(normalized), "training": metadata, "features": features}
    fitted["model_sha256"] = digest({"definition_sha256": fitted["definition_sha256"], "features": fitted["features"]})
    fitted["sha256"] = digest(fitted)
    normalized["fitted_state"] = fitted
    _validate_fit(normalized)
    return normalized
