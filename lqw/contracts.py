"""Auditable strategy contract. These objects are an API, not a security sandbox."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from types import MappingProxyType
from typing import Mapping, Protocol, Sequence


class ResearchBlocked(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def decimal(value, name="value") -> Decimal:
    if isinstance(value, bool):
        raise ResearchBlocked("invalid_number", f"{name} 不能是布尔值")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ResearchBlocked("invalid_number", f"{name} 必须是有限十进制数") from None
    if not result.is_finite():
        raise ResearchBlocked("invalid_number", f"{name} 必须是有限十进制数")
    return result


def money(value) -> Decimal:
    try:
        return decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise ResearchBlocked("money_precision", "金额超出已冻结的十进制精度") from None


def integer(value, name: str, minimum=0) -> int:
    number = decimal(value, name)
    if number != number.to_integral_value() or number < minimum:
        raise ResearchBlocked("invalid_integer", f"{name} 必须是大于等于 {minimum} 的整数")
    return int(number)


def iso_date(value, name="date") -> str:
    try:
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError()
    except (TypeError, ValueError):
        raise ResearchBlocked("invalid_date", f"{name} 必须使用 YYYY-MM-DD") from None
    return value


def decision_clock(value="21:30") -> tuple[int, int]:
    """The T-day decision is after market close, before the next open."""
    try:
        if not isinstance(value, str) or len(value) != 5:
            raise ValueError()
        parsed = time.fromisoformat(value)
        if parsed.strftime("%H:%M") != value or parsed < time(15, 0):
            raise ValueError()
    except (ValueError, TypeError):
        raise ResearchBlocked("decision_time", "收盘决策时间须为上海时区 15:00 至 23:59 的 HH:MM，默认 21:30。") from None
    return parsed.hour, parsed.minute


@dataclass(frozen=True)
class FactorValue:
    value: Decimal | None
    valid: bool
    reason: str | None = None

    def __post_init__(self):
        if not isinstance(self.valid, bool):
            raise ResearchBlocked("factor_validity", "因子有效性必须是布尔值")
        if self.valid and self.value is None:
            raise ResearchBlocked("factor_value", "有效因子必须有数值")
        if not self.valid and not self.reason:
            raise ResearchBlocked("factor_reason", "无效因子必须解释不可计算原因")
        if self.value is not None:
            object.__setattr__(self, "value", decimal(self.value, "factor"))


FactorValues = Mapping[str, FactorValue]


@dataclass(frozen=True)
class TargetPortfolio:
    weights: Mapping[str, Decimal] = field(default_factory=dict)
    priority: Sequence[str] = field(default_factory=tuple)
    rebalance: bool = True

    def __post_init__(self):
        if not isinstance(self.rebalance, bool) or not isinstance(self.weights, Mapping):
            raise ResearchBlocked("invalid_target", "目标权重必须是映射，rebalance 必须是布尔值")
        if isinstance(self.priority, (str, bytes)) or not isinstance(self.priority, Sequence):
            raise ResearchBlocked("invalid_priority", "优先级必须是证券身份列表，不能是字符串")
        if any(not isinstance(key, str) or not key for key in self.weights):
            raise ResearchBlocked("invalid_target", "目标证券必须使用非空稳定身份字符串，不能自行转换其他类型。")
        values = {k: decimal(v, "weight") for k, v in self.weights.items()}
        if any(v < 0 for v in values.values()) or sum(values.values()) > 1:
            raise ResearchBlocked("invalid_weights", "只支持非负权重，权重和不得超过 1")
        priority = tuple(self.priority)
        if any(not isinstance(key, str) for key in priority) or len(priority) != len(set(priority)) or set(priority) - set(values):
            raise ResearchBlocked("invalid_priority", "优先级必须是目标证券中不重复的稳定身份")
        object.__setattr__(self, "weights", MappingProxyType(values))
        object.__setattr__(self, "priority", priority)


def checked_target(value) -> TargetPortfolio:
    if isinstance(value, TargetPortfolio):
        return value
    if isinstance(value, dict) and not (set(value) - {"weights", "priority", "rebalance"}):
        if "weights" in value or value.get("rebalance") is False:
            return TargetPortfolio(value.get("weights", {}), value.get("priority", ()), value.get("rebalance", True))
    raise ResearchBlocked("strategy_return", "策略必须返回 TargetPortfolio 或明确包含 weights 的目标对象；未知字段不能默认为清仓")


@dataclass(frozen=True)
class Context:
    date: str
    cash: Decimal
    equity: Decimal
    positions: Mapping[str, int]
    securities: tuple[str, ...]
    # The engine constructs this from already published rows only. No snapshot pointer.
    _history: Mapping[str, tuple[Mapping, ...]] = field(repr=False)
    decision_time: str = "21:30"

    def history(self, security_id: str, count: int | None = None) -> tuple[Mapping, ...]:
        if security_id not in self.securities:
            raise ResearchBlocked("unknown_security", "证券不在当前已上市股票池")
        rows = self._history.get(security_id, ())
        if count is None:
            return rows
        count = integer(count, "history count", 1)
        return rows[-count:]


class Factor(Protocol):
    def compute(self, context: Context, securities: Sequence[str]) -> FactorValues: ...


class Strategy(Protocol):
    def on_close(self, context: Context) -> TargetPortfolio: ...
