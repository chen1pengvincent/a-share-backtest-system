"""Explicit macro strategy/exposure tables. No classifier and no future endpoint access."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import hashlib
import json
from types import MappingProxyType

from .contracts import Context, ResearchBlocked, TargetPortfolio, checked_target, decimal
from .macro import MacroError, regimes_visible_at, validate_macro
from .strategies import history_requirement, load_strategy, strategy_universe


GROUPS = (("baseline", "基础策略"), ("factor_switch", "仅切换因子"),
          ("exposure_only", "仅调整仓位"), ("both", "切换因子并调整仓位"))


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def validate_policy(macro_version, policy):
    try:
        version = validate_macro(macro_version)
    except MacroError as exc:
        raise ResearchBlocked("macro_version", str(exc)) from None
    if version["label_kind"] == "retrospective":
        raise ResearchBlocked("retrospective_macro", "事后周期只能用于历史描述，不能作为当时可知信号做四组账户研究")
    required = {"selection", "no_visible_regime", "strategy_by_label", "exposure_by_label"}
    optional = {"strategy_clock"}
    if not isinstance(policy, dict) or required - policy.keys() or set(policy) - required - optional:
        raise ResearchBlocked("macro_policy", "宏观覆层必须明确 selection/no_visible_regime/strategy_by_label/exposure_by_label")
    if policy["selection"] != "latest_visible_start":
        raise ResearchBlocked("macro_selection", "首版仅支持最新可见起点取代此前状态的显式选择")
    if policy["no_visible_regime"] not in {"base", "cash", "block"}:
        raise ResearchBlocked("macro_fallback", "无已知周期时必须明确使用基础策略、现金或阻断")
    if policy.get("strategy_clock", "all_variants_each_close") != "all_variants_each_close":
        raise ResearchBlocked("macro_strategy_clock", "所有会用到的策略变体按共同收盘时钟推进")
    labels = {row["label"] for row in version["regimes"]}
    if not isinstance(policy["strategy_by_label"], dict) or set(policy["strategy_by_label"]) != labels:
        raise ResearchBlocked("macro_strategy_table", "每个周期标签必须有且仅有一个明确策略规格")
    if not isinstance(policy["exposure_by_label"], dict) or set(policy["exposure_by_label"]) != labels:
        raise ResearchBlocked("macro_exposure_table", "每个周期标签必须有且仅有一个明确仓位系数")
    for config in policy["strategy_by_label"].values():
        if not isinstance(config, dict) or config.get("kind") == "macro_overlay":
            raise ResearchBlocked("nested_macro", "不支持递归宏观覆层")
    frozen = deepcopy(policy)
    frozen["strategy_clock"] = "all_variants_each_close"
    for label, value in policy["exposure_by_label"].items():
        scale = decimal(value, "macro exposure")
        if not Decimal(0) <= scale <= 1:
            raise ResearchBlocked("macro_exposure", "仓位系数必须在 0 至 1 之间，首版不使用杠杆")
        frozen["exposure_by_label"][label] = str(scale)
    return version, frozen


def visible_regime(macro_version, day, decision_time="21:30"):
    """Consume only the public as-of view. Do not inspect raw stored end_at."""
    from .contracts import decision_clock
    decision_clock(decision_time)
    at = day + "T" + decision_time + ":00+08:00"
    now = datetime.fromisoformat(at)
    try:
        visible = regimes_visible_at(macro_version, at, for_signal=True)
    except MacroError as exc:
        raise ResearchBlocked("macro_visibility", str(exc)) from None
    active = [row for row in visible if not row.get("end_at") or datetime.fromisoformat(row["end_at"].replace("Z", "+00:00")) > now]
    if not active:
        return None
    ordered = sorted(active, key=lambda row: datetime.fromisoformat(row["start_at"].replace("Z", "+00:00")))
    latest = datetime.fromisoformat(ordered[-1]["start_at"].replace("Z", "+00:00"))
    if sum(datetime.fromisoformat(row["start_at"].replace("Z", "+00:00")) == latest for row in ordered) != 1:
        raise ResearchBlocked("macro_conflicting_regimes", "同时存在起点相同的多个可见周期，不能擅自选一个")
    return ordered[-1]


class MacroOverlay:
    def __init__(self, config):
        self.version, self.policy = validate_policy(config.get("macro_version"), config.get("policy"))
        self.mode = config.get("mode")
        if self.mode not in {"factor_switch", "exposure_only", "both"}:
            raise ResearchBlocked("macro_mode", "宏观模式必须是因子切换、仓位缩放或两者同时")
        base = config.get("base_strategy")
        if not isinstance(base, dict) or base.get("kind") == "macro_overlay":
            raise ResearchBlocked("macro_base", "必须明确非递归基础策略")
        self.configs = {"__base__": base}
        if self.mode != "exposure_only":
            self.configs.update(self.policy["strategy_by_label"])
        if "__base__" in self.policy["strategy_by_label"]:
            raise ResearchBlocked("reserved_macro_label", "周期标签 __base__ 为保留字")
        self.strategies = {key: load_strategy(child) for key, child in self.configs.items()}
        self.last_targets = {}
        for key, child in self.configs.items():
            if child.get("kind", "buy_hold") == "buy_hold":
                self.last_targets[key] = TargetPortfolio(child["weights"], child.get("priority", ()))
        self.last_selection = None
        self.last_decision = {}

    def on_close(self, context):
        decisions = {}
        for key, strategy in self.strategies.items():
            config = self.configs[key]
            ids = tuple(sid for sid in context.securities if sid in strategy_universe(config))
            window = history_requirement(config)
            history = {sid: context._history[sid] if window is None else context._history[sid][-window:] for sid in ids}
            child_context = Context(context.date, context.cash, context.equity, MappingProxyType({sid: quantity for sid, quantity in context.positions.items() if sid in ids}), ids,
                                    MappingProxyType(history), context.decision_time)
            warmup = config.get("warmup", 0) if config.get("kind") == "python" else 0
            ready = bool(ids) and all(len(child_context.history(sid)) >= warmup for sid in ids)
            target = strategy.on_close(child_context) if ready else TargetPortfolio(rebalance=False)
            target = checked_target(target)
            if set(target.weights) - set(ids):
                raise ResearchBlocked("macro_strategy_universe", "宏观变体不能使用其声明股票池以外的证券")
            decisions[key] = target
            if target.rebalance:
                self.last_targets[key] = target

        regime = visible_regime(self.version, context.date, context.decision_time)
        if regime is None:
            fallback = self.policy["no_visible_regime"]
            if fallback == "block":
                raise ResearchBlocked("macro_unknown_state", "当前没有已知宏观周期，已按规格阻断")
            selected, scale = "__base__", Decimal(0 if fallback == "cash" else 1)
        else:
            selected = regime["label"] if self.mode in {"factor_switch", "both"} else "__base__"
            scale = decimal(self.policy["exposure_by_label"][regime["label"]]) if self.mode in {"exposure_only", "both"} else Decimal(1)
        selection = (regime["id"] if regime else None, selected, scale)
        changed = selection != self.last_selection
        self.last_selection = selection
        self.last_decision = {"regime_id": regime["id"] if regime else None, "label": regime["label"] if regime else None,
                              "mode": self.mode, "selected_strategy": selected, "exposure_scale": str(scale),
                              "selection": self.policy["selection"], "fallback": self.policy["no_visible_regime"] if regime is None else None,
                              "regime_changed": changed, "knowledge_time": context.date + "T" + context.decision_time + ":00+08:00"}
        target = decisions[selected]
        if not target.rebalance and not changed:
            return TargetPortfolio(rebalance=False)
        if not target.rebalance:
            target = self.last_targets.get(selected)
            if target is None:
                if scale == 0:
                    return TargetPortfolio()
                if not context.positions:
                    self.last_decision["reason"] = "selected_strategy_has_no_target_yet"
                    return TargetPortfolio(rebalance=False)
                raise ResearchBlocked("macro_target_unavailable", "切换周期时缺少该策略已经给出的未缩放目标，不能猜测仓位")
        weights = {sid: value * scale for sid, value in target.weights.items() if sid in context.securities}
        priority = [sid for sid in target.priority if sid in weights]
        return TargetPortfolio(weights, priority)


def run_macro_comparison(spec: dict, snapshot, macro_version: dict, policy: dict, *, detail_sink_factory=None) -> dict:
    """Four actual accounts on one frozen input, with per-cycle P&L decomposition."""
    from .engine import make_view, run_backtest
    view = make_view(snapshot)
    version, frozen = validate_policy(macro_version, policy)
    if not isinstance(spec, dict) or not isinstance(spec.get("strategy"), dict) or spec["strategy"].get("kind") == "macro_overlay":
        raise ResearchBlocked("macro_base", "四组比较须提供一个非递归基础策略")
    runs = {}
    for key, _ in GROUPS:
        current = deepcopy(spec)
        if key != "baseline":
            current["strategy"] = {"kind": "macro_overlay", "mode": key, "base_strategy": deepcopy(spec["strategy"]),
                                   "macro_version": version, "policy": frozen}
        runs[key] = run_backtest(current, view, detail_sink=detail_sink_factory(key) if detail_sink_factory else None)
    dates = [row["date"] for row in runs["baseline"]["equity_curve"]]
    states = {day: visible_regime(version, day, spec.get("decision_time", "21:30")) for day in dates}
    initial = decimal(runs["baseline"]["assumptions"]["initial_cash"])
    contribution, summary = {}, []
    for key, label in GROUPS:
        run = runs[key]
        if [row["date"] for row in run["equity_curve"]] != dates:
            raise ResearchBlocked("macro_common_dates", "四组账户日期不一致")
        by_cycle = {}
        previous = initial
        for index, row in enumerate(run["equity_curve"]):
            # Today's opening order was chosen at yesterday's close.
            state = states[dates[index - 1]] if index else None
            cycle_id = state["id"] if state else "__no_visible_regime__"
            item = by_cycle.setdefault(cycle_id, {"regime_id": state["id"] if state else None, "label": state["label"] if state else "未有已知周期",
                                                   "trading_days": 0, "pnl": Decimal(0), "first_date": row["date"], "last_date": row["date"]})
            equity = decimal(row["equity"])
            item["pnl"] += equity - previous
            item["trading_days"] += 1
            item["last_date"] = row["date"]
            previous = equity
        contribution[key] = [{**item, "pnl": str(item["pnl"]), "contribution_to_initial_equity": float(item["pnl"] / initial)} for item in by_cycle.values()]
        summary.append({"group": key, "label": label, "metrics": run["metrics"], "fills": run["detail_counts"]["fills"] if "detail_counts" in run else len(run["fills"]),
                        "incremental_total_return": run["metrics"]["total_return"] - runs["baseline"]["metrics"]["total_return"]})
    # A state first learned at the last close has no following account day here.
    distinct = {states[day]["id"] for day in dates[:-1] if states[day]}
    return {"status": "completed", "kind": "macro_comparison", "evidence": view.evidence,
            "macro_version_id": version["id"], "macro_label_kind": version["label_kind"],
            "policy": frozen, "policy_sha256": _digest(frozen), "base_spec_sha256": _digest(spec),
            "runs": runs, "summary": summary, "cycle_contributions": contribution,
            "observed_cycle_count": len(distinct), "statistical_independence_verified": False,
            "warnings": ["此处比较明确提供的周期标签与策略/仓位表，不包含周期识别算法。",
                         "按上一交易日可见周期分组日权益变化，归因不是宏观政策的因果证明。",
                         "周期数量与交易日数量不同；没有宣称各周期在统计上相互独立。",
                         "四组收益比较不自动产生显著性结论，正式检验另需冻结研究家族和确认数据。"]}
