"""Frozen close-time model changes inside one uninterrupted account."""
from __future__ import annotations

import bisect
from types import MappingProxyType

from .contracts import Context, ResearchBlocked, TargetPortfolio, checked_target, iso_date


def segments(config):
    from .strategies import normalize_python_strategy
    result = config.get("segments")
    if not isinstance(result, list) or not result:
        raise ResearchBlocked("model_schedule", "连续账户必须有非空冻结模型日程。")
    previous, normalized = None, []
    for segment in result:
        if not isinstance(segment, dict) or set(segment) != {"decision_from", "selected_through", "strategy"}:
            raise ResearchBlocked("model_schedule", "每段必须明确决策生效日、选择截止日与冻结策略。")
        day = iso_date(segment["decision_from"])
        selected = iso_date(segment["selected_through"])
        if selected > day or (previous is not None and day <= previous):
            raise ResearchBlocked("model_schedule_future", "模型必须在本段首次决策前选定，生效日期不得重复或倒序。")
        child = segment["strategy"]
        if not isinstance(child, dict) or child.get("kind") in {"scheduled_models", "macro_overlay", "targets"}:
            raise ResearchBlocked("model_schedule_strategy", "连续模型日程只接受明确内置规则、因子或固定Python策略，不能嵌套日程。")
        if child.get("kind") == "python":
            child = normalize_python_strategy(child, require_window=True)
        if child.get("fitted_state", {}).get("training", {}).get("end_date", day) > day:
            raise ResearchBlocked("model_schedule_future", "模型拟合使用了本段决策日之后的数据。")
        previous = day
        normalized.append({**segment, "strategy": child})
    return normalized


class ScheduledModels:
    def __init__(self, config):
        self.segments = segments(config)
        self.dates = [segment["decision_from"] for segment in self.segments]
        self.current, self.strategy, self.config, self.last_decision = None, None, None, {}

    def on_close(self, context):
        from .strategies import history_requirement, load_strategy, strategy_universe
        index = bisect.bisect_right(self.dates, context.date) - 1
        if index < 0:
            return TargetPortfolio(rebalance=False)
        segment = self.segments[index]
        changed = index != self.current
        definition_changed = self.config != segment["strategy"]
        if changed:
            if definition_changed:
                self.config = segment["strategy"]
                self.strategy = load_strategy(self.config)
            self.current = index
        ids = tuple(sid for sid in context.securities if sid in strategy_universe(self.config))
        window = history_requirement(self.config)
        history = {sid: context._history[sid] if window is None else context._history[sid][-window:] for sid in ids}
        # A new Python model must see actual inherited positions even when its
        # newly declared target universe differs. History/targets stay bounded
        # by that model's own declaration; account balances never reset here.
        positions = dict(context.positions) if self.config.get("kind") == "python" else {sid: quantity for sid, quantity in context.positions.items() if sid in ids}
        child = Context(context.date, context.cash, context.equity,
            MappingProxyType(positions), ids,
            MappingProxyType(history), context.decision_time)
        warmup = self.config.get("warmup", 0) if self.config.get("kind") == "python" else 0
        ready = all(len(history[sid]) >= warmup for sid in ids)
        if changed and definition_changed and self.config.get("kind") == "buy_hold":
            target = TargetPortfolio({sid: value for sid, value in self.config["weights"].items() if sid in ids},
                [sid for sid in self.config.get("priority", ()) if sid in ids])
        else:
            target = checked_target(self.strategy.on_close(child)) if ready else TargetPortfolio(rebalance=False)
        if set(target.weights) - set(ids):
            raise ResearchBlocked("model_schedule_universe", "模型输出超出本段预登记股票池。")
        self.last_decision = {"segment_index": index, "decision_from": segment["decision_from"],
            "selected_through": segment["selected_through"], "model_changed": changed and definition_changed,
            "instance_action": "created" if changed and definition_changed else "retained",
            "instance_policy": "same_definition_carries_state_changed_definition_starts_new_instance_account_continues",
            "warmup_ready": ready, "reason": None if ready else "declared_warmup_incomplete"}
        return target
