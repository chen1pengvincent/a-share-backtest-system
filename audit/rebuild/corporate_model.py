"""Company-action terms for two explicit backtest profiles.

``jq`` follows the observed JoinQuant simulator: fixed 20% dividend deduction,
cash and bonus shares available on the ex-date. ``none`` preserves the original
gross-dividend research specification and uses supplied payment/listing dates.
Neither profile implements the personal tax calculation charged on an actual sale.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from lqw.store import digest
from lqw.v04_price_limits import price_band


def profile(name):
    if name == "jq":
        return {"name": "joinquant_fixed20", "tax_rate": Decimal("0.20"), "ex_date_available": True}
    if name == "none":
        return {"name": "legacy_research_gross", "tax_rate": Decimal("0"), "ex_date_available": False}
    raise ValueError(f"未支持的公司行为模式: {name!r}；可选 jq 或 none")


def event_date(value, field, event_id, *, required=False):
    if value in (None, ""):
        if required:
            raise ValueError(f"公司行为 {event_id} 缺少 {field}")
        return None
    value = str(value)
    if len(value) == 8 and value.isdigit():
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError(value)
    except ValueError as error:
        raise ValueError(f"公司行为 {event_id} 的 {field} 日期无效: {value}") from error
    return value


def distribution(event, ordinal):
    event_id = event["event_id"]
    amounts = {}
    for source, target in (("cash_gross_per_share", "cash"), ("bonus_ratio", "bonus")):
        if event.get(source) in (None, ""):
            raise ValueError(f"公司行为 {event_id} 缺少明确的 {source}；未知值不能当作0")
        try:
            value = Decimal(str(event[source]))
            if not value.is_finite() or value < 0:
                raise ValueError(value)
        except (ValueError, ArithmeticError) as error:
            raise ValueError(f"公司行为 {event_id} 的 {source} 金额/比例无效") from error
        amounts[target] = value
    # 回购股份不参与分配时，股东实收现金与除息报价扣减额不同。
    # 缺少可选字段沿用普通分红约定；明确的空值不能据此补成现金实收。
    try:
        price_cash = Decimal(str(event.get("price_cash_per_share", amounts["cash"])))
        if not price_cash.is_finite() or price_cash < 0:
            raise ValueError(price_cash)
    except (ValueError, ArithmeticError) as error:
        raise ValueError(f"公司行为 {event_id} 的 price_cash_per_share 金额无效") from error
    # 普通股东的实收送转比例与差异化分派的除权报价比例是两件事。
    # 未提供后者时保持旧行为；提供后只能调整价格，不能改变账户股数。
    supplied_price_ratio = event.get("price_share_change_ratio")
    try:
        price_change = amounts["bonus"] if supplied_price_ratio in (None, "") else Decimal(str(supplied_price_ratio))
        if not price_change.is_finite() or price_change < 0:
            raise ValueError(price_change)
    except (ValueError, ArithmeticError) as error:
        raise ValueError(f"公司行为 {event_id} 的 price_share_change_ratio 比例无效") from error
    if event.get("fractional_allocation") is not None and not amounts["bonus"]:
        raise ValueError(f"公司行为 {event_id} 没有送转，却附带零碎股分配记录")
    # 重整可能只调整报价，新增股份由投资人或债权人取得。
    if not any(amounts.values()) and not price_change and not price_cash:
        return None
    ex = event_date(event.get("ex_date"), "ex_date", event_id, required=True)
    record = event_date(event.get("record_date"), "record_date", event_id, required=True)
    pay = event_date(event.get("pay_date"), "pay_date", event_id)
    announced = event_date(event.get("announcement_date"), "announcement_date", event_id)
    implementation = next((event.get(key) for key in (
        "implementation_announcement_date", "implementation_pub_date", "imp_ann_date") if event.get(key)), None)
    implementation = event_date(implementation, "implementation_announcement_date", event_id)
    if implementation and implementation > ex:
        raise ValueError(f"公司行为 {event_id} 的实施公告日晚于除权日；后补条款不能倒用于除权日")
    retained = Decimal(str(event.get("retained_ratio", "1")))
    if retained != 1:
        raise ValueError(f"公司行为 {event_id} 不是已支持的保留原股分配；不能忽略 retained_ratio")
    supplied_share_dates = {event_date(event.get(key), key, event_id)
                            for key in ("share_available_date", "sellable_date", "div_listdate") if event.get(key)}
    if len(supplied_share_dates) > 1:
        raise ValueError(f"公司行为 {event_id} 的股份可卖日期互相冲突")
    share_date = next(iter(supplied_share_dates), None)
    if record >= ex:
        raise ValueError(f"公司行为 {event_id} 的登记日必须早于除权日")
    if pay and amounts["cash"] and pay < ex:
        raise ValueError(f"公司行为 {event_id} 的付现日早于除权日")
    if share_date and amounts["bonus"] and share_date < ex:
        raise ValueError(f"公司行为 {event_id} 的股份可卖日早于除权日")
    revision_terms = {"event_id": event_id, "security_id": event["security_id"], "record_date": record,
                      "ex_date": ex, "cash": str(amounts["cash"]), "bonus": str(amounts["bonus"]),
                      "retained": str(retained), "pay_date": pay, "share_available_date": share_date}
    if price_change != amounts["bonus"]:
        revision_terms["price_share_change_ratio"] = str(price_change)
    if price_cash != amounts["cash"]:
        revision_terms["price_cash_per_share"] = str(price_cash)
    revision = event.get("revision_id") or "rebuild-ca-revision-" + digest(revision_terms)
    return {"event_id": event_id, "ordinal": ordinal, "security_id": event["security_id"],
            "ex_date": ex, "record_date": record, "pay_date": pay or ex,
            "announcement_date": announced, "implementation_announcement_date": implementation,
            "revision_id": revision, "retained_ratio": retained, "price_share_change": price_change,
            "price_cash": price_cash,
            "pay_date_source": "declared" if pay else "legacy_ex_date",
            "share_available_date": share_date, "kind": event.get("kind"),
            "source": event.get("fill_source") or event.get("source") or "dataset_corporate",
            "source_refs": event.get("source_refs") or [event_id],
            **({"fractional_allocation": event["fractional_allocation"]}
               if event.get("fractional_allocation") is not None else {}),
            **amounts}


def simulated_distribution_allocation(event, lots, account_id, policy):
    """Round once per shareholder account, then allocate by largest remainder."""
    if policy not in {"require_evidence", "account_nearest"}:
        raise ValueError("未知送转零碎股模拟规则")
    if event.get("fractional_allocation") is not None or policy == "require_evidence" or not lots:
        return event.get("fractional_allocation")
    raw = {lot["lot_id"]: Decimal(lot["quantity"]) * event["bonus"] for lot in lots}
    if all(value == value.to_integral_value() for value in raw.values()):
        return None
    total = int(sum(raw.values()).to_integral_value(rounding="ROUND_HALF_UP"))
    allocation = {key: int(value.to_integral_value(rounding="ROUND_FLOOR")) for key, value in raw.items()}
    order = sorted(raw, key=lambda key: (-(raw[key] - allocation[key]), key))
    for key in order[:total - sum(allocation.values())]:
        allocation[key] += 1
    return {"method": "explicit_account_allocation", "account_id": account_id,
            "record_quantity": sum(lot["quantity"] for lot in lots), "additional_shares": total,
            "lot_allocations": allocation, "source_refs": ["simulation:account-nearest-largest-remainder-v1"],
            "evidence_kind": "simulation_assumption"}


def distribution_allocation(event, lots, account_id):
    """Return exact bonus shares per lot, blocking unknown account fractions.

    Broker lots are accounting partitions, not separate shareholders. Per-lot
    truncation can therefore lose a whole share at account level. Fractions
    require an explicit, account-bound allocation record; the issuer's rounding
    policy alone cannot tell us which account receives the extra share.
    """
    if not lots:
        return []
    identity = event["event_id"]
    raw = [Decimal(lot["quantity"]) * event["bonus"] for lot in lots]
    supplied = event.get("fractional_allocation")
    if supplied is None:
        if any(value != value.to_integral_value() for value in raw):
            raise ValueError(f"送转 {identity} 产生零碎股，缺少本账户实际分配记录；不得逐批次直接取整")
        return [{"lot_id": lot["lot_id"], "bonus_quantity": int(value)}
                for lot, value in zip(lots, raw)]
    needed = {"method", "account_id", "record_quantity", "additional_shares",
              "lot_allocations", "source_refs", "evidence_kind"}
    if not isinstance(supplied, dict) or set(supplied) != needed:
        raise ValueError("送转零碎股记录必须完整绑定账户、登记数量、各批次数量和证据来源")
    if supplied["method"] != "explicit_account_allocation":
        raise ValueError("送转零碎股只能使用本账户明确分配记录")
    if supplied["account_id"] != account_id:
        raise ValueError("送转零碎股记录属于另一个账户")
    if supplied["evidence_kind"] not in {"actual_account_record", "simulation_assumption"}:
        raise ValueError("送转零碎股必须标明实际账户记录或明确的模拟假设")
    references = supplied["source_refs"]
    if not isinstance(references, list) or not references or any(not isinstance(ref, str) or not ref for ref in references):
        raise ValueError("送转零碎股记录缺少证据来源")
    total = sum(lot["quantity"] for lot in lots)
    if type(supplied["record_quantity"]) is not int or supplied["record_quantity"] != total:
        raise ValueError("送转零碎股记录与登记日账户总持股不一致")
    if type(supplied["additional_shares"]) is not int or supplied["additional_shares"] < 0:
        raise ValueError("送转零碎股的新增总股数必须是非负整数")
    by_lot = supplied["lot_allocations"]
    if not isinstance(by_lot, dict) or set(by_lot) != {lot["lot_id"] for lot in lots}:
        raise ValueError("送转零碎股记录必须覆盖且只覆盖登记日的持仓批次")
    if any(type(value) is not int or value < 0 for value in by_lot.values()):
        raise ValueError("送转各批次新增股数必须是非负整数")
    if sum(by_lot.values()) != supplied["additional_shares"]:
        raise ValueError("送转各批次新增股数之和不等于账户分配记录")
    expected = Decimal(total) * event["bonus"]
    allocated = Decimal(supplied["additional_shares"])
    if (allocated < expected.to_integral_value(rounding="ROUND_FLOOR")
            or allocated > expected.to_integral_value(rounding="ROUND_CEILING")):
        raise ValueError("账户实际送转数量与发行人比例的总权益不一致")
    if all(value == value.to_integral_value() for value in raw):
        if any(by_lot[lot["lot_id"]] != int(value) for lot, value in zip(lots, raw)):
            raise ValueError("整数送转不得用账户分配记录改变确定的新增股数")
    return [{"lot_id": lot["lot_id"], "bonus_quantity": by_lot[lot["lot_id"]]} for lot in lots]


def action_terms(event):
    """The exact economics consumed by the existing order-revision function."""
    return {"event_id": event["event_id"], "revision_id": event["revision_id"],
            "security_id": event["security_id"],
            **({"kind": "share_transfer", "entitlement_date": event["entitlement_date"]}
               if event.get("kind") == "share_transfer" else {"ex_date": event["ex_date"]}),
            "retained_ratio": str(event["retained_ratio"]), "bonus_ratio": str(event["bonus"]),
            "price_share_change_ratio": str(event["price_share_change"]),
            "cash_gross_per_share": str(event["cash"]), "source_refs": event["source_refs"],
            **({"price_cash_per_share": str(event["price_cash"])} if event["price_cash"] != event["cash"] else {})}


def frozen_terms(events, close, rule, limits):
    """Convert T's close to E's units; only the caller's T-visible events enter."""
    reference, quantity_factor = Decimal(close), Decimal(1)
    for event in sorted(events, key=lambda item: item["event_id"]):
        quantity_current = event["retained_ratio"] + event["bonus"]
        price_current = event["retained_ratio"] + event["price_share_change"]
        if price_current <= 0:
            raise ValueError("公司行为的除权价格因子必须为正数")
        reference = (reference - event["price_cash"]) / price_current
        quantity_factor *= quantity_current
    reference = rule.price(reference)
    if reference <= 0:
        raise ValueError("公司行为产生非正的除权参考价")
    upper, lower = price_band(reference, tick=rule.price_tick, up_ratio=limits["up_ratio"],
                              down_ratio=limits["down_ratio"], low_price_policy=limits.get("low_price_policy"))
    return {"reference_price": str(reference), "upper_price": str(upper), "lower_price": str(lower),
            "corporate_quantity_factor": str(quantity_factor), "corporate_price_basis": "execution_date_units",
            "corporate_action_revisions": [event["revision_id"] for event in events],
            "corporate_event_inputs": [{"event_id": event["event_id"], "revision_id": event["revision_id"],
                "bonus_ratio": str(event["bonus"]), "price_share_change_ratio": str(event["price_share_change"]),
                **({"price_cash_per_share": str(event["price_cash"])} if event["price_cash"] != event["cash"] else {}),
                "implementation_announcement_date": event["implementation_announcement_date"],
                "source_refs": event["source_refs"]} for event in events]}


def settlement_terms(event, name, calendar, index_of):
    if event.get("kind") == "share_transfer":
        return {"profile": "issuer_exempt_share_transfer", "pay_date": None,
                "pay_date_source": "no_cash", "sellable_date": event["share_available_date"],
                "sellable_date_source": "issuer_declared", "event_kind": "share_transfer",
                "entitlement_date": event["entitlement_date"]}
    selected = profile(name)
    if selected["ex_date_available"]:
        return {"profile": selected["name"], "pay_date": event["ex_date"],
                "pay_date_source": "joinquant_ex_date", "sellable_date": event["ex_date"],
                "sellable_date_source": "joinquant_ex_date"}
    share_date = event.get("share_available_date")
    source = "declared" if share_date else "legacy_next_session"
    if not share_date and event["bonus"] > 0:
        ordinal = index_of[event["ex_date"]] + 1
        if ordinal >= len(calendar):
            raise ValueError(f"公司行为 {event['event_id']} 缺少股份可卖日及下一交易日")
        share_date = calendar[ordinal]
    return {"profile": selected["name"], "pay_date": event["pay_date"],
            "pay_date_source": event["pay_date_source"], "sellable_date": share_date,
            "sellable_date_source": source if event["bonus"] > 0 else None}


def share_transfer(event, ordinal_by_sid):
    """Only quantities transfer; no old shares leave and no ex-date is invented."""
    from lqw.share_transfer import validate_transfer
    event = validate_transfer(event, ordinal_by_sid)
    return {**event, "ordinal": ordinal_by_sid[event["security_id"]],
            "bonus": Decimal(str(event["shares_per_old_share"])), "cash": Decimal(0),
            "retained_ratio": Decimal(1), "price_share_change": Decimal(0), "price_cash": Decimal(0),
            "revision_id": "share-transfer-" + event["terms_sha256"],
            "source": "issuer_same_security_share_transfer", "pay_date": None}


def exchange_terms_hash(event):
    """Bind every supplied term and source, not merely the conversion ratio."""
    payload = {key: value for key, value in event.items() if key != "terms_sha256"}
    return digest(payload)


def share_exchange(event, ordinal_by_sid):
    """Validate an independent, phased exchange event without inferring dates.

    This is deliberately separate from distributions: old shares leave the
    account, a non-tradable claim waits, then the successor lot inherits cost.
    Account-specific fractional allocations are never inferred from a ratio.
    """
    required = {"event_id", "security_id", "target_security_id", "kind",
                "record_date", "entitlement_date", "share_listing_date",
                "shares_per_old_share", "cash_per_old_share", "reference_price",
                "source_refs", "terms_sha256"}
    allowed = required | {"fractional_allocation", "cash_payment_date", "evidence_kind"}
    if not isinstance(event, dict) or required - event.keys() or set(event) - allowed:
        raise ValueError("换股事件必须独立提供旧新证券、三个阶段、比例、估值依据、来源及完整条款指纹")
    if event["kind"] != "share_exchange":
        raise ValueError("换股事件不能混入普通分红或送转记录")
    if exchange_terms_hash(event) != event["terms_sha256"]:
        raise ValueError(f"换股事件 {event.get('event_id')} 的条款指纹不匹配")
    sid, target = event["security_id"], event["target_security_id"]
    if (not isinstance(sid, str) or not sid or not isinstance(target, str) or not target
            or sid == target or sid not in ordinal_by_sid or target not in ordinal_by_sid):
        raise ValueError(f"换股事件 {event.get('event_id')} 的证券身份不属于同一数据集，或旧新证券相同")
    if not isinstance(event["source_refs"], list) or not event["source_refs"] or any(not isinstance(ref, str) or not ref for ref in event["source_refs"]):
        raise ValueError("换股事件缺少明确来源")
    try:
        ratio = Decimal(str(event["shares_per_old_share"]))
        cash = Decimal(str(event["cash_per_old_share"]))
        reference = Decimal(str(event["reference_price"]))
    except Exception as error:
        raise ValueError("换股比例、现金或参考价不是有效数字") from error
    if not ratio.is_finite() or ratio <= 0 or not reference.is_finite() or reference <= 0 or not cash.is_finite() or cash < 0:
        raise ValueError("换股比例和参考价须为正数，现金不得为负")
    if cash:
        raise ValueError("换股现金选择权是独立的账户选择；不得按全部持有人自动入账")
    identity = event["event_id"]
    if not isinstance(identity, str) or not identity:
        raise ValueError("换股事件缺少稳定身份")
    record = event_date(event["record_date"], "record_date", identity, required=True)
    entitlement = event_date(event["entitlement_date"], "entitlement_date", identity, required=True)
    listing = event_date(event["share_listing_date"], "share_listing_date", identity, required=True)
    payment = event_date(event.get("cash_payment_date"), "cash_payment_date", identity)
    # 部分吸收合并公告明确在摘牌当天收市后登记并换股；这不是前一交易日登记。
    # 同日事件由引擎在当天交易及收盘登记之后处理，不能提前到开盘前。
    if not record <= entitlement <= listing or (payment and payment < entitlement):
        raise ValueError("换股登记、权益、上市及现金支付日期顺序无效")
    fractional = event.get("fractional_allocation")
    if fractional is not None:
        needed = {"method", "record_quantity", "retained_shares", "additional_shares", "cash_compensation"}
        if not isinstance(fractional, dict) or set(fractional) != needed or fractional["method"] != "explicit_account_allocation":
            raise ValueError("零碎股只能使用绑定本账户登记数量的明确分配记录")
        for key in ("record_quantity", "retained_shares", "additional_shares"):
            if type(fractional[key]) is not int or fractional[key] < 0:
                raise ValueError("零碎股分配数量必须是非负整数")
        if fractional["retained_shares"] != 0:
            raise ValueError("退市换股不能保留旧代码股份")
        if Decimal(str(fractional["cash_compensation"])) < 0:
            raise ValueError("零碎股现金补偿不能为负")
    return {"event_id": identity, "kind": "share_exchange", "security_id": sid,
            "target_security_id": target, "ordinal": ordinal_by_sid[sid],
            "target_ordinal": ordinal_by_sid[target], "record_date": record,
            "entitlement_date": entitlement, "share_listing_date": listing,
            "cash_payment_date": payment, "shares_per_old_share": ratio,
            "cash_per_old_share": cash, "reference_price": reference,
            "fractional_allocation": fractional, "source_refs": list(event["source_refs"]),
            "source": "explicit_phased_exchange", "terms_sha256": event["terms_sha256"]}


def exchange_allocation(event, lots):
    """Return exact per-lot successor quantities and fractional cash, or block."""
    if not lots:
        return []
    total = sum(lot["quantity"] for lot in lots)
    ratio = event["shares_per_old_share"]
    fractional = event.get("fractional_allocation")
    raw = [Decimal(lot["quantity"]) * ratio for lot in lots]
    if all(value == value.to_integral_value() for value in raw):
        return [{"lot_id": lot["lot_id"], "old_quantity": lot["quantity"],
                 "new_quantity": int(value), "cash_compensation": Decimal(0)}
                for lot, value in zip(lots, raw)]
    if fractional is None:
        raise ValueError(f"换股 {event['event_id']} 产生零碎股，缺少本账户实际分配记录；不得统一下取整")
    if len(lots) != 1:
        raise ValueError("多批次零碎股分配必须逐批次提供账户记录；当前事件没有该证据")
    if fractional["record_quantity"] != total:
        raise ValueError("零碎股分配记录的登记数量与本账户不一致")
    expected = Decimal(total) * ratio
    allocated = Decimal(fractional["additional_shares"])
    if allocated < expected.to_integral_value(rounding="ROUND_FLOOR") or allocated > expected.to_integral_value(rounding="ROUND_CEILING"):
        raise ValueError("账户实际分配与换股比例的总权益不一致")
    compensation = Decimal(str(fractional["cash_compensation"]))
    if compensation and not event.get("cash_payment_date"):
        raise ValueError("零碎股现金补偿缺少实际支付日，不能伪造应收现金")
    return [{"lot_id": lots[0]["lot_id"], "old_quantity": total,
             "new_quantity": fractional["additional_shares"], "cash_compensation": compensation}]
