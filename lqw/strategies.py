"""Built-in examples and an explicit trusted Python entry point."""
from __future__ import annotations

from decimal import Decimal
import json

from .contracts import Context, FactorValue, FactorValues, ResearchBlocked, TargetPortfolio, decimal, integer


class MovingAverageFactor:
    def __init__(self, lookback: int):
        self.lookback = integer(lookback, "lookback", 2)

    def compute(self, context: Context, securities) -> FactorValues:
        values = {}
        for sid in securities:
            rows = context.history(sid, self.lookback)
            if len(rows) < self.lookback or rows[-1]["date"] != context.date:
                values[sid] = FactorValue(None, False, "预热不足或当日收盘尚未公开")
            else:
                mean = sum(decimal(r["close"]) for r in rows) / len(rows)
                values[sid] = FactorValue(decimal(rows[-1]["close"]) / mean - 1, True)
        return values


class BuyAndHold:
    """Retry initial allocation until at least one fill; thereafter hold without rebalancing."""
    def __init__(self, weights, priority=()):
        self.target = TargetPortfolio(weights, priority)
        self.started = False

    def on_close(self, context: Context) -> TargetPortfolio:
        if context.positions:
            self.started = True
        if self.started:
            return TargetPortfolio(rebalance=False)
        # Before listing, leave that part in cash; never substitute another stock.
        weights = {k: v for k, v in self.target.weights.items() if k in context.securities}
        return TargetPortfolio(weights, [k for k in self.target.priority if k in weights])


class MovingAverage:
    def __init__(self, weights, lookback=20, priority=()):
        self.target = TargetPortfolio(weights, priority)
        self.factor = MovingAverageFactor(lookback)

    def on_close(self, context: Context) -> TargetPortfolio:
        eligible = [k for k in self.target.weights if k in context.securities]
        values = self.factor.compute(context, eligible)
        weights = {k: self.target.weights[k] if values[k].valid and values[k].value > 0 else Decimal(0) for k in eligible}
        return TargetPortfolio(weights, [k for k in self.target.priority if k in weights])


class ConstantWeight:
    def __init__(self, weights, priority=()):
        self.target = TargetPortfolio(weights, priority)

    def on_close(self, context):
        weights = {sid: value for sid, value in self.target.weights.items() if sid in context.securities}
        return TargetPortfolio(weights, [sid for sid in self.target.priority if sid in weights])


class MovingAverageAll:
    def __init__(self, weights, lookbacks, priority=()):
        self.target = TargetPortfolio(weights, priority)
        self.factors = [MovingAverageFactor(value) for value in lookbacks]

    def on_close(self, context):
        eligible = [sid for sid in self.target.weights if sid in context.securities]
        outputs = [factor.compute(context, eligible) for factor in self.factors]
        weights = {sid: self.target.weights[sid] if all(values[sid].valid and values[sid].value > 0 for values in outputs) else Decimal(0) for sid in eligible}
        return TargetPortfolio(weights, [sid for sid in self.target.priority if sid in weights])


class ScheduledTargets:
    """Explicit dated target schedule, useful for manual counterexamples and replay."""
    def __init__(self, config):
        self.targets = config.get("targets", {})

    def on_close(self, context):
        if context.date not in self.targets:
            return TargetPortfolio(rebalance=False)
        target = self.targets[context.date]
        return TargetPortfolio(target.get("weights", target), target.get("priority", ()) if "weights" in target else ())


PYTHON_FIELDS = {"kind", "source", "trusted_code_ack", "price_basis", "warmup", "history_window", "required_fields", "availability", "universe", "parameters"}


def normalize_python_strategy(config, *, require_window=False):
    """Validate declarations and syntax only. Never import or execute user code."""
    if not isinstance(config, dict) or config.get("kind") != "python" or set(config) - PYTHON_FIELDS:
        raise ResearchBlocked("strategy_contract", "Python策略只接受已声明的固定接口字段，不接受训练或未知字段。")
    if config.get("trusted_code_ack") is not True:
        raise ResearchBlocked("trusted_code_required", "Python策略是受信任本地代码，必须明确确认；工作进程不是恶意代码沙箱。")
    required = {"source", "price_basis", "warmup", "required_fields", "availability", "universe"}
    if required - config.keys() or not isinstance(config.get("source"), str) or not config["source"].strip():
        raise ResearchBlocked("strategy_contract", "Python策略必须完整声明源码、口径、预热、字段、时点和股票池。")
    if config["price_basis"] != "raw" or config["availability"] != "after_publication":
        raise ResearchBlocked("strategy_availability", "固定Python策略仅使用公开后的原始日线口径。")
    universe, fields = config["universe"], config["required_fields"]
    if (not isinstance(universe, list) or not universe or any(not isinstance(sid, str) or not sid for sid in universe)
            or len(set(universe)) != len(universe)):
        raise ResearchBlocked("strategy_universe", "Python策略必须声明不重复的稳定证券身份列表。")
    if (not isinstance(fields, list) or any(not isinstance(name, str) for name in fields)
            or len(set(fields)) != len(fields)
            or set(fields) - {"open", "high", "low", "close", "volume", "date", "security_id"}):
        raise ResearchBlocked("unavailable_fields", "Python策略字段必须是不重复、已经实现的已公开日线字段。")
    warmup = integer(config["warmup"], "warmup")
    if require_window and config.get("history_window") is None:
        raise ResearchBlocked("rolling_python_window", "滚动Python策略须明确有限history_window，以隔离同家族及后续模型的历史窗口。")
    window = None if config.get("history_window") is None else integer(config["history_window"], "history_window", 1)
    if window is not None and window < warmup:
        raise ResearchBlocked("history_window", "历史窗口不得小于声明的预热期。")
    parameters = config.get("parameters", {})
    if not isinstance(parameters, dict) or any(not isinstance(key, str) or not key for key in parameters):
        raise ResearchBlocked("strategy_parameters", "Python参数必须是明确的JSON对象，参数名须为非空文字。")
    try:
        copied = json.loads(json.dumps(parameters, ensure_ascii=False, allow_nan=False))
        compile(config["source"], "<versioned-user-strategy>", "exec")
    except (TypeError, ValueError, SyntaxError):
        raise ResearchBlocked("strategy_source_or_parameters", "Python语法或参数无法校验；静态检查未执行源码。") from None
    result = {**config, "warmup": warmup, "parameters": copied, "universe": list(universe), "required_fields": list(fields)}
    if "history_window" in config:
        result["history_window"] = window
    return result


def load_strategy(config: dict):
    if not isinstance(config, dict):
        raise ResearchBlocked("strategy_contract", "策略规格必须是对象")
    kind = config.get("kind", "buy_hold")
    fields = {
        "buy_hold": {"kind", "weights", "priority", "price_basis"},
        "moving_average": {"kind", "weights", "priority", "price_basis", "lookback"},
        "constant_weight": {"kind", "weights", "priority", "price_basis"},
        "moving_average_all": {"kind", "weights", "priority", "price_basis", "lookbacks"},
        "factor_rules": {"kind", "weights", "priority", "price_basis", "factors", "condition", "invalid_policy", "preprocessing", "fitted_state"},
        "targets": {"kind", "targets", "price_basis"},
        "python": PYTHON_FIELDS,
        "macro_overlay": {"kind", "mode", "base_strategy", "macro_version", "policy", "price_basis"},
        "scheduled_models": {"kind", "segments", "price_basis"},
    }
    if kind in fields and set(config) - fields[kind]:
        raise ResearchBlocked("unknown_strategy_parameter", f"不支持的策略参数：{sorted(set(config) - fields[kind])}")
    if config.get("price_basis", "raw") != "raw":
        raise ResearchBlocked("price_basis", "首版示例使用原始价；复权策略须另行声明和实现，不能叠加到账户收益")
    if kind == "macro_overlay":
        from .macro_overlay import MacroOverlay
        return MacroOverlay(config)
    if kind == "scheduled_models":
        from .scheduled_models import ScheduledModels
        return ScheduledModels(config)
    if kind == "factor_rules":
        from .factors import FactorRuleStrategy
        return FactorRuleStrategy(config)
    if kind in ("buy_hold", "moving_average", "constant_weight", "moving_average_all"):
        if not config.get("weights"):
            raise ResearchBlocked("missing_weights", "请明确目标证券与权重")
        if kind == "buy_hold":
            return BuyAndHold(config["weights"], config.get("priority", ()))
        if kind == "constant_weight":
            return ConstantWeight(config["weights"], config.get("priority", ()))
        if kind == "moving_average_all":
            windows = config.get("lookbacks")
            if not isinstance(windows, list) or not windows or len(windows) != len(set(windows)):
                raise ResearchBlocked("strategy_lookbacks", "均线组合须明确不重复窗口。")
            return MovingAverageAll(config["weights"], windows, config.get("priority", ()))
        return MovingAverage(config["weights"], config.get("lookback", 20), config.get("priority", ()))
    if kind == "targets":
        return ScheduledTargets(config)
    if kind == "python":
        config = normalize_python_strategy(config)
        namespace = {"TargetPortfolio": TargetPortfolio, "FactorValue": FactorValue, "Decimal": Decimal}
        exec(compile(config["source"], "<versioned-user-strategy>", "exec"), namespace)
        factory = namespace.get("create_strategy")
        if not callable(factory):
            raise ResearchBlocked("strategy_factory", "Python 源码必须定义 create_strategy(parameters)")
        strategy = factory(dict(config.get("parameters", {})))
        if not callable(getattr(strategy, "on_close", None)):
            raise ResearchBlocked("strategy_interface", "策略必须实现 on_close(context)")
        return strategy
    raise ResearchBlocked("unknown_strategy", f"不支持的策略类型：{kind}")


def strategy_universe(config):
    """Static, declared candidate universe; listing filters are applied later at T."""
    kind = config.get("kind", "buy_hold")
    if kind == "scheduled_models":
        from .scheduled_models import segments
        return set().union(*(strategy_universe(segment["strategy"]) for segment in segments(config)))
    if kind == "macro_overlay":
        children = [config["base_strategy"], *config["policy"]["strategy_by_label"].values()]
        return set().union(*(strategy_universe(child) for child in children))
    if kind == "python":
        return set(config["universe"])
    if kind == "targets":
        return set().union(*(set(item.get("weights", item)) for item in config.get("targets", {}).values()))
    return set(config.get("weights", {}))


def history_requirement(config):
    kind = config.get("kind", "buy_hold")
    if kind == "scheduled_models":
        from .scheduled_models import segments
        requirements = [history_requirement(segment["strategy"]) for segment in segments(config)]
        return None if None in requirements else max(requirements, default=1)
    if kind == "macro_overlay":
        children = [config["base_strategy"], *config["policy"]["strategy_by_label"].values()]
        requirements = [history_requirement(child) for child in children]
        return None if None in requirements else max(requirements, default=1)
    if kind == "python":
        return integer(config["history_window"], "history_window", 1) if config.get("history_window") is not None else None
    if kind == "moving_average":
        return integer(config.get("lookback", 20), "lookback", 2)
    if kind == "moving_average_all":
        return max(integer(value, "lookback", 2) for value in config["lookbacks"])
    if kind == "factor_rules":
        from .factors import normalize_factor_strategy
        normalized = normalize_factor_strategy(config, allow_unfitted=True)
        return max(spec.get("history_window", spec["warmup"]) for spec in normalized["factors"])
    return 1
