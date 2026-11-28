"""Explicit effective-date rules; no claim that mock rules describe a real exchange."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP

from .contracts import ResearchBlocked, decimal, integer, iso_date, money
from .state_admission import checked_rule_fields


@dataclass(frozen=True)
class TradingRule:
    identity: str
    buy_min: int
    buy_step: int
    sell_step: int
    stamp_tax_sell: Decimal
    transfer_fee: Decimal
    t_plus: int
    price_tick: Decimal
    sell_odd_lot: bool
    max_order_quantity: int | None = None
    transfer_basis: str = 'notional'
    transfer_minimum: Decimal = Decimal('0')
    face_value: Decimal | None = None
    sell_min: int | None = None
    buy_admission: str | None = None
    daily_buy_limit: int | None = None
    daily_buy_limit_source_refs: tuple = ()

    def buy_quantity(self, maximum: int) -> int:
        return 0 if maximum < self.buy_min else self.buy_min + (maximum - self.buy_min) // self.buy_step * self.buy_step

    def valid_quantity(self, side: str, quantity: int, holding: int) -> bool:
        if side == "buy":
            return quantity >= self.buy_min and (quantity - self.buy_min) % self.buy_step == 0
        minimum = self.sell_min if self.sell_min is not None else self.sell_step
        return quantity > 0 and ((quantity >= minimum and (quantity - minimum) % self.sell_step == 0)
                                 or (self.sell_odd_lot and quantity == holding))

    def sell_quantity(self, desired: int, holding: int) -> int:
        if desired == holding and self.sell_odd_lot:
            return desired
        minimum = self.sell_min if self.sell_min is not None else self.sell_step
        return 0 if desired < minimum else minimum + (desired - minimum) // self.sell_step * self.sell_step

    def split_sell(self, desired: int, holding: int) -> list[int]:
        """Partition one legal exit target without dropping any remaining shares."""
        if desired > holding or not self.valid_quantity("sell", desired, holding):
            raise ResearchBlocked("sell_quantity", "卖出目标超过持仓或不符合合法股数单位。")
        result = []
        remaining, held = desired, holding
        while remaining:
            cap = min(remaining, self.max_order_quantity or remaining)
            amount = self.sell_quantity(cap, held)
            tail = remaining - amount
            if tail and not self.valid_quantity("sell", tail, held - amount):
                minimum = self.sell_min if self.sell_min is not None else self.sell_step
                if tail < minimum:
                    amount -= ((minimum - tail + self.sell_step - 1) // self.sell_step) * self.sell_step
            if amount <= 0 or not self.valid_quantity("sell", amount, held):
                raise ResearchBlocked("sell_quantity", "单笔上限与股数单位不能组成完整退出目标。")
            result.append(amount)
            remaining -= amount
            held -= amount
        return result

    def price(self, value: Decimal) -> Decimal:
        return (value / self.price_tick).quantize(Decimal(1), rounding=ROUND_HALF_UP) * self.price_tick

    def costs(self, side: str, notional: Decimal, commission: Decimal, minimum: Decimal, *, quantity: int | None = None) -> dict:
        basis = notional
        if self.transfer_basis == 'share_face_value':
            if quantity is None or self.face_value is None:
                raise ResearchBlocked('transfer_basis', '按面额计算过户费缺少实际股数或每股面额。')
            basis = integer(quantity, 'quantity', 1) * self.face_value
        return {
            "commission": money(max(notional * commission, minimum)),
            "transfer_fee": money(max(basis * self.transfer_fee, self.transfer_minimum)),
            "stamp_tax": money(notional * self.stamp_tax_sell) if side == "sell" else Decimal("0.00"),
        }


class RuleBook:
    def __init__(self, rows: list[dict], evidence: str):
        self.rows = []
        if not rows:
            raise ResearchBlocked("missing_rules", "缺少显式历史制度")
        for i, row in enumerate(rows):
            required = {"effective_from", "board", "buy_min", "buy_step", "sell_step", "stamp_tax_sell", "transfer_fee", "t_plus"}
            if required - row.keys():
                raise ResearchBlocked("incomplete_rules", f"历史制度缺少字段：{sorted(required - row.keys())}")
            start = iso_date(row["effective_from"])
            end = iso_date(row["effective_to"]) if row.get("effective_to") else "9999-12-31"
            if end < start:
                raise ResearchBlocked("rule_dates", "制度结束日期早于开始日期")
            if evidence != "synthetic" and any(k not in row for k in ("price_tick", "sell_odd_lot", "source", "state")):
                raise ResearchBlocked("unverified_rules", "真实制度需提供价格单位、零股规则、状态及来源")
            if evidence != "synthetic":
                refs = row.get("source_refs")
                if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref for ref in refs):
                    raise ResearchBlocked("rule_source_evidence", "真实制度必须关联已核验的证据来源。")
            if evidence not in {"synthetic", "research_model"} or row.get("known_at") is not None:
                try:
                    published = datetime.fromisoformat(row["known_at"].replace("Z", "+00:00"))
                    if published.tzinfo is None:
                        raise ValueError
                except (KeyError, AttributeError, TypeError, ValueError):
                    raise ResearchBlocked("rule_publication", "真实制度必须提供带时区的公开时间。") from None
                if published > datetime.combine(datetime.fromisoformat(start).date(), time(9, 30), timezone(timedelta(hours=8))):
                    raise ResearchBlocked("late_rule_publication", "制度生效开盘时尚未公开，不能用于历史执行。")
            stamp, transfer = decimal(row["stamp_tax_sell"]), decimal(row["transfer_fee"])
            tick = decimal(row.get("price_tick", "0.01"))
            if min(stamp, transfer) < 0 or max(stamp, transfer) > 1 or tick <= 0:
                raise ResearchBlocked("rule_values", "税费或价格单位不合法")
            if not isinstance(row.get("sell_odd_lot", True), bool):
                raise ResearchBlocked("rule_values", "零股规则必须显式为布尔值")
            basis = row.get('transfer_basis', 'notional')
            transfer_minimum = decimal(row.get('transfer_minimum', '0'))
            face_value = decimal(row['face_value']) if row.get('face_value') is not None else None
            if basis not in {'notional', 'share_face_value'} or transfer_minimum < 0 or (basis == 'share_face_value' and (face_value is None or face_value <= 0)):
                raise ResearchBlocked('transfer_basis', '过户费的计价基础、最低金额或每股面额没有明确登记。')
            admission, daily_limit, daily_limit_refs = checked_rule_fields(row)
            rule = TradingRule(str(row.get("id", f"rule-{i}")), integer(row["buy_min"], "buy_min", 1),
                               integer(row["buy_step"], "buy_step", 1), integer(row["sell_step"], "sell_step", 1),
                               stamp, transfer, integer(row["t_plus"], "t_plus"), tick, row.get("sell_odd_lot", True),
                               integer(row["max_order_quantity"], "max_order_quantity", 1) if row.get("max_order_quantity") is not None else None,
                               basis, transfer_minimum, face_value,
                               integer(row.get("sell_min", row["sell_step"]), "sell_min", 1),
                               admission, daily_limit, daily_limit_refs)
            self.rows.append((start, end, row["board"], row.get("state", "*"), rule))

    def at(self, day: str, board: str, state: str = "normal") -> TradingRule:
        matching = [r for r in self.rows if r[0] <= day <= r[1] and r[2] == board and r[3] in ("*", state)]
        exact = [r for r in matching if r[3] == state]
        matching = exact or matching
        if len(matching) != 1:
            raise ResearchBlocked("ambiguous_rules", f"{day} {board}/{state} 制度缺失或重叠")
        return matching[0][4]
