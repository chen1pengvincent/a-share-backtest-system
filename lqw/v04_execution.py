"""Versioned strict-B plans and a persistent, append-only simulation account.

The existing Store is the only durable store. Documents are authoritative; no
credential, network, arbitrary-code or broker operation is performed here.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, fields
from datetime import datetime, time, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN
import hashlib
import json
from zoneinfo import ZoneInfo

from .contracts import ResearchBlocked, decimal, integer, iso_date, money
from .rules import TradingRule
from .store import canonical, digest
from .v04_corporate_policy import normalize_policy
from .v04_plan_storage import load_plan, encode_plan, reject_misplaced_envelope, PlanStorageError
from .v04_account_storage import load_account, encode_account, PATHS as ACCOUNT_PATHS, AccountStorageError

SCHEMA = "lqw-v04-execution-v1"
ZONE = ZoneInfo("Asia/Shanghai")
ZERO = Decimal("0.00")
CONFIG_FIELDS = {"model", "cash_policy", "commission_rate", "minimum_commission", "slippage_bps",
                 "max_positions", "max_buy_securities", "max_single_weight"}


def _fail(code, message):
    raise ResearchBlocked("v04_" + code, message)


def _plain(value):
    if isinstance(value, TradingRule):
        return _plain(asdict(value))
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _text(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        _fail("identity", field + " 必须是非空文字，最长 512 字符。")
    return value


def _stamp(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError()
        return result.astimezone(ZONE)
    except (AttributeError, TypeError, ValueError):
        _fail("time", "时刻必须含日期、时间和时区。")


def _cutoff(day, hour=21, minute=30):
    return datetime.combine(datetime.fromisoformat(iso_date(day)).date(), time(hour, minute), ZONE)


def _config(value):
    if (not isinstance(value, dict) or CONFIG_FIELDS - value.keys()
            or set(value) - CONFIG_FIELDS - {"price_rounding"}):
        _fail("execution_config", "必须明确执行模型、资金不足政策、费用、滑点和账户限制；不能使用隐含默认。")
    if value["model"] != "strict_b" or value["cash_policy"] not in {"shrink_before_publish", "skip"}:
        _fail("execution_config", "新版执行仅支持严格 B；资金不足政策须显式选择发布前缩量或跳过。")
    result = dict(value)
    if value.get("price_rounding", "adverse") not in {"adverse", "nearest"}:
        _fail("execution_config", "价格取整须选择 adverse 或 nearest。")
    for name in ("commission_rate", "minimum_commission", "slippage_bps", "max_single_weight"):
        result[name] = decimal(value[name], name)
    if (not ZERO <= result["commission_rate"] <= 1 or result["minimum_commission"] < 0
            or not ZERO <= result["slippage_bps"] < 10000 or not ZERO < result["max_single_weight"] <= 1):
        _fail("execution_config", "费用、滑点或单股上限无效。")
    result["minimum_commission"] = money(result["minimum_commission"])
    for name in ("max_positions", "max_buy_securities"):
        result[name] = integer(value[name], name, 1)
    return _plain(result)


def _rule(value):
    if isinstance(value, TradingRule):
        value = asdict(value)
    names = {field.name for field in fields(TradingRule)}
    required = {"identity", "buy_min", "buy_step", "sell_step", "stamp_tax_sell", "transfer_fee", "t_plus", "price_tick", "sell_odd_lot"}
    if not isinstance(value, dict) or required - value.keys() or set(value) - names:
        _fail("market_rule", "交易制度字段不完整或包含未知字段。")
    result = dict(value)
    _text(result["identity"], "交易规则版本")
    for key in ("buy_min", "buy_step", "sell_step", "t_plus", "max_order_quantity", "sell_min", "daily_buy_limit"):
        if result.get(key) is not None:
            result[key] = integer(result[key], key, 0 if key == "t_plus" else 1)
    for key in ("stamp_tax_sell", "transfer_fee", "price_tick", "transfer_minimum", "face_value"):
        if result.get(key) is not None:
            result[key] = decimal(result[key], key)
            if result[key] < 0:
                _fail("market_rule", "交易制度的金额或比例不能为负数。")
    if result["price_tick"] <= 0 or max(result["stamp_tax_sell"], result["transfer_fee"]) > 1:
        _fail("market_rule", "价格单位或税率无效。")
    if not isinstance(result["sell_odd_lot"], bool):
        _fail("market_rule", "零股政策必须是布尔值。")
    if result.get("transfer_basis", "notional") not in {"notional", "share_face_value"}:
        _fail("market_rule", "过户费计价基础无效。")
    if result.get("transfer_basis") == "share_face_value" and not result.get("face_value"):
        _fail("market_rule", "按面额计费必须提供面额。")
    return TradingRule(**result)


def _fees(rule, side, price, quantity, config):
    notional = money(price * quantity)
    fees = rule.costs(side, notional, decimal(config["commission_rate"]), money(config["minimum_commission"]), quantity=quantity)
    return notional, fees, notional + sum(fees.values(), ZERO)


def _affordable(rule, maximum, cash, upper, config):
    """Search legal quantities; each comparison uses the actual rounded fee rule."""
    top = rule.buy_quantity(maximum)
    if not top:
        return 0
    lo, hi, best = 0, (top - rule.buy_min) // rule.buy_step, 0
    while lo <= hi:
        middle = (lo + hi) // 2
        quantity = rule.buy_min + middle * rule.buy_step
        if _fees(rule, "buy", upper, quantity, config)[2] <= cash:
            best, lo = quantity, middle + 1
        else:
            hi = middle - 1
    return best


def _observed_market_only(value, source_ref):
    """An actual later download is not a claimed first publication date."""
    from .v04_inputs import availability_time
    proof = value.get("availability_evidence")
    if (not source_ref or value.get("published_at") or not isinstance(proof, dict)
            or proof.get("kind") != "observed_provider_response"
            or not value.get("acquired_at") or not value.get("validated_at")):
        return None
    return availability_time(value, source_ref=source_ref)


def _observed_market_identity(value, source_ref):
    return digest([source_ref, value.get("acquired_at"), value.get("validated_at"), value.get("availability_evidence")])


def _historical_rule_source(source, signal_date, mode):
    historical = source.get("historical_availability")
    if not (mode == "historical_replay" and source.get("role") == "execution_rule"
            and source.get("purpose") == "historical_reconstruction" and isinstance(historical, dict)
            and historical.get("kind") == "official_rule_date_reconstruction"
            and historical.get("contemporaneous_capture") is False):
        return False
    if iso_date(historical.get("announced_no_later_than_date")) >= signal_date:
        _fail("input_late", "制度公告只有日期精度，尚不能证明在该日冻结前可用。")
    if source.get("published_at") and _stamp(source["published_at"]) > _cutoff(signal_date):
        _fail("input_late", "实际制度公告晚于冻结时间，历史日期标签不能覆盖它。")
    if _stamp(source.get("validated_at")) < _stamp(source.get("acquired_at")):
        _fail("input_times", "制度原件校验不能早于实际取得时间。")
    return True


def _identity_mapping_original(source, signal_date):
    """Validate the serialized, archive-bound mapping trace without widening its purpose."""
    from .v04_scope import IDENTITY_MAPPING_FIELDS, _address_on
    mapping = source.get("identity_mapping_reconstruction")
    try:
        if (source.get("identity_mapping_required") is not True or not isinstance(mapping, dict)
                or mapping.get("kind") != "archived_identity_mapping_reconstruction"
                or mapping.get("contemporaneous_capture") is not False or mapping.get("source_ref") != source["id"]
                or not iso_date(mapping["start_date"]) <= signal_date <= iso_date(mapping["end_date"])):
            return False
        for key in ("review_sha256", "details_sha256", "qualification_sha256"):
            value = mapping.get(key)
            if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
                return False
        rows = mapping.get("mappings")
        if not isinstance(rows, list) or not rows:
            return False
        seen = set()
        for row in rows:
            sid, codes, refs = row["security_id"], row["codes"], row["source_refs"]
            if (not isinstance(sid, str) or not sid or sid in seen or not isinstance(codes, list)
                    or len(codes) < 2 or any(not isinstance(code, str) or not code for code in codes)
                    or codes != sorted(set(codes)) or not isinstance(refs, list) or source["id"] not in refs
                    or not row["uses"] or not row["provider_addresses"]):
                return False
            seen.add(sid)
            if set(codes) != {item["code"] for item in row["provider_addresses"]}:
                return False
            for use in row["uses"]:
                if (not use["fields"] or not set(use["fields"]) <= IDENTITY_MAPPING_FIELDS or not use["dates"]
                        or use["dates"] != sorted(set(use["dates"]))):
                    return False
                for day in use["dates"]:
                    if iso_date(day) > signal_date or _address_on(row["provider_addresses"], day) != use["historical_exchange_address"]:
                        return False
        return True
    except (TypeError, ValueError, KeyError, ResearchBlocked):
        return False


def _historical_original_purposes(source, signal_date, rule_sources, *, allow_published=False):
    """An upload can support only the reviewed purposes of these exact bytes."""
    proof, fields = source.get("availability_evidence"), source.get("fields")
    mapping = _identity_mapping_original(source, signal_date)
    if (source.get("role") != "market_field_original" or source.get("origin_status")
            or (source.get("published_at") and not allow_published) or not isinstance(proof, dict)
            or (proof.get("kind") != "observed_original_upload" and not (mapping and proof.get("kind") == "observed_provider_response"))
            or not source.get("validated_at")
            or not isinstance(fields, list) or not fields or any(not isinstance(field, str) for field in fields)):
        return False
    allowed = {"execution_rule", "next_session"} if source["id"] in rule_sources else set()
    if mapping:
        allowed.add("historical_identity_mapping")
    membership = source.get("membership_reconstruction")
    if (isinstance(membership, dict) and membership.get("kind") == "archived_membership_reconstruction"
            and membership.get("contemporaneous_capture") is False and membership.get("source_ref") == source["id"]
            and isinstance(membership.get("qualification_sha256"), str)
            and len(membership["qualification_sha256"]) == 64
            and all(char in "0123456789abcdef" for char in membership["qualification_sha256"])
            and iso_date(membership.get("start_date")) <= signal_date <= iso_date(membership.get("end_date"))):
        allowed.add("historical_membership")
    return set(fields) <= allowed


def _input_contract(manifest, signal_date, mode):
    if not isinstance(manifest, dict):
        _fail("input_manifest", "输入必须提供版本清单。")
    _text(manifest.get("id", manifest.get("manifest_id")), "输入版本")
    kind = manifest.get("evidence_type")
    if kind not in {"recorded", "historical_reconstruction", "latest_exploration", "synthetic"}:
        _fail("input_manifest", "输入证据类别未明确。")
    sources = manifest.get("sources", [])
    if not isinstance(sources, list):
        _fail("input_manifest", "输入来源必须是列表。")
    if mode == "live" and (kind != "recorded" or not sources):
        _fail("live_evidence", "正式日常计划必须有实际保存的来源和时点证据。")
    cutoff = _cutoff(signal_date)
    exploration = mode == "historical_replay" and kind in {"synthetic", "latest_exploration"}
    from .v04_inputs import availability_time
    if any(not isinstance(source, dict) for source in sources):
        _fail("input_manifest", "输入来源记录不合法。")
    for source in sources:
        _text(source.get("id"), "来源身份")
    rule_sources = {source.get("id") for source in sources if _historical_rule_source(source, signal_date, mode)}
    for source in sources:
        if not isinstance(source, dict):
            _fail("input_manifest", "输入来源记录不合法。")
        _text(source.get("id"), "来源身份")
        available = availability_time(source, source_ref=source.get("id"))
        if _historical_rule_source(source, signal_date, mode):
            continue
        original_purpose = _historical_original_purposes(source, signal_date, rule_sources)
        if (source.get("identity_mapping_required")
                and not _historical_original_purposes(source, signal_date, rule_sources, allow_published=True)):
            _fail("input_identity_mapping", "换码原件只能用于已核验的证券身份映射，不能充当行情数值或发布时间依据。")
        if (exploration and manifest.get("availability_policy") == "business_date_exploration" and original_purpose):
            continue
        if available is None and source.get("role") in {"execution_rule", "corporate_coverage"}:
            available = _stamp(source.get("known_at"))
            acquired, validated = _stamp(source.get("acquired_at")), _stamp(source.get("validated_at"))
            if validated < acquired or acquired < available:
                _fail("input_times", "规则或公司行为的登记时序不一致。")
        if available is None:
            if not (exploration and manifest.get("availability_policy") == "business_date_exploration"):
                _fail("input_publication", "缺少发布时间，不能伪造历史可用性。")
        elif available > cutoff:
            if not (exploration and manifest.get("availability_policy") == "business_date_exploration"
                    and source.get("role") in {"market_bar", "market_field_original"}
                    and _observed_market_only(source, source.get("id")) == available):
                _fail("input_late", "资料在 21:30 后才公开，不能进入该次冻结输入。")
        if mode == "live":
            for key in ("acquired_at", "validated_at"):
                if _stamp(source.get(key)) > cutoff:
                    _fail("input_late", "资料在 21:30 后才取得或完成校验。")
    return exploration


def _market_known(row, cutoff, mode, exploration, observed_sources=None):
    if not isinstance(row, dict):
        return "market_missing"
    if row.get("known_at") is None:
        if not (exploration and row.get("known_at_assumption") == "business_date_exploration"):
            return "market_publication_unknown"
    elif _stamp(row["known_at"]) > cutoff:
        if not (exploration and row.get("known_at_assumption") == "business_date_exploration"
                and _observed_market_only(row, row.get("source_ref")) == _stamp(row["known_at"])
                and observed_sources is not None
                and _observed_market_identity(row, row.get("source_ref")) in observed_sources):
            return "market_published_after_freeze"
    if mode == "live":
        for key in ("acquired_at", "validated_at"):
            if row.get(key) is None or _stamp(row[key]) > cutoff:
                return "market_not_acquired_and_validated_before_freeze"
    return None


def _lot(value):
    needed = {"lot_id", "security_id", "quantity", "buy_date", "sellable_date", "fill_price", "strategy_version", "exit_version", "anchors"}
    if not isinstance(value, dict) or needed - value.keys():
        _fail("lot", "持仓批次必须保存股份、日期、成交价、策略和退出版本及锚点。")
    result = deepcopy(value)
    for key in ("lot_id", "security_id", "strategy_version", "exit_version"):
        _text(result[key], key)
    result["quantity"] = integer(result["quantity"], "quantity", 1)
    for key in ("buy_date", "sellable_date"):
        iso_date(result[key])
    if result["sellable_date"] < result["buy_date"]:
        _fail("lot", "可卖日期早于买入日期。")
    if decimal(result["fill_price"]) <= 0 or not isinstance(result["anchors"], dict):
        _fail("lot", "持仓价格和锚点无效。")
    result["fill_price"] = str(decimal(result["fill_price"]))
    result.setdefault("cost", str(money(decimal(result["fill_price"]) * result["quantity"])))
    return result


def _holdings(lots):
    result = {}
    for lot in lots:
        result[lot["security_id"]] = result.get(lot["security_id"], 0) + lot["quantity"]
    return result


def _active_orders(account, execute_date):
    output = []
    for plan in account.get("active_plans", {}).values():
        if plan["execute_date"] == execute_date and plan["status"] in {"waiting_commit_proof", "effective"}:
            output.extend(order for order in plan["orders"] if order["status"] in {"pending", "unknown"})
    return output


def freeze_plan(account, *, signal_date, execute_date, buys, sells, market_by_sid,
                strategy_version, exit_version, input_manifest, mode="historical_replay", strategy_family_id=None):
    """Pure preparation; publication repeats this calculation under the Store lock.

    Buy targets are total weights including existing shares. Sell proposals name
    exact lots; a generic cross-lot allocation is intentionally unsupported.
    """
    if not isinstance(account, dict) or account.get("schema_version") != SCHEMA:
        _fail("account", "账户格式不匹配。")
    iso_date(signal_date); iso_date(execute_date)
    if execute_date <= signal_date:
        _fail("execution_date", "执行日必须晚于信号日。")
    if mode != account["mode"] or mode not in {"live", "historical_replay"}:
        _fail("mode", "账户的正式／历史模式不能由单次计划改写。")
    if strategy_family_id is not None and strategy_family_id != account["strategy_family_id"]:
        _fail("strategy_family", "不同策略必须使用独立账户。")
    _text(strategy_version, "策略版本"); _text(exit_version, "退出版本")
    exploration = _input_contract(input_manifest, signal_date, mode)
    observed_sources = {_observed_market_identity(source, source.get("id"))
        for source in input_manifest.get("sources", [])
        if source.get("role") in {"market_bar", "market_field_original"}
        and _observed_market_only(source, source.get("id")) is not None} if exploration else set()
    config = _config(account["execution_config"])
    if not isinstance(buys, list) or not isinstance(sells, list) or not isinstance(market_by_sid, dict):
        _fail("proposals", "买卖提议和行情映射格式不合法。")
    if account.get("last_execute_date") and execute_date <= account["last_execute_date"]:
        _fail("execution_already_started", "该执行日已开始处理，不能新增或替换冻结计划。")
    if account.get("execution_config_effective_date") and signal_date < account["execution_config_effective_date"]:
        _fail("configuration_from_future", "当前执行配置尚未在该信号日生效，不能倒用于历史计划。")
    if account.get("last_reconciliation_date") and signal_date <= account["last_reconciliation_date"]:
        _fail("reconciliation_freeze_date", "账本更正当天及以前不能重新冻结信号；明确恢复后，从下一业务日继续。")
    if any(plan["execute_date"] != execute_date and plan["status"] in {"waiting_commit_proof", "effective"}
           and any(order["status"] in {"pending", "unknown"} for order in plan["orders"])
           for plan in account.get("active_plans", {}).values()):
        _fail("outstanding_execution_date", "账户仍有另一执行日未处理的冻结指令，需先处理其结果，不能跨日重复预留资金。")
    cutoff = _cutoff(signal_date)
    existing = _active_orders(account, execute_date)
    baseline = deepcopy(account.get("frozen_days", {}).get(execute_date))
    if baseline and baseline["signal_date"] != signal_date:
        _fail("baseline_date", "同一执行日必须使用相同的信号日与冻结账户。")
    if not baseline and account.get("latest_balance_date") and signal_date < account["latest_balance_date"]:
        _fail("balance_from_future", "账户已经包含信号日之后的资金或股份事件，不能倒灌新冻结基线。")
    if any(lot["buy_date"] > signal_date for lot in account["lots"]):
        _fail("holding_from_future", "冻结账户包含信号日之后才买入的股份。")
    holdings = _holdings(baseline["lots"] if baseline else account["lots"])
    marks = {}
    unknown_marks = [block["security_id"] for block in account.get("corporate_blocks", {}).values()
                     if "valuation" in block.get("operations", [])]
    if baseline:
        equity = decimal(baseline["equity"]) if baseline.get("equity") is not None else None
        cash = min(money(baseline["cash"]), money(account["cash"]))
        marks = baseline["marks"]
    else:
        cash, equity = money(account["cash"]), money(account["cash"]) + sum((money(item["remaining_amount"]) for item in account.get("receivables", {}).values()), ZERO)
        equity -= sum((money(amount) for amount in account.get("tax_payables", {}).values()), ZERO)
        for sid, quantity in holdings.items():
            row = market_by_sid.get(sid)
            locally_blocked = any(block["security_id"] == sid and "valuation" in block.get("operations", [])
                                  for block in account.get("corporate_blocks", {}).values())
            if locally_blocked or _market_known(row, cutoff, mode, exploration, observed_sources) or row.get("close") is None:
                unknown_marks.append(sid)
            else:
                close = decimal(row["close"])
                if close <= 0:
                    _fail("valuation", "持仓估值价格必须为正。")
                marks[sid] = str(close)
                equity += money(close * quantity)
    if unknown_marks:
        equity = None
    lots = {lot["lot_id"]: lot for lot in account["lots"]}
    pending = list(account.get("pending_sells", {}).values())
    committed_sells = [order for order in existing if order["side"] == "sell"]
    reserved_lots = {}
    for order in pending + committed_sells:
        reserved_lots[order["lot_id"]] = reserved_lots.get(order["lot_id"], 0) + order["quantity"]
    proposed_sells, excluded, seen_lots = [], [], set()
    sell_sids = {order["security_id"] for order in pending + committed_sells}
    unresolved_sell_sids = set()
    for number, proposal in enumerate(sells):
        if not isinstance(proposal, dict) or set(proposal) - {"lot_id", "quantity", "reason"}:
            _fail("sell_proposal", "退出必须明确 lot_id、quantity 和 reason，不能默认跨批次分配。")
        lot_id = _text(proposal.get("lot_id"), "退出批次")
        if lot_id not in lots:
            _fail("unknown_lot", "退出批次不存在或已卖完。")
        if lot_id in seen_lots:
            _fail("duplicate_sell", "同一产出不能重复提出相同批次退出。")
        seen_lots.add(lot_id)
        lot = lots[lot_id]; sid = lot["security_id"]
        quantity = integer(proposal.get("quantity"), "卖出股数", 1)
        _text(proposal.get("reason"), "退出原因")
        if quantity > lot["quantity"]:
            _fail("sell_shares", "卖出提议超过该批次持有股份。")
        # Existing obligations for this lot count towards the requested target;
        # they are not a second sell of the same shares.
        additional = max(0, quantity - reserved_lots.get(lot_id, 0))
        if not additional:
            excluded.append({"side": "sell", "lot_id": lot_id, "security_id": sid, "status": "already_reserved", "reason": "existing_valid_sell_obligation"})
            continue
        if any(block["security_id"] == sid and "execution" in block.get("operations", []) for block in account.get("corporate_blocks", {}).values()):
            unresolved_sell_sids.add(sid)
            excluded.append({"side": "sell", "lot_id": lot_id, "security_id": sid, "status": "unknown", "reason": "corporate_action_review_required"})
            continue
        if lot["sellable_date"] > execute_date:
            unresolved_sell_sids.add(sid)
            excluded.append({"side": "sell", "lot_id": lot_id, "security_id": sid, "status": "blocked", "reason": "shares_not_sellable"})
            continue
        row = market_by_sid.get(sid)
        missing = _market_known(row, cutoff, mode, exploration, observed_sources)
        if missing or not row.get("rule"):
            unresolved_sell_sids.add(sid)
            excluded.append({"side": "sell", "lot_id": lot_id, "security_id": sid, "status": "unknown", "reason": missing or "market_rule_missing"})
            continue
        rule = _rule(row["rule"])
        if not rule.valid_quantity("sell", additional, lot["quantity"] - reserved_lots.get(lot_id, 0)):
            _fail("sell_quantity", "该批次卖出数量不符合明确的合法单位，不能猜测跨批次合并。")
        pieces = rule.split_sell(additional, lot["quantity"] - reserved_lots.get(lot_id, 0))
        for index, quantity_part in enumerate(pieces):
            proposed_sells.append({"side": "sell", "lot_id": lot_id, "security_id": sid, "quantity": quantity_part,
                               "reason": proposal["reason"], "strategy_version": lot["strategy_version"], "exit_version": lot["exit_version"],
                               "rule": _plain(asdict(rule)), "reserve": "0.00", "status": "pending",
                               **({"exit_target_quantity": additional, "split_index": index,
                                   "split_count": len(pieces)} if len(pieces) > 1 else {})})
        sell_sids.add(sid)
        reserved_lots[lot_id] = reserved_lots.get(lot_id, 0) + additional
    # A later independently published exit cancels affected earlier unexecuted
    # buys. Its plan carries exact ids, applied atomically with publication.
    cancel_buys = [order["order_id"] for order in existing if order["side"] == "buy" and order["security_id"] in sell_sids]
    surviving = [order for order in existing if order["side"] == "buy" and order["order_id"] not in cancel_buys]
    remaining = cash - sum((money(order["reserve"]) for order in surviving), ZERO)
    if remaining < 0:
        _fail("reservation_cash", "现有冻结预留超过可用现金，需先核对账户事件。")
    bought_sids = {order["security_id"] for order in surviving}
    planned_qty = {}
    for order in surviving:
        planned_qty[order["security_id"]] = planned_qty.get(order["security_id"], 0) + order["quantity"]
    occupied = set(holdings) | bought_sids
    orders, seen_buys = [], set()
    for number, proposal in enumerate(buys):
        if not isinstance(proposal, dict) or set(proposal) - {"security_id", "target_weight", "reason", "anchors"}:
            _fail("buy_proposal", "买入只接受证券、目标权重、理由和锚点。")
        sid = _text(proposal.get("security_id"), "买入证券")
        _text(proposal.get("reason"), "买入理由")
        if sid in seen_buys:
            _fail("duplicate_buy", "同一产出不能重复提出相同股票买入。")
        seen_buys.add(sid)
        weight = decimal(proposal.get("target_weight"))
        if not ZERO <= weight <= 1:
            _fail("target_weight", "目标权重必须在 0 至 1 之间。")
        base = {"side": "buy", "security_id": sid, "target_weight": str(weight), "priority": number}
        def skip(reason, status="excluded"):
            excluded.append({**base, "status": status, "reason": reason})
        if any(money(amount) > 0 for amount in account.get("tax_payables", {}).values()):
            skip("unsettled_dividend_tax", "blocked"); continue
        if any(block["security_id"] == sid and "new_buy" in block.get("operations", []) for block in account.get("corporate_blocks", {}).values()):
            skip("corporate_action_review_required", "unknown"); continue
        if sid in sell_sids:
            skip("exit_priority"); continue
        if sid in unresolved_sell_sids:
            skip("exit_proposal_unresolved", "unknown"); continue
        if weight > decimal(config["max_single_weight"]):
            skip("single_security_weight_limit", "blocked"); continue
        if equity is None:
            skip("frozen_equity_unknown", "unknown"); continue
        if sid not in bought_sids and len(bought_sids) >= config["max_buy_securities"]:
            skip("buy_security_limit"); continue
        if sid not in occupied and len(occupied) >= config["max_positions"]:
            skip("position_slots_full"); continue
        row = market_by_sid.get(sid)
        missing = _market_known(row, cutoff, mode, exploration, observed_sources)
        if missing:
            skip(missing, "unknown"); continue
        if row.get("eligible") is not True:
            skip("buy_eligibility_unknown" if row.get("eligible") is None else "buy_ineligible", "unknown" if row.get("eligible") is None else "excluded"); continue
        if any(row.get(key) is None for key in ("close", "upper_price", "rule")):
            skip("quantity_price_or_rule_missing", "unknown"); continue
        close, upper = decimal(row["close"]), decimal(row["upper_price"])
        if close <= 0 or upper <= 0:
            _fail("price", "参考收盘价和成交价格上界必须为正。")
        if sid in marks and decimal(marks[sid]) != close:
            _fail("baseline_price_conflict", "同一冻结账户的同股参考收盘价出现冲突，不能据此扩大加仓。")
        marks[sid] = str(close)
        sizing_close = close
        corporate_factor = Decimal(1)
        corporate_ready = bool(row.get("corporate_action_revisions")) and row.get("corporate_price_basis") == "execution_date_units"
        if corporate_ready:
            corporate_factor = decimal(row.get("corporate_quantity_factor"))
            sizing_close = decimal(row.get("reference_price"))
            if corporate_factor <= 0 or sizing_close <= 0:
                _fail("corporate_frozen_units", "已知除权的冻结数量须有明确执行日价格和股份比例。")
        rule = _rule(row["rule"])
        if rule.price(upper) != upper:
            _fail("price_tick", "资金预留上界必须符合历史价格单位。")
        lower = decimal(row["lower_price"]) if row.get("lower_price") is not None else None
        open_min = decimal(row["buy_open_min"]) if row.get("buy_open_min") is not None else None
        open_max = decimal(row["buy_open_max"]) if row.get("buy_open_max") is not None else None
        if (lower is not None and (lower <= 0 or lower > upper)) or (open_min is not None and open_min <= 0) or (open_max is not None and open_max <= 0) or (open_min is not None and open_max is not None and open_min > open_max):
            _fail("price_conditions", "冻结价格条件无效。")
        held_on_execution = decimal(holdings.get(sid, 0)) * corporate_factor
        if held_on_execution != held_on_execution.to_integral_value():
            skip("corporate_fractional_holdings_unresolved", "unknown"); continue
        already = int(held_on_execution) + planned_qty.get(sid, 0)
        target_quantity = int((equity * weight / sizing_close).to_integral_value(rounding=ROUND_FLOOR))
        quantity = rule.buy_quantity(max(0, target_quantity - already))
        if rule.max_order_quantity is not None:
            quantity = min(quantity, rule.buy_quantity(rule.max_order_quantity))
        if rule.daily_buy_limit is not None:
            quantity = min(quantity, rule.buy_quantity(max(0, rule.daily_buy_limit - planned_qty.get(sid, 0))))
        if not quantity:
            skip("no_increment_or_below_minimum"); continue
        desired = quantity
        reserve = _fees(rule, "buy", upper, quantity, config)[2]
        if reserve > remaining:
            if config["cash_policy"] == "skip":
                skip("frozen_cash_insufficient"); continue
            quantity = _affordable(rule, quantity, remaining, upper, config)
            if not quantity:
                skip("cash_below_legal_minimum"); continue
            reserve = _fees(rule, "buy", upper, quantity, config)[2]
        if money(sizing_close * (already + quantity)) > money(equity * decimal(config["max_single_weight"])):
            _fail("single_security_weight_limit", "累计加仓超过冻结单股上限。")
        anchors = proposal.get("anchors", {})
        if not isinstance(anchors, dict):
            _fail("anchors", "策略锚点必须是对象。")
        orders.append({**base, "quantity": quantity, "desired_quantity": desired, "target_quantity": target_quantity,
                       "reference_close": str(close), "reference_price": _plain(row.get("reference_price")),
                       "upper_price": str(upper), "lower_price": _plain(lower), "buy_open_min": _plain(open_min), "buy_open_max": _plain(open_max),
                       "reserve": str(reserve), "target_equity": str(equity), "reason": proposal["reason"],
                       "anchors": deepcopy(anchors), "strategy_version": strategy_version, "exit_version": exit_version,
                       "rule": _plain(asdict(rule)), "status": "pending",
                       **({"frozen_corporate_revisions": deepcopy(row["corporate_action_revisions"]), "corporate_terms_already_adjusted": corporate_ready,
                           "corporate_quantity_factor": str(corporate_factor)} if row.get("corporate_action_revisions") else {})})
        remaining -= reserve; bought_sids.add(sid); occupied.add(sid)
        planned_qty[sid] = planned_qty.get(sid, 0) + quantity
    request = {"signal_date": signal_date, "execute_date": execute_date, "buys": deepcopy(buys), "sells": deepcopy(sells),
               "market_by_sid": _plain(deepcopy(market_by_sid)), "strategy_version": strategy_version, "exit_version": exit_version,
               "input_manifest": deepcopy(input_manifest), "mode": mode, "strategy_family_id": account["strategy_family_id"]}
    base = baseline or {"signal_date": signal_date, "cash": account["cash"], "lots": deepcopy(account["lots"]),
                        "receivables": deepcopy(account.get("receivables", {})), "equity": _plain(equity), "marks": marks, "account_revision": account["revision"]}
    base["marks"] = marks
    return _plain({"schema_version": SCHEMA, "account_id": account["account_id"], "account_revision": account["revision"],
                   "strategy_family_id": account["strategy_family_id"], "request": request,
                   "signal_date": signal_date, "execute_date": execute_date, "mode": mode,
                   "execution_config": config, "baseline": base, "orders": proposed_sells + orders,
                   "excluded": excluded, "cancel_buy_order_ids": cancel_buys,
                   "reserved_cash": str(sum((money(order["reserve"]) for order in orders), ZERO)),
                   "remaining_frozen_cash": str(remaining), "input_manifest": deepcopy(input_manifest), "status": "prepared"})


class _Runtime:
    """Private dependency injection for boundary tests; never a request field."""
    def now(self):
        return datetime.now(ZONE)

    def fault(self, phase):
        pass


def _runtime_stamp(runtime):
    value = runtime.now()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        _fail("clock", "服务器时钟不可验证。")
    return value.astimezone(ZONE)


def _prefix(account_id):
    return "v04-event-" + digest(account_id)[:24] + "-"


def _read(db, identity, kind=None):
    row = db.execute("SELECT kind,payload,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
    if row is None:
        raise KeyError(identity)
    if hashlib.sha256(row[1].encode()).hexdigest() != row[2] or (kind and row[0] != kind):
        _fail("record_integrity", "不可变业务记录的类型或内容标识不匹配。")
    try:
        value = load_plan(row[1]) if row[0] == "v04_plan" else load_account(db, row[0], row[1], identity)
        reject_misplaced_envelope(row[0], value)
    except (PlanStorageError, AccountStorageError):
        _fail("record_integrity", "不可变业务记录存储正文校验失败。")
    return value


def _write(db, identity, kind, payload, at):
    plain = _plain(payload)
    try:
        reject_misplaced_envelope(kind, plain)
        old = db.execute("SELECT kind,payload_sha256 FROM documents WHERE id=?", (identity,)).fetchone()
        if old:
            same = tuple(old) == (kind, hashlib.sha256(canonical(plain).encode()).hexdigest())
            if old[0] == kind and (kind == "v04_plan" or kind in ACCOUNT_PATHS):
                same = canonical(_read(db, identity, kind)) == canonical(plain)
            if not same:
                _fail("idempotency_conflict", "同一业务身份不能改写内容。")
        else:
            stored = encode_plan(plain) if kind == "v04_plan" else encode_account(db, kind, plain, at.isoformat())
            raw = canonical(stored)
            db.execute("INSERT INTO documents VALUES(?,?,?,?,?)", (identity, kind, at.isoformat(), raw, hashlib.sha256(raw.encode()).hexdigest()))
    except (PlanStorageError, AccountStorageError):
        _fail("record_integrity", "不可变业务记录存储格式或大小无效。")


def _account(db, account_id):
    _text(account_id, "账户身份")
    prefix = _prefix(account_id)
    row = db.execute("SELECT id FROM documents WHERE id>=? AND id<? ORDER BY id DESC LIMIT 1", (prefix, prefix + "~")).fetchone()
    if row is None:
        _fail("account_missing", "账户尚未创建。")
    event = _read(db, row[0], "v04_account_event")
    if event["account_id"] != account_id:
        _fail("record_integrity", "账户事件归属不匹配。")
    state = event["state"]
    if state["revision"] != event["sequence"] or state["last_event_id"] != row[0]:
        _fail("record_integrity", "账户事件序号不匹配。")
    return deepcopy(state)


def _append(db, account, event_type, business_event_id, details, at):
    state = deepcopy(account)
    sequence = state["revision"] + 1
    event_id = _prefix(state["account_id"]) + f"{sequence:012d}-" + digest([event_type, business_event_id, details])[:16]
    previous = state.get("last_event_id")
    state.update(revision=sequence, last_event_id=event_id)
    if state["mode"] == "live" and event_type != "account_created":
        old = state.get("last_clock")
        if old and at < _stamp(old):
            _fail("clock_rollback", "服务器时钟回拨，不能继续发布或记账。")
        state["last_clock"] = at.isoformat()
    event = {"schema_version": SCHEMA, "account_id": state["account_id"], "sequence": sequence,
             "previous_event_id": previous, "event_type": event_type, "business_event_id": business_event_id,
             "recorded_at": at.isoformat(), "details": _plain(details), "state": _plain(state)}
    _write(db, event_id, "v04_account_event", event, at)
    return state


def _operation_id(account_id, business_event_id):
    _text(business_event_id, "业务事件身份")
    return "v04-operation-" + digest([account_id, business_event_id])


def _operation(db, account_id, business_event_id, operation, request):
    identity = _operation_id(account_id, business_event_id)
    try:
        old = _read(db, identity, "v04_execution_operation")
    except KeyError:
        return None
    if old["operation"] != operation or old["request_sha256"] != digest(request):
        _fail("idempotency_conflict", "同一业务事件重试的操作或输入内容不同。")
    return old


def _save_operation(db, account_id, business_event_id, operation, request, result, at):
    value = {"schema_version": SCHEMA, "account_id": account_id, "business_event_id": business_event_id,
             "operation": operation, "request_sha256": digest(request), "result": _plain(result)}
    _write(db, _operation_id(account_id, business_event_id), "v04_execution_operation", value, at)


def create_account(store, *, account_id, initial_cash, execution_config, strategy_family_id,
                   evidence="synthetic", mode="historical_replay", initial_lots=None, corporate_policy=None):
    _text(account_id, "账户身份"); _text(strategy_family_id, "策略家族")
    cash = money(initial_cash)
    if cash < 0 or mode not in {"live", "historical_replay"} or evidence not in {"recorded", "historical_reconstruction", "latest_exploration", "synthetic"}:
        _fail("account_config", "初始现金、证据或运行模式无效。")
    if mode == "live" and evidence != "recorded":
        _fail("live_evidence", "正式账户必须明确为实际记录证据。")
    lots = [_lot(value) for value in (initial_lots or [])]
    if len({lot["lot_id"] for lot in lots}) != len(lots):
        _fail("duplicate_lot", "初始批次重复。")
    request = {"account_id": account_id, "initial_cash": str(cash), "execution_config": _config(execution_config),
               "strategy_family_id": strategy_family_id, "evidence": evidence, "mode": mode, "initial_lots": lots}
    policy = normalize_policy(corporate_policy)
    if policy is not None:
        request["corporate_policy"] = policy
    now = datetime.now(ZONE)
    with store.freeze(), store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        old = _operation(db, account_id, "create_account", "create_account", request)
        if old:
            return _account(db, account_id)
        state = {"schema_version": SCHEMA, "account_id": account_id, "revision": -1, "last_event_id": None,
                 "cash": str(cash), "lots": lots, "receivables": {}, "pending_sells": {}, "active_plans": {}, "frozen_days": {},
                 "execution_config": request["execution_config"], "strategy_family_id": strategy_family_id,
                 "execution_config_effective_date": None, "evidence": evidence, "mode": mode, "last_execute_date": None, "latest_balance_date": None, "last_clock": None}
        if policy is not None:
            from .v04_corporate_ledger import initial_tax_lots
            state.update(corporate_policy=policy, corporate_rights={}, corporate_blocks={}, tax_lots=initial_tax_lots(lots),
                         tax_sales=[], tax_days={}, tax_payables={}, valuation_reviews={})
        # Genesis records configuration, not a past trading decision.
        state = _append(db, state, "account_created", "create_account", request, now)
        _save_operation(db, account_id, "create_account", "create_account", request, {"account_id": account_id}, now)
    return _plain(state)


def get_account(store, account_id):
    with store.connect() as db:
        return _plain(_account(db, account_id))


def reconciliation_baseline(account):
    """The exact revision and financial balances a reviewer must acknowledge."""
    return {"last_event_id": account["last_event_id"], "revision": account["revision"], "cash": str(money(account["cash"])),
            "receivables": deepcopy(account["receivables"]), "lots": [
                {"lot_id": lot["lot_id"], "security_id": lot["security_id"], "quantity": lot["quantity"], "cost": str(money(lot["cost"]))}
                for lot in account["lots"]]}


def _reconciliation_state(account, request):
    """Apply explicit financial deltas only; also reused by archive validation."""
    if set(request) != {"expected", "adjustments", "effective_date", "affected_event_ids", "reason", "evidence"}:
        _fail("reconciliation_fields", "账本更正只接受明确基线、差额、生效日、旧事件、原因和复核依据。")
    if request["expected"] != reconciliation_baseline(account):
        _fail("reconciliation_stale", "账户在复核后已变化或更正前余额不符，请重新核对当前账本。")
    _text(request["reason"], "更正原因")
    evidence = request["evidence"]
    if not isinstance(evidence, dict) or set(evidence) != {"source_refs", "independent_review"}:
        _fail("reconciliation_evidence", "账本更正须保存原始依据及独立复核记录。")
    if not isinstance(evidence["source_refs"], list) or not evidence["source_refs"] or any(not isinstance(value, str) or not value.strip() for value in evidence["source_refs"]):
        _fail("reconciliation_evidence", "账本更正原始依据不能为空。")
    review = evidence["independent_review"]
    if not isinstance(review, dict) or set(review) != {"reviewer", "reference", "conclusion"} or any(not isinstance(value, str) or not value.strip() for value in review.values()):
        _fail("reconciliation_review", "须明确独立复核者、复核记录和结论，不能仅勾选已复核。")
    affected = request["affected_event_ids"]
    if not isinstance(affected, list) or not affected or any(not isinstance(value, str) or not value for value in affected) or len(affected) != len(set(affected)):
        _fail("reconciliation_events", "须列出不重复的受影响旧账户事件。")
    day = iso_date(request["effective_date"])
    if account.get("latest_balance_date") and day < account["latest_balance_date"]:
        _fail("reconciliation_date", "账本更正必须追加到当前业务日期，不能倒写旧日期。")
    if any(lot["buy_date"] > day for lot in account["lots"]):
        _fail("reconciliation_date", "更正生效日期不能早于账户已有持仓。")
    if account["pending_sells"] or any(order["status"] in {"pending", "unknown"}
        for plan in account["active_plans"].values() for order in plan["orders"]):
        _fail("reconciliation_pending", "账户仍有未执行或待卖指令，须先完成或明确失效后才能更正。")
    changes = request["adjustments"]
    if not isinstance(changes, dict) or set(changes) != {"cash_delta", "receivables", "lots"} or not isinstance(changes["receivables"], list) or not isinstance(changes["lots"], list):
        _fail("reconciliation_adjustments", "更正差额须分别列明现金、现有应收和现有批次。")
    def amount(value):
        exact = decimal(value)
        if money(exact) != exact:
            _fail("reconciliation_precision", "账本更正金额须精确到分，不能隐含舍入。")
        return money(exact)
    state = deepcopy(account)
    cash_delta = amount(changes["cash_delta"])
    cash = money(state["cash"]) + cash_delta
    if cash < 0:
        _fail("reconciliation_negative", "更正后现金不能为负数。")
    state["cash"] = str(cash)
    changed = cash_delta != 0
    seen = set()
    for item in changes["receivables"]:
        if not isinstance(item, dict) or set(item) != {"entitlement_event_id", "original_amount_delta", "remaining_amount_delta"}:
            _fail("reconciliation_receivable", "应收更正须明确已有权益事件及原额、未付额差额。")
        identity = _text(item["entitlement_event_id"], "应收权益身份")
        if identity in seen or identity not in state["receivables"]:
            _fail("reconciliation_receivable", "应收更正重复或引用不存在的权益；新增权益须使用独立来源事件。")
        seen.add(identity); receivable = state["receivables"][identity]
        original_delta, remaining_delta = amount(item["original_amount_delta"]), amount(item["remaining_amount_delta"])
        original = money(receivable["original_amount"]) + original_delta
        remaining = money(receivable["remaining_amount"]) + remaining_delta
        if original < 0 or remaining < 0 or remaining > original:
            _fail("reconciliation_receivable", "更正后应收总额和未付额必须非负，未付额不能超过总额。")
        receivable.update(original_amount=str(original), remaining_amount=str(remaining))
        changed = changed or original_delta != 0 or remaining_delta != 0
    seen = set(); lots = {lot["lot_id"]: lot for lot in state["lots"]}
    for item in changes["lots"]:
        if not isinstance(item, dict) or set(item) != {"lot_id", "quantity_delta", "cost_delta"} or type(item["quantity_delta"]) is not int:
            _fail("reconciliation_lot", "批次更正只接受已有批次的整数股份差额和成本差额。")
        identity = _text(item["lot_id"], "批次身份")
        if identity in seen or identity not in lots:
            _fail("reconciliation_lot", "更正批次重复或不存在；不能通过余额更正新增成交批次。")
        seen.add(identity); held = lots[identity]; cost_delta = amount(item["cost_delta"])
        quantity, cost = held["quantity"] + item["quantity_delta"], money(held["cost"]) + cost_delta
        if quantity < 0 or cost < 0 or (quantity == 0 and cost != 0):
            _fail("reconciliation_negative", "更正后股份和成本不能为负；股份归零时成本也须归零。")
        held.update(quantity=quantity, cost=str(cost))
        changed = changed or item["quantity_delta"] != 0 or cost_delta != 0
    if not changed:
        _fail("reconciliation_empty", "账本更正没有任何差额。")
    state["lots"] = [lot for lot in state["lots"] if lot["quantity"]]
    state.update(latest_balance_date=day, last_reconciliation_date=day)
    return state


def reconcile_account(store, account_id, *, business_event_id, expected, adjustments, effective_date,
                      affected_event_ids, reason, evidence, _runtime=None):
    """Append a reviewed balance correction; service requires paused activation.

    This never edits fills, creates a new lot, changes strategy versions, revives
    an order or activates an account. Source truth remains a reviewer obligation.
    """
    request = deepcopy({"expected": expected, "adjustments": adjustments, "effective_date": effective_date,
                        "affected_event_ids": affected_event_ids, "reason": reason, "evidence": evidence})
    runtime = _runtime or _Runtime(); now = _runtime_stamp(runtime)
    with store.freeze(), store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        old = _operation(db, account_id, business_event_id, "reconcile_account", request)
        if old:
            return old["result"]
        prior = _account(db, account_id)
        state = _reconciliation_state(prior, request)
        if prior["mode"] == "live" and effective_date > now.date().isoformat():
            _fail("reconciliation_date", "正式账户不能提前更正尚未发生的未来账目。")
        for identity in affected_event_ids:
            try:
                event = _read(db, identity, "v04_account_event")
            except KeyError:
                _fail("reconciliation_events", "更正引用的旧账户事件不存在。")
            if event["account_id"] != account_id or event["sequence"] > prior["revision"]:
                _fail("reconciliation_events", "更正只能引用本账户已经发生的事件。")
        state = _append(db, state, "ledger_reconciled", business_event_id, request, now)
        result = {"status": "reconciled_requires_reactivation", "event_id": state["last_event_id"], "account": _plain(state)}
        _save_operation(db, account_id, business_event_id, "reconcile_account", request, result, now)
        runtime.fault("before_reconciliation_commit")
    return result


def configure_account(store, account_id, execution_config, *, business_event_id, effective_date, _runtime=None):
    """Append a dated configuration change; old orders retain their own costs."""
    config = _config(execution_config); iso_date(effective_date)
    request = {"execution_config": config, "effective_date": effective_date}
    now = _runtime_stamp(_runtime or _Runtime())
    with store.freeze(), store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        account = _account(db, account_id)
        old = _operation(db, account_id, business_event_id, "configure_account", request)
        if old:
            return old["result"]
        if any(plan["execute_date"] >= effective_date and plan["status"] in {"effective", "waiting_commit_proof"}
               and any(order["status"] in {"pending", "unknown"} for order in plan["orders"]) for plan in account["active_plans"].values()):
            _fail("configuration_reserved", "该生效日或以后已有冻结指令，需先完成或明确失效，再变更执行配置。")
        if any(value and effective_date < value for value in (account.get("latest_balance_date"), account.get("execution_config_effective_date"))):
            _fail("configuration_order", "执行配置不能逆序生效或改写已推进日期。")
        previous = account["execution_config"]
        account.update(execution_config=config, execution_config_effective_date=effective_date)
        account = _append(db, account, "execution_configured", business_event_id, {**request, "previous_execution_config": previous}, now)
        result = {"status": "configured", "event_id": account["last_event_id"], "account": _plain(account)}
        _save_operation(db, account_id, business_event_id, "configure_account", request, result, now)
    return result


def migrate_lots(store, account_id, lot_ids, target_strategy_version, target_exit_version, *,
                 business_event_id, effective_date, reason, evidence, _runtime=None):
    """Explicitly rebind named held lots while preserving prior event snapshots."""
    if not isinstance(lot_ids, list) or not lot_ids or len(lot_ids) != len(set(lot_ids)):
        _fail("migration_lots", "显式版本迁移必须列出不重复的具体持仓批次。")
    for identity in lot_ids:
        _text(identity, "迁移批次")
    _text(target_strategy_version, "目标策略版本"); _text(target_exit_version, "目标退出版本")
    _text(reason, "迁移原因"); iso_date(effective_date)
    if not isinstance(evidence, dict) or not evidence:
        _fail("migration_evidence", "显式版本迁移须保存用户确认及版本比较依据。")
    request = {"lot_ids": lot_ids, "target_strategy_version": target_strategy_version, "target_exit_version": target_exit_version,
               "effective_date": effective_date, "reason": reason, "evidence": evidence}
    now = _runtime_stamp(_runtime or _Runtime())
    with store.freeze(), store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        account = _account(db, account_id)
        old = _operation(db, account_id, business_event_id, "migrate_lots", request)
        if old:
            return old["result"]
        for version in (target_strategy_version, target_exit_version):
            try:
                definition = _read(db, "v04-strategy-" + version, "v04_strategy")["definition"]
            except KeyError:
                _fail("migration_version", "目标策略或退出版本尚未保存。")
            if definition.get("version") != version or definition.get("family_id") != account["strategy_family_id"]:
                _fail("migration_family", "目标版本与账户策略家族不一致。")
        selected = [lot for lot in account["lots"] if lot["lot_id"] in lot_ids]
        if len(selected) != len(lot_ids):
            _fail("migration_lots", "部分指定批次不存在或已经卖完。")
        if account.get("latest_balance_date") and effective_date < account["latest_balance_date"]:
            _fail("migration_date", "不能把批次版本迁移倒写到已推进的账户日期之前。")
        if any(effective_date < lot["buy_date"] for lot in selected) or (account["mode"] == "live" and effective_date > now.date().isoformat()):
            _fail("migration_date", "批次迁移不能早于实际买入，也不能在正式账户提前启用未来版本。")
        securities = {lot["security_id"] for lot in selected}
        if any(order["security_id"] in securities for order in account["pending_sells"].values()) or any(
            order["security_id"] in securities and order["status"] in {"pending", "unknown"}
            for plan in account["active_plans"].values() for order in plan["orders"]):
            _fail("migration_pending_order", "该股票仍有有效待卖或冻结指令，须先完成或明确失效，不能同时改写其持仓版本。")
        for lot in selected:
            history = {"from_strategy_version": lot["strategy_version"], "from_exit_version": lot["exit_version"],
                       "to_strategy_version": target_strategy_version, "to_exit_version": target_exit_version,
                       "effective_date": effective_date, "business_event_id": business_event_id, "reason": reason, "evidence": deepcopy(evidence)}
            lot.setdefault("binding_history", []).append(history)
            lot.update(strategy_version=target_strategy_version, exit_version=target_exit_version, binding_effective_date=effective_date)
        account["latest_balance_date"] = effective_date
        account = _append(db, account, "lot_versions_migrated", business_event_id, request, now)
        result = {"status": "migrated", "lot_ids": lot_ids, "event_id": account["last_event_id"], "account": _plain(account)}
        _save_operation(db, account_id, business_event_id, "migrate_lots", request, result, now)
    return result


def _plan_result(db, account, plan_id):
    plan = _read(db, plan_id, "v04_plan")
    active = account["active_plans"].get(plan_id)
    if active:
        return {**plan, "status": active["status"], "commit_proof": active.get("commit_proof"), "account_revision": account["revision"]}
    events = db.execute("SELECT id FROM documents WHERE kind='v04_plan_status' AND json_extract(payload,'$.plan_id')=? ORDER BY created_at DESC,id DESC", (plan_id,)).fetchall()
    if events:
        status = _read(db, events[0][0], "v04_plan_status")
        return {**plan, "status": status["status"], "commit_proof": status.get("commit_proof"), "account_revision": account["revision"]}
    _fail("record_integrity", "计划缺少发布状态。")


def _status(db, plan_id, status, proof, at):
    payload = {"schema_version": SCHEMA, "plan_id": plan_id, "status": status, "commit_proof": proof, "recorded_at": at.isoformat()}
    _write(db, "v04-plan-status-" + digest(payload), "v04_plan_status", payload, at)


def _prove(store, account_id, plan_id, runtime, *, earliest=None):
    observed = _runtime_stamp(runtime)
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        account = _account(db, account_id)
        active = account["active_plans"].get(plan_id)
        if not active or active["status"] != "waiting_commit_proof":
            return _plan_result(db, account, plan_id)
        rollback = (earliest is not None and observed < earliest) or (account.get("last_clock") and observed < _stamp(account["last_clock"]))
        deadline = _cutoff(active["signal_date"], 23, 0)
        valid = account["mode"] == "historical_replay" or (not rollback and observed <= deadline)
        status = "effective" if valid else "expired_unproved" if not rollback else "clock_unverified"
        proof = {"submission_kind": "historical_replay" if account["mode"] == "historical_replay" else "commit_upper_bound",
                 "submitted_at_upper_bound": observed.isoformat() if account["mode"] == "live" and not rollback else None,
                 "historical_business_time": active["signal_date"] + "T23:00:00+08:00" if account["mode"] == "historical_replay" else None,
                 "proof_recorded_at": _runtime_stamp(runtime).isoformat(), "plan_sha256": active["plan_sha256"],
                 "reason": None if valid else "clock_rollback" if rollback else "no_commit_proof_before_deadline"}
        active.update(status=status, commit_proof=proof)
        if valid:
            for prior in account["active_plans"].values():
                for order in prior["orders"]:
                    if order["order_id"] in active.get("cancel_buy_order_ids", []):
                        order.update(status="cancelled", reason="exit_priority")
        if not valid:
            # Cancellation is permanent; later retries cannot certify this plan.
            account["active_plans"].pop(plan_id)
        at = _stamp(proof["proof_recorded_at"])
        if rollback:
            # Preserve the prior trusted clock when recording a failed clock probe.
            at = max(at, _stamp(account["last_clock"]))
        account = _append(db, account, "plan_commit_proof", "proof:" + plan_id, {"plan_id": plan_id, "status": status, "proof": proof}, at)
        _status(db, plan_id, status, proof, at)
        runtime.fault("before_proof_commit")
    return {**_read_plan(store, plan_id), "status": status, "commit_proof": proof, "account_revision": account["revision"]}


def _read_plan(store, plan_id):
    with store.connect() as db:
        return _read(db, plan_id, "v04_plan")


def publish_plan(store, draft, *, business_event_id, _runtime=None):
    runtime = _runtime or _Runtime()
    entered = _runtime_stamp(runtime)
    if not isinstance(draft, dict) or draft.get("schema_version") != SCHEMA or not isinstance(draft.get("request"), dict):
        _fail("draft", "计划草稿格式无效。")
    account_id = _text(draft.get("account_id"), "账户身份")
    request = {"account_id": account_id, "request": draft["request"]}
    with store.freeze():
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            account = _account(db, account_id)
            old = _operation(db, account_id, business_event_id, "publish_plan", request)
            if old:
                plan_id = old["result"]["plan_id"]
            else:
                if any(value["status"] == "waiting_commit_proof" for value in account["active_plans"].values()):
                    _fail("publication_unproved", "先核查已有未完成提交证明，再发布新产出。")
                now = _runtime_stamp(runtime)
                if now < entered:
                    _fail("clock_rollback", "等待发布锁期间服务器时钟回拨。")
                if account["mode"] == "live" and now > _cutoff(draft["request"]["signal_date"], 23, 0):
                    _fail("publication_late", "实际提交已超过 23:00，不能正式补发新买入或新退出。")
                if account["mode"] == "live" and now < _cutoff(draft["request"]["signal_date"]):
                    _fail("publication_early", "正式计划须在信号日 21:30 输入冻结后发布，不能提前使用未来资料。")
                prepared = freeze_plan(account, **draft["request"])
                plan_id = "v04-plan-" + digest([account_id, business_event_id, prepared])
                orders = [{**order, "order_id": plan_id + ":" + str(i), "signal_date": prepared["signal_date"],
                           "execute_date": prepared["execute_date"], "plan_id": plan_id} for i, order in enumerate(prepared["orders"])]
                plan = {**prepared, "plan_id": plan_id, "orders": orders, "business_event_id": business_event_id,
                        "status": "waiting_commit_proof", "calculation_completed_at": now.isoformat()}
                _write(db, plan_id, "v04_plan", plan, now)
                account["frozen_days"][prepared["execute_date"]] = deepcopy(prepared["baseline"])
                account["active_plans"][plan_id] = {"plan_id": plan_id, "plan_sha256": digest(plan),
                    "signal_date": prepared["signal_date"], "execute_date": prepared["execute_date"], "orders": orders,
                    "status": "waiting_commit_proof", "execution_config": prepared["execution_config"],
                    "cancel_buy_order_ids": prepared["cancel_buy_order_ids"]}
                account = _append(db, account, "plan_staged", business_event_id, {"plan_id": plan_id, "cancelled_buy_order_ids": prepared["cancel_buy_order_ids"]}, now)
                _status(db, plan_id, "waiting_commit_proof", None, now)
                _save_operation(db, account_id, business_event_id, "publish_plan", request, {"plan_id": plan_id}, now)
                runtime.fault("before_plan_commit")
        runtime.fault("after_plan_commit")
        return _prove(store, account_id, plan_id, runtime, earliest=entered)


def recover_publications(store, account_id, *, _runtime=None):
    runtime = _runtime or _Runtime()
    with store.freeze():
        with store.connect() as db:
            account = _account(db, account_id)
        result = []
        for plan_id, plan in list(account["active_plans"].items()):
            if plan["status"] == "waiting_commit_proof":
                result.append(_prove(store, account_id, plan_id, runtime))
        return result


def _execution_rule(order, row, *, formal=False, now=None):
    original = _rule(order["rule"])
    day = iso_date(row["date"])
    carrying = day > order["execute_date"]
    if row.get("rule") is None:
        return (None, "execution_rule_missing_for_later_date") if carrying else (original, None)
    try:
        actual = _rule(row["rule"])
    except ResearchBlocked:
        return None, "execution_rule_invalid"
    frozen, current = _plain(asdict(original)), _plain(asdict(actual))
    changed = {key for key in frozen if frozen[key] != current[key]}
    if changed or carrying or row.get("rule_evidence") is not None:
        evidence = row.get("rule_evidence")
        if not isinstance(evidence, dict):
            return None, "execution_rule_change_evidence_missing"
        try:
            start, end = iso_date(evidence["effective_from"]), iso_date(evidence.get("effective_to") or "9999-12-31")
            refs = evidence["source_refs"]
            historical = evidence.get("historical_availability")
            historical_available = (not formal and evidence.get("purpose") == "historical_reconstruction" and isinstance(historical, dict)
                and historical.get("kind") == "official_rule_date_reconstruction" and historical.get("contemporaneous_capture") is False
                and iso_date(historical.get("announced_no_later_than_date")) < day)
            available = historical_available if evidence.get("known_at") is None else _stamp(evidence["known_at"]) <= _cutoff(day, 9, 30)
            if (not start <= day <= end or not available
                    or not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref.strip() for ref in refs)):
                return None, "execution_rule_not_verified_for_date"
            if formal and any(evidence.get(key, row.get(key)) is None or _stamp(evidence.get(key, row.get(key))) > now
                              for key in ("acquired_at", "validated_at")):
                return None, "execution_rule_not_available_at_computation"
        except (KeyError, TypeError, ValueError):
            return None, "execution_rule_evidence_invalid"
        fee_fields = {"identity", "stamp_tax_sell", "transfer_fee", "transfer_basis", "transfer_minimum", "face_value"}
        # A dated per-order ceiling does not change share units or the frozen
        # buy quantity. _execution_market still checks that quantity against
        # the actual ceiling; only pending sells may use the split path.
        adaptable = fee_fields | {"max_order_quantity"}
        if changed - adaptable:
            return None, "execution_quantity_or_trading_unit_changed_requires_adjustment"
    return actual, None


def _execution_market(order, row, config, *, formal=False, now=None, target_at_open=False):
    if not isinstance(row, dict) or row.get("suspended") is None:
        return "unknown", "opening_market_missing", None
    if row.get("corporate_action_pending") or row.get("share_unit_changed"):
        return "unknown", "corporate_action_requires_verified_adjustment", None
    if type(row["suspended"]) is not bool:
        return "unknown", "suspension_state_unknown", None
    # A verified halt has no executable opening price. Requiring a price
    # before recognizing that state would turn a known no-fill into unknown.
    if row["suspended"] is True or row.get("opening_blocked") is True:
        return "rejected", "opening_suspended", None
    if row.get("no_opening_print_source"):
        return "rejected", "no_recorded_opening_liquidity", None
    if "opening_blocked" in row and type(row["opening_blocked"]) is not bool:
        return "unknown", "opening_suspension_time_unknown", None
    if row.get("open") is None:
        return "unknown", "opening_market_missing", None
    try:
        iso_date(row.get("date"))
    except ResearchBlocked:
        return "unknown", "opening_date_missing_or_invalid", None
    rule, problem = _execution_rule(order, row, formal=formal, now=now)
    if problem:
        return "unknown", problem, None
    opening = decimal(row["open"])
    if opening <= 0:
        return "unknown", "opening_price_invalid", None
    side = order["side"]
    if side == "buy":
        if order.get("buy_open_min") is not None and opening < decimal(order["buy_open_min"]):
            return "rejected", "below_frozen_open_min", None
        if order.get("buy_open_max") is not None and opening > decimal(order["buy_open_max"]):
            return "rejected", "above_frozen_open_max", None
    slip = decimal(config["slippage_bps"]) / 10000
    raw = opening * (1 + slip if side == "buy" else 1 - slip)
    # Conservative rounding (U-04): the tick grid must never improve the price
    # for the account.  A buyer rounds the slipped price up, a seller rounds it
    # down, so a 15bp slip can no longer be swallowed by half-up rounding.
    # The nearest-tick simulator profile resolves exact half ticks to even.
    # Retained native observations include 60.045 -> 60.04 and 20.015 -> 20.02.
    quoting = (ROUND_HALF_EVEN if config.get("price_rounding") == "nearest" else
               ROUND_CEILING if side == "buy" else ROUND_FLOOR)
    price = (raw / rule.price_tick).quantize(Decimal(1), rounding=quoting) * rule.price_tick
    if price <= 0:
        return "rejected", "non_positive_fill_price", None
    if row.get("price_limit_status") != "unlimited" and (row.get("limit_up") is None or row.get("limit_down") is None):
        return "unknown", "opening_price_limits_missing", None
    up = decimal(row["limit_up"]) if row.get("limit_up") is not None else None
    down = decimal(row["limit_down"]) if row.get("limit_down") is not None else None
    if up is not None and side == "buy" and (opening >= up or price > up):
        return "rejected", "limit_up_no_queue_evidence", None
    if down is not None and side == "sell" and (opening <= down or price < down):
        return "rejected", "limit_down_no_queue_evidence", None
    if side == "buy" and not target_at_open and (price > decimal(order["upper_price"]) or (order.get("lower_price") is not None and price < decimal(order["lower_price"]))):
        return "rejected", "outside_frozen_price_condition", None
    quantity = order["quantity"]
    if rule.max_order_quantity is not None and quantity > rule.max_order_quantity:
        return "unknown", "execution_order_exceeds_maximum", None
    notional, fees, debit = _fees(rule, side, price, quantity, config)
    if side == "buy" and not target_at_open and debit > money(order["reserve"]):
        return "rejected", "frozen_reserve_insufficient", None
    return "filled", None, {"rule": rule, "rule_evidence": deepcopy(row.get("rule_evidence")),
        "open_price": opening, "price": price, "notional": notional, "fees": fees, "debit": debit}


def execute_open(store, account_id, execute_date, market_by_sid, *, business_event_id, _runtime=None):
    """Settle only frozen orders. Unknown data remain retryable for this same E."""
    iso_date(execute_date)
    if not isinstance(market_by_sid, dict):
        _fail("opening_market", "开盘行情必须是证券映射。")
    runtime = _runtime or _Runtime(); now = _runtime_stamp(runtime)
    request = {"execute_date": execute_date, "market_by_sid": _plain(market_by_sid)}
    with store.freeze(), store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        account = _account(db, account_id)
        old = _operation(db, account_id, business_event_id, "execute_open", request)
        if old:
            return old["result"]
        if execute_date in account.get("tax_days", {}):
            _fail("execution_tax_day_closed", "该日已完成收盘税务结算；迟到成交须走明确更正，不能重开同日账本。")
        if account["mode"] == "live" and now < _cutoff(execute_date, 9, 30):
            _fail("execution_future", "实际开盘尚未发生，不能提前记模拟成交。")
        if account.get("last_execute_date") and execute_date < account["last_execute_date"]:
            _fail("execution_order", "账户已经处理更晚日期，不能逆序追加成交。")
        if account.get("latest_balance_date") and execute_date < account["latest_balance_date"]:
            _fail("execution_future_balance", "账户已包含更晚日期资金或股份事件，不能用于较早开盘记账。")
        active = [plan for plan in account["active_plans"].values() if plan["execute_date"] == execute_date and plan["status"] == "effective"]
        waiting = [plan for plan in account["active_plans"].values() if plan["execute_date"] <= execute_date and plan["status"] == "waiting_commit_proof"]
        if waiting:
            _fail("publication_unproved", "存在未证明及时提交的计划，先核查恢复结果，不能执行。")
        stale_orders = [order for plan in account["active_plans"].values() if plan["execute_date"] < execute_date for order in plan["orders"] if order["status"] in {"pending", "unknown"}]
        if stale_orders:
            _fail("earlier_execution_unknown", "此前开盘成交仍无法判断，不能跳过后继续记账。")
        orders = []
        # Obligations cannot be filled twice in repeated data-completion calls.
        for order in account["pending_sells"].values():
            if order.get("last_attempt_date") != execute_date or order.get("last_attempt_status") == "unknown":
                orders.append((order, order["execution_config"]))
        for plan in active:
            for order in plan["orders"]:
                if order["status"] in {"pending", "unknown"}:
                    orders.append((order, plan["execution_config"]))
        orders.sort(key=lambda pair: (pair[0]["side"] == "buy", pair[0].get("priority", 0), pair[0]["order_id"]))
        order_splits, executable_orders = [], []
        for order, config in orders:
            row = market_by_sid.get(order["security_id"])
            actual, problem = ((None, None) if order["side"] != "sell" or not row or row.get("date") != execute_date
                               else _execution_rule(order, row, formal=account["mode"] == "live", now=now))
            if problem or actual is None or actual.max_order_quantity is None or order["quantity"] <= actual.max_order_quantity:
                executable_orders.append((order, config))
                continue
            lot = next((item for item in account["lots"] if item["lot_id"] == order["lot_id"]), None)
            if lot is None:
                _fail("sell_shares", "待卖义务对应的持仓已不存在。")
            pieces = actual.split_sell(order["quantity"], lot["quantity"])
            children = []
            for index, amount in enumerate(pieces):
                child = deepcopy(order)
                child.update(order_id=order["order_id"] + ":split:" + digest([execute_date, index, amount])[:16],
                             quantity=amount, split_from_order_id=order["order_id"],
                             split_effective_date=execute_date, exit_target_quantity=order["quantity"],
                             split_index=index, split_count=len(pieces), status="pending")
                children.append(child)
                executable_orders.append((child, config))
            if order["order_id"] in account["pending_sells"]:
                del account["pending_sells"][order["order_id"]]
                account["pending_sells"].update({child["order_id"]: child for child in children})
            else:
                for plan in active:
                    if any(item is order for item in plan["orders"]):
                        plan["orders"].extend(children)
                        break
            order["status"] = "split_for_execution_limit"
            order_splits.append({"parent_order_id": order["order_id"], "target_quantity": order["quantity"],
                "rule": _plain(asdict(actual)), "rule_evidence": deepcopy(row.get("rule_evidence")),
                "children": [{"order_id": child["order_id"], "quantity": child["quantity"]} for child in children]})
        orders = executable_orders
        cash = money(account["cash"])
        opening_cash = cash
        fills, outcomes = [], []
        for order, config in orders:
            sid, side = order["security_id"], order["side"]
            row = market_by_sid.get(sid)
            status, reason, calculation = _execution_market(order, row, config, formal=account["mode"] == "live", now=now)
            if any(block["security_id"] == sid and "execution" in block.get("operations", []) for block in account.get("corporate_blocks", {}).values()):
                status, reason, calculation = "unknown", "corporate_action_review_required", None
            if row and row.get("date") != execute_date:
                status, reason, calculation = "unknown", "opening_date_mismatch", None
            if account["mode"] == "live" and row:
                if any(row.get(key) is None or _stamp(row[key]) > now for key in ("known_at", "acquired_at", "validated_at")):
                    status, reason, calculation = "unknown", "opening_not_available_at_computation", None
            lot = next((item for item in account["lots"] if item["lot_id"] == order.get("lot_id")), None)
            if side == "sell" and (lot is None or lot["quantity"] < order["quantity"]):
                _fail("sell_shares", "有效卖单股份与批次账本不一致。")
            if status == "filled" and side == "sell" and lot["sellable_date"] > execute_date:
                status, reason = "rejected", "not_sellable"
            if status == "filled" and side == "buy" and calculation["debit"] > min(cash, opening_cash):
                status, reason = "rejected", "opening_frozen_cash_insufficient"
            if status == "filled":
                quantity = order["quantity"]
                if side == "buy":
                    # T+n uses an explicit calendar supplied by the data adapter;
                    # never assume n natural days means n trading days.
                    rule = calculation["rule"]
                    sellable = row.get("sellable_date")
                    if rule.t_plus == 0:
                        sellable = execute_date
                    if sellable is None or iso_date(sellable) < execute_date or (rule.t_plus > 0 and sellable <= execute_date):
                        status, reason = "unknown", "sellable_calendar_date_missing"
                    else:
                        cash -= calculation["debit"]; opening_cash -= calculation["debit"]
                        adj = row.get("adj_factor")
                        adj_known = row.get("adj_factor_known_at", row.get("adj_known_at", row.get("known_at")))
                        if adj is not None:
                            adj = str(decimal(adj)) if decimal(adj) > 0 else None
                        if (adj_known is not None and _stamp(adj_known) > _cutoff(execute_date)) or (
                            account["mode"] == "live" and (adj_known is None or _stamp(adj_known) > now)):
                            adj = None
                        new_lot = {"lot_id": "v04-lot-" + digest(order["order_id"]), "security_id": sid, "quantity": quantity,
                                   "buy_date": execute_date, "sellable_date": sellable, "fill_price": str(calculation["price"]),
                                   "cost": str(calculation["debit"]), "strategy_version": order["strategy_version"], "exit_version": order["exit_version"],
                                   "anchors": {**order.get("anchors", {}), "buy_adj_factor": adj, "buy_adj_factor_known_at": adj_known},
                                   "entry_order_id": order["order_id"], "signal_date": order["signal_date"]}
                        account["lots"].append(new_lot)
                else:
                    fees = sum(calculation["fees"].values(), ZERO)
                    if cash + calculation["notional"] < fees:
                        status, reason = "rejected", "fee_cash_insufficient"
                    else:
                        cash += calculation["notional"] - fees
                        removed = money(decimal(lot["cost"]) * quantity / lot["quantity"]) if quantity < lot["quantity"] else money(lot["cost"])
                        lot["quantity"] -= quantity; lot["cost"] = str(money(lot["cost"]) - removed)
                        account["lots"] = [item for item in account["lots"] if item["quantity"]]
                        account["pending_sells"].pop(order["order_id"], None)
                if status == "filled":
                    # One continuing order can fill on several sessions. The
                    # daily settlement permits at most one fill per order/date;
                    # retrying the same operation returns this stored identity.
                    fill = {"fill_id": "v04-fill-" + digest([account_id, execute_date, order["order_id"]]),
                            "order_id": order["order_id"], "security_id": sid, "side": side, "quantity": quantity,
                            "date": execute_date, "open_price": calculation["open_price"], "fill_price": calculation["price"],
                            "notional": calculation["notional"], "fees": calculation["fees"],
                            "execution_rule": _plain(asdict(calculation["rule"])), "rule_evidence": calculation["rule_evidence"],
                            "lot_id": new_lot["lot_id"] if side == "buy" else order["lot_id"],
                            "strategy_version": order["strategy_version"], "exit_version": order["exit_version"]}
                    if order.get("split_from_order_id"):
                        fill["split_from_order_id"] = order["split_from_order_id"]
                    if side == "sell":
                        fill.update(cost_basis_released=str(removed), buy_date=lot["buy_date"],
                                    realized_price_pnl=str(calculation["notional"] - fees - removed))
                    fills.append(_plain(fill))
            if side == "sell" and status in {"unknown", "rejected"}:
                obligation = deepcopy(order)
                obligation.update(status="pending", execution_config=deepcopy(config), last_attempt_date=execute_date, last_attempt_status=status, last_attempt_reason=reason)
                account["pending_sells"][order["order_id"]] = obligation
                # The obligation now owns the reservation, not both containers.
                order.update(status="pending_sell_transferred", last_attempt_date=execute_date)
            else:
                order.update(status=status, execution_date=execute_date, execution_reason=reason)
            outcomes.append({"order_id": order["order_id"], "security_id": sid, "side": side, "status": status, "reason": reason})
        account["cash"] = str(cash)
        account["last_execute_date"] = execute_date
        account["latest_balance_date"] = execute_date
        for plan_id, plan in list(account["active_plans"].items()):
            if plan["execute_date"] <= execute_date and plan["status"] == "effective" and all(order["status"] not in {"pending", "unknown"} for order in plan["orders"]):
                _status(db, plan_id, "executed", plan.get("commit_proof"), now)
                del account["active_plans"][plan_id]
        active_dates = {plan["execute_date"] for plan in account["active_plans"].values()}
        account["frozen_days"] = {day: value for day, value in account["frozen_days"].items() if day in active_dates}
        account = _append(db, account, "opening_execution", business_event_id,
                          {"execute_date": execute_date, "fills": fills, "outcomes": outcomes, "order_splits": order_splits}, now)
        result = {"schema_version": SCHEMA, "status": "partial_unknown" if any(row["status"] == "unknown" for row in outcomes) else "completed",
                  "event_id": account["last_event_id"], "account_id": account_id, "execute_date": execute_date,
                  "fills": fills, "outcomes": outcomes, "order_splits": order_splits,
                  "account": _plain(account), "computed_at": now.isoformat(),
                  "simulation_time": execute_date + "T09:30:00+08:00", "real_time_execution_claimed": False}
        _save_operation(db, account_id, business_event_id, "execute_open", request, result, now)
        runtime.fault("before_execution_commit")
    return result


def invalidate_orders(store, account_id, order_ids, *, business_event_id, reason, evidence, _runtime=None):
    _text(reason, "纠错原因")
    if not isinstance(evidence, dict) or not evidence:
        _fail("correction_evidence", "确定错误必须附原始依据。")
    if not isinstance(order_ids, list) or not order_ids or len(order_ids) != len(set(order_ids)):
        _fail("correction_orders", "需指定不重复的受影响指令。")
    now = _runtime_stamp(_runtime or _Runtime())
    request = {"order_ids": order_ids, "reason": reason, "evidence": evidence}
    with store.freeze(), store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        account = _account(db, account_id)
        old = _operation(db, account_id, business_event_id, "invalidate_orders", request)
        if old:
            return old["result"]
        found = set()
        for order_id in order_ids:
            if order_id in account["pending_sells"]:
                account["pending_sells"].pop(order_id); found.add(order_id)
        for plan in account["active_plans"].values():
            for order in plan["orders"]:
                if order["order_id"] in order_ids and order["status"] in {"pending", "unknown", "pending_sell_transferred"}:
                    order.update(status="invalidated", invalidation_reason=reason); found.add(order["order_id"])
        if found != set(order_ids):
            _fail("correction_orders", "部分指令不存在、已经成交或已经失效；不能静默改历史。")
        account = _append(db, account, "orders_invalidated", business_event_id, request, now)
        result = {"status": "invalidated", "order_ids": order_ids, "event_id": account["last_event_id"], "account": _plain(account)}
        _save_operation(db, account_id, business_event_id, "invalidate_orders", request, result, now)
    return result


def record_account_event(store, account_id, event, *, business_event_id, _runtime=None):
    """Internal verified corporate-event adapter; not an arbitrary balance API.

    Cash dividends name the entitlement quantity and explicit amount per share.
    Bonus/split events name exact lots and sellable dates. Unresolved mechanical
    adjustment of an outstanding plan is blocked instead of guessed.
    """
    if not isinstance(event, dict) or event.get("kind") not in {"cash_dividend", "cash_dividend_entitlement", "cash_dividend_payment", "bonus_shares", "split", "corporate_action_stage"}:
        _fail("account_event", "只支持有来源的分红权益确认、分红到账、送股和拆并股。")
    _text(event.get("event_id"), "公司事件身份")
    if not isinstance(event.get("source_refs"), list) or not event["source_refs"]:
        _fail("account_event_source", "公司事件缺少原始来源。")
    day = iso_date(event.get("date")); sid = _text(event.get("security_id"), "证券身份")
    now = _runtime_stamp(_runtime or _Runtime())
    with store.freeze(), store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        account = _account(db, account_id)
        old = _operation(db, account_id, business_event_id, "account_event", event)
        if old:
            return old["result"]
        # The corporate event id is another idempotency boundary: changing a
        # task or business key must not pay a dividend twice.
        identity = "v04-corporate-" + digest([account_id, event["event_id"]])
        try:
            recorded = _read(db, identity, "v04_corporate_event")
        except KeyError:
            recorded = None
        if recorded:
            if recorded["event"] != event:
                _fail("idempotency_conflict", "同一公司事件内容冲突。")
            return {"status": "already_recorded", "event_id": recorded["account_event_id"], "account": _plain(account)}
        if account["mode"] == "live" and day > now.date().isoformat():
            _fail("account_event_future", "公司事件尚未发生，不能提前增加可用资金或股份。")
        if account.get("latest_balance_date") and day < account["latest_balance_date"]:
            _fail("account_event_order", "账户已推进到更晚日期，历史漏记应走显式纠错，不能逆序追加普通权益事件。")
        if event["kind"] == "corporate_action_stage":
            from .v04_corporate_ledger import transition
            if event.get("stage") in {"register", "resolve_issue", "tax_close"} or event.get("source_issue") is not None:
                from .v04_corporate import validate_stage_evidence
                from .v04_runtime_history import account_events
                journal = account_events(store, account_id, db=db)
                validate_stage_evidence(journal, event, account_id=account_id)
            account = transition(account, event)
            details = {"event": event}
        elif event["kind"] in {"cash_dividend", "cash_dividend_entitlement"}:
            quantity = integer(event.get("entitlement_quantity"), "已登记权益股数", 0)
            per_share = decimal(event.get("cash_per_share"))
            if per_share < 0 or not event.get("entitlement_source"):
                _fail("account_event_entitlement", "现金股息须明确非负每股金额和股权登记依据。")
            amount = money(per_share * quantity)
            if event["kind"] == "cash_dividend_entitlement":
                account["receivables"][event["event_id"]] = {"security_id": sid, "entitlement_date": day,
                    "original_amount": str(amount), "remaining_amount": str(amount), "source_refs": deepcopy(event["source_refs"]),
                    "entitlement_source": event["entitlement_source"]}
            else:
                if event.get("cash_received") is not True or not event.get("payment_source"):
                    _fail("dividend_payment_evidence", "现金分红只有明确已到账且有到账依据才能记现金；权利确认须先记应收。")
                if event.get("entitlement_event_id"):
                    _fail("dividend_payment_kind", "已有应收股息必须通过分红付款事件冲销，不能再次直接入账。")
                account["cash"] = str(money(account["cash"]) + amount)
            details = {"event": event, "amount": str(amount)}
        elif event["kind"] == "cash_dividend_payment":
            entitlement_id = _text(event.get("entitlement_event_id"), "应收权益事件")
            receivable = account["receivables"].get(entitlement_id)
            if not receivable or receivable["security_id"] != sid or day < receivable["entitlement_date"]:
                _fail("dividend_receivable", "分红付款没有对应的有效应收权益。")
            amount = money(event.get("amount"))
            if amount <= 0 or amount > money(receivable["remaining_amount"]) or not event.get("payment_source"):
                _fail("dividend_payment", "分红付款须有到账依据、为正且不超过尚未到账金额。")
            account["cash"] = str(money(account["cash"]) + amount)
            receivable["remaining_amount"] = str(money(receivable["remaining_amount"]) - amount)
            details = {"event": event, "amount": str(amount)}
        else:
            if any(order["security_id"] == sid and order["status"] in {"pending", "unknown"} for plan in account["active_plans"].values() for order in plan["orders"]) or any(order["security_id"] == sid for order in account["pending_sells"].values()):
                _fail("corporate_pending_order", "待执行指令受股份单位变更影响；机械调整尚未实现，先停止受影响执行。")
            ratio = decimal(event.get("ratio"))
            sellable = iso_date(event.get("sellable_date"))
            if ratio <= 0 or sellable < day:
                _fail("corporate_ratio", "股份比例或可卖日期无效。")
            selected = event.get("lot_ids")
            if not isinstance(selected, list) or not selected or len(selected) != len(set(selected)):
                _fail("corporate_lots", "股份事件必须明确每个受影响批次。")
            affected = [lot for lot in account["lots"] if lot["lot_id"] in selected and lot["security_id"] == sid]
            if len(affected) != len(selected):
                _fail("corporate_lots", "公司事件批次不存在或证券不匹配。")
            additions = []
            for lot in affected:
                changed = decimal(lot["quantity"]) * ratio
                if changed != changed.to_integral_value():
                    _fail("corporate_fractional", "存在零碎股但没有现金替代合同。")
                if event["kind"] == "split":
                    lot["quantity"] = int(changed); lot["sellable_date"] = max(lot["sellable_date"], sellable)
                else:
                    new = deepcopy(lot)
                    new.update(lot_id="v04-lot-" + digest([lot["lot_id"], event["event_id"]]), quantity=int(changed),
                               sellable_date=sellable, cost="0.00", corporate_origin=event["event_id"])
                    additions.append(new)
            account["lots"].extend(additions)
            details = {"event": event, "affected_lot_ids": selected}
        account["latest_balance_date"] = day
        account = _append(db, account, "corporate_event", business_event_id, details, now)
        _write(db, identity, "v04_corporate_event", {"schema_version": SCHEMA, "account_id": account_id, "event": event, "account_event_id": account["last_event_id"]}, now)
        result = {"status": "recorded", "event_id": account["last_event_id"], "account": _plain(account)}
        _save_operation(db, account_id, business_event_id, "account_event", event, result, now)
    return result


def replay_account(store, account_id):
    """Verify the immutable sequence and return the exact terminal state."""
    prefix = _prefix(account_id)
    with store.connect() as db:
        ids = [row[0] for row in db.execute("SELECT id FROM documents WHERE id>=? AND id<? ORDER BY id", (prefix, prefix + "~"))]
        previous, state = None, None
        for sequence, identity in enumerate(ids):
            event = _read(db, identity, "v04_account_event")
            if event["sequence"] != sequence or event["previous_event_id"] != previous or event["account_id"] != account_id:
                _fail("event_chain", "账户事件链断裂、重复或归属错误。")
            state = event["state"]
            if state["revision"] != sequence or state["last_event_id"] != identity:
                _fail("event_chain", "事件状态和序号不一致。")
            previous = identity
        if state is None:
            _fail("account_missing", "账户不存在。")
        return {"status": "verified_event_chain", "events": len(ids), "account": deepcopy(state)}


def validate_execution_documents(db, documents=None):
    """Read-only migration validation; all v0.4 execution records are documents.

    This validates references, the immutable event sequence, balance movements,
    quantities and version binding. It does not certify external market sources.
    Missing records or internally inconsistent, re-hashed records fail closed.
    """
    kinds = {"v04_account_event", "v04_plan", "v04_plan_status", "v04_execution_operation", "v04_corporate_event"}
    from .v04_document_graph import DocumentGraph
    docs = documents if documents is not None else DocumentGraph(db)
    if documents is None:
        for row in db.execute("SELECT id,kind FROM documents WHERE kind IN (?,?,?,?,?)", tuple(sorted(kinds))):
            docs.register(row[0], row[1], _read(db, row[0], row[1]))
    def execution_items():
        for kind in sorted(kinds):
            for identity in docs.identities(kind):
                yield identity, docs[identity]
    def require(identity, kind, account_id=None):
        item = docs.get(identity)
        if item is None or item[0] != kind or (account_id is not None and item[1].get("account_id") != account_id):
            _fail("migration_reference", "执行记录引用缺失、类型或账户归属不符。")
        return item[1]
    def check(condition, message):
        if not condition:
            _fail("migration_integrity", message)
    groups, plans, orders = {}, {}, {}
    for identity, (kind, value) in execution_items():
        check(value.get("schema_version") == SCHEMA, "执行记录格式版本不匹配。")
        if kind == "v04_account_event":
            groups.setdefault(value.get("account_id"), []).append(identity)
        elif kind == "v04_plan":
            check(identity == value.get("plan_id"), "计划身份不匹配。")
            plans[identity] = {key: value[key] for key in ("account_id", "execution_config")}
            _config(value["execution_config"])
            check(value["execute_date"] > value["signal_date"], "计划执行日无效。")
            for number, order in enumerate(value["orders"]):
                check(order["order_id"] == identity + ":" + str(number) and order["plan_id"] == identity, "冻结指令身份不匹配。")
                check(order["side"] in {"buy", "sell"} and integer(order["quantity"], "quantity", 1) == order["quantity"], "冻结指令股数无效。")
                check(order["signal_date"] == value["signal_date"] and order["execute_date"] == value["execute_date"], "冻结指令日期不一致。")
                rule = _rule(order["rule"])
                if order["side"] == "buy":
                    check(_fees(rule, "buy", decimal(order["upper_price"]), order["quantity"], value["execution_config"])[2] == money(order["reserve"]), "冻结买入费用预留不一致。")
                orders[order["order_id"]] = order
    effective_orders = deepcopy(orders)
    def validate_order(order, account_id):
        original = effective_orders.get(order.get("order_id"))
        check(original is not None, "账户内指令缺少冻结原件。")
        check(plans[original["plan_id"]]["account_id"] == account_id, "账户内指令引用另一账户。")
        mutable = {"status", "execution_date", "execution_reason", "last_attempt_date", "last_attempt_status", "last_attempt_reason", "invalidation_reason"}
        for key, value in original.items():
            if key in mutable or (key == "reason" and order.get("status") == "cancelled"):
                continue
            check(order.get(key) == value, "冻结指令的股份、规则或版本被改写。")
    staged, proof_events = set(), set()
    for account_id, events in groups.items():
        _text(account_id, "账户身份")
        previous, prior, filled = None, None, set()
        sorted_events = sorted(events)
        account_history = docs.history(account_id)
        for sequence, identity in enumerate(sorted_events):
            event = docs[identity][1]
            state = event["state"]
            corporate_expected = None
            if prior is not None and event["event_type"] == "corporate_event" and event["details"]["event"].get("kind") == "corporate_action_stage":
                from .v04_corporate_ledger import transition
                from .v04_corporate import validate_stage_evidence
                validate_stage_evidence(account_history[:sequence], event["details"]["event"], account_id=account_id)
                corporate_expected = transition(prior, event["details"]["event"])
                corporate_expected["latest_balance_date"] = event["details"]["event"]["date"]
                for active in corporate_expected["active_plans"].values():
                    for order in active["orders"]:
                        effective_orders[order["order_id"]] = order
                for order in corporate_expected["pending_sells"].values():
                    effective_orders[order["order_id"]] = order
            expected_id = _prefix(account_id) + f"{sequence:012d}-" + digest([event["event_type"], event["business_event_id"], event["details"]])[:16]
            check(identity == expected_id and event["sequence"] == sequence and event["previous_event_id"] == previous, "账户事件链断裂或身份不匹配。")
            check(state["account_id"] == account_id and state["revision"] == sequence and state["last_event_id"] == identity, "账户状态与事件链不匹配。")
            _config(state["execution_config"])
            check(money(state["cash"]) >= 0, "账户现金不能为负数。")
            lots = {lot["lot_id"]: _lot(lot) for lot in state["lots"]}
            check(len(lots) == len(state["lots"]), "账户持仓批次重复。")
            reserved_shares = {}
            for pending_id, order in state["pending_sells"].items():
                validate_order(order, account_id)
                check(pending_id == order["order_id"] and order["side"] == "sell", "待卖义务身份不匹配。")
                check(order["execution_config"] == plans[order["plan_id"]]["execution_config"], "待卖义务丢失原计划费用配置。")
                reserved_shares[order["lot_id"]] = reserved_shares.get(order["lot_id"], 0) + order["quantity"]
            for plan_id, active in state["active_plans"].items():
                original = require(plan_id, "v04_plan", account_id)
                check(active["plan_sha256"] == digest(original), "活动计划与冻结原件不匹配。")
                for order in active["orders"]:
                    validate_order(order, account_id)
                    if order["side"] == "sell" and order["status"] in {"pending", "unknown"}:
                        reserved_shares[order["lot_id"]] = reserved_shares.get(order["lot_id"], 0) + order["quantity"]
            check(all(lot_id in lots and quantity <= lots[lot_id]["quantity"] for lot_id, quantity in reserved_shares.items()), "待卖预留超过实际批次股份。")
            if prior is None:
                check(event["event_type"] == "account_created" and money(state["cash"]) == money(event["details"]["initial_cash"])
                      and state["lots"] == event["details"]["initial_lots"], "账户初始资金或股份不一致。")
                check(state.get("corporate_policy") == normalize_policy(event["details"].get("corporate_policy")), "账户公司行为政策与开户声明不一致。")
                if state.get("corporate_policy"):
                    from .v04_corporate_ledger import initial_tax_lots
                    check(state.get("tax_lots") == initial_tax_lots(state["lots"]), "初始税务批次与声明股份不一致。")
            else:
                check(all(state[key] == prior[key] for key in ("strategy_family_id", "mode", "evidence")), "账户固定配置被历史事件改写。")
                check(state.get("corporate_policy") == prior.get("corporate_policy"), "普通事件不能改写账户税务政策。")
                if corporate_expected is None:
                    check(all(state.get(key) == prior.get(key) for key in ("corporate_rights", "corporate_blocks", "corporate_reviews", "tax_lots", "tax_sales", "tax_days", "tax_payables", "valuation_reviews")), "普通事件改写公司行为或独立税务账本。")
                if event["event_type"] == "execution_configured":
                    check(state["execution_config"] == event["details"]["execution_config"] and prior["execution_config"] == event["details"]["previous_execution_config"]
                          and state["execution_config_effective_date"] == event["details"]["effective_date"], "执行配置变更事件不一致。")
                else:
                    check(state["execution_config"] == prior["execution_config"], "普通事件改写执行配置。")
                expected_cash = money(prior["cash"])
                expected_receivables = deepcopy(prior["receivables"])
                kind = event["event_type"]
                if kind != "ledger_reconciled":
                    check(state.get("last_reconciliation_date") == prior.get("last_reconciliation_date"), "普通事件改写了账本更正的业务日期边界。")
                prior_lots = {lot["lot_id"]: lot for lot in prior["lots"]}
                if kind != "lot_versions_migrated":
                    check(all(all(lot.get(key) == prior_lots[lot_id].get(key) for key in ("strategy_version", "exit_version", "binding_history", "binding_effective_date"))
                              for lot_id, lot in lots.items() if lot_id in prior_lots), "普通账户事件改写了旧批次版本。")
                if kind == "opening_execution":
                    expected_quantities = {lot["lot_id"]: lot["quantity"] for lot in prior["lots"]}
                    expected_costs = {lot["lot_id"]: money(lot["cost"]) for lot in prior["lots"]}
                    for fill in event["details"]["fills"]:
                        order_id = fill["order_id"]
                        check(order_id in effective_orders and order_id not in filled, "模拟成交缺少指令或重复成交。")
                        original = effective_orders[order_id]; plan = plans[original["plan_id"]]
                        check(plan["account_id"] == account_id and all(fill[key] == original[key] for key in ("side", "security_id", "quantity", "strategy_version", "exit_version")), "成交股份或版本与冻结指令不一致。")
                        check(fill["date"] == event["details"]["execute_date"], "成交日期与账本事件不一致。")
                        actual_rule = _rule(original["rule"])
                        if "execution_rule" in fill:
                            actual_rule, problem = _execution_rule(original, {"date": fill["date"], "rule": fill["execution_rule"], "rule_evidence": fill.get("rule_evidence")})
                            check(problem is None, "成交使用的当日市场制度无法核验。")
                        notional, fees, debit = _fees(actual_rule, fill["side"], decimal(fill["fill_price"]), fill["quantity"], plan["execution_config"])
                        check(money(fill["notional"]) == notional and {key: money(value) for key, value in fill["fees"].items()} == fees, "成交金额或费用计算不一致。")
                        if fill["side"] == "buy":
                            check(fill["lot_id"] == "v04-lot-" + digest(order_id), "买入批次身份不匹配。")
                            check(fill["lot_id"] in lots and all(lots[fill["lot_id"]][key] == original[key] for key in ("security_id", "strategy_version", "exit_version")), "买入批次版本绑定不匹配。")
                            expected_quantities[fill["lot_id"]] = fill["quantity"]
                            expected_costs[fill["lot_id"]] = debit
                            expected_cash -= debit
                        else:
                            check(fill["lot_id"] == original["lot_id"] and fill["lot_id"] in expected_quantities, "卖出批次不匹配。")
                            held_quantity, held_cost = expected_quantities[fill["lot_id"]], expected_costs[fill["lot_id"]]
                            released = money(held_cost * fill["quantity"] / held_quantity) if fill["quantity"] < held_quantity else held_cost
                            if {"cost_basis_released", "buy_date", "realized_price_pnl"} & fill.keys():
                                check(money(fill.get("cost_basis_released")) == released
                                      and fill.get("buy_date") == prior_lots[fill["lot_id"]]["buy_date"]
                                      and money(fill.get("realized_price_pnl")) == notional - sum(fees.values(), ZERO) - released,
                                      "卖出释放成本或已实现价差损益与当时批次不一致。")
                            expected_quantities[fill["lot_id"]] -= fill["quantity"]
                            expected_costs[fill["lot_id"]] -= released
                            expected_cash += notional - sum(fees.values(), ZERO)
                        filled.add(order_id)
                    check({key: value for key, value in expected_quantities.items() if value} == {key: lot["quantity"] for key, lot in lots.items()}, "成交前后持仓股份不守恒。")
                    check({key: value for key, value in expected_costs.items() if expected_quantities[key]} == {key: money(lot["cost"]) for key, lot in lots.items()}, "成交前后持仓成本不守恒。")
                elif kind == "corporate_event":
                    corporate = event["details"]["event"]
                    if corporate_expected is not None:
                        ignored = {"revision", "last_event_id", "last_clock"}
                        check({key: value for key, value in state.items() if key not in ignored} ==
                              {key: value for key, value in corporate_expected.items() if key not in ignored},
                              "公司行为阶段未按原件、登记快照和固定账户政策重算。")
                        expected_cash, expected_receivables = money(corporate_expected["cash"]), corporate_expected["receivables"]
                    elif corporate["kind"] == "cash_dividend":
                        check(corporate.get("cash_received") is True and bool(corporate.get("payment_source")), "现金分红缺少实际到账依据。")
                        expected_cash += money(decimal(corporate["cash_per_share"]) * integer(corporate["entitlement_quantity"], "quantity", 0))
                        check(state["lots"] == prior["lots"], "现金分红不能改写持仓股份。")
                    elif corporate["kind"] == "cash_dividend_entitlement":
                        amount = money(decimal(corporate["cash_per_share"]) * integer(corporate["entitlement_quantity"], "quantity", 0))
                        expected_receivables[corporate["event_id"]] = {"security_id": corporate["security_id"], "entitlement_date": corporate["date"],
                            "original_amount": str(amount), "remaining_amount": str(amount), "source_refs": corporate["source_refs"], "entitlement_source": corporate["entitlement_source"]}
                        check(state["lots"] == prior["lots"], "股息权益确认不能改写股份。")
                    elif corporate["kind"] == "cash_dividend_payment":
                        receivable = expected_receivables.get(corporate["entitlement_event_id"])
                        amount = money(corporate["amount"])
                        check(receivable is not None and amount > 0 and amount <= money(receivable["remaining_amount"]) and bool(corporate.get("payment_source")), "股息付款超过应收或没有依据。")
                        receivable["remaining_amount"] = str(money(receivable["remaining_amount"]) - amount)
                        expected_cash += amount
                        check(state["lots"] == prior["lots"], "股息付款不能改写股份。")
                    else:
                        expected_quantities = {lot["lot_id"]: lot["quantity"] for lot in prior["lots"]}
                        for lot_id in corporate["lot_ids"]:
                            check(lot_id in expected_quantities, "股份事件引用缺失批次。")
                            quantity = decimal(expected_quantities[lot_id]) * decimal(corporate["ratio"])
                            check(quantity == quantity.to_integral_value(), "股份事件存在未处理的零碎股。")
                            target = lot_id if corporate["kind"] == "split" else "v04-lot-" + digest([lot_id, corporate["event_id"]])
                            expected_quantities[target] = int(quantity)
                        check(expected_quantities == {key: lot["quantity"] for key, lot in lots.items()}, "股份事件前后股数不一致。")
                elif kind == "ledger_reconciled":
                    expected_state = _reconciliation_state(prior, event["details"])
                    for affected_id in event["details"]["affected_event_ids"]:
                        affected = require(affected_id, "v04_account_event", account_id)
                        check(affected["sequence"] < sequence, "账本更正引用了尚未发生的事件。")
                    if state["mode"] == "live":
                        check(event["details"]["effective_date"] <= _stamp(event["recorded_at"]).date().isoformat(), "正式账本更正提前使用未来日期。")
                    ignored = {"revision", "last_event_id", "last_clock"}
                    check({key: value for key, value in state.items() if key not in ignored} ==
                          {key: value for key, value in expected_state.items() if key not in ignored},
                          "账本更正改写了未确认字段、旧指令或持仓来源。")
                    expected_cash, expected_receivables = money(expected_state["cash"]), expected_state["receivables"]
                elif kind == "lot_versions_migrated":
                    details = event["details"]
                    expected_lots = deepcopy(prior["lots"])
                    selected = [lot for lot in expected_lots if lot["lot_id"] in details["lot_ids"]]
                    check(len(selected) == len(details["lot_ids"]), "显式版本迁移引用不存在的批次。")
                    for lot in selected:
                        history = {"from_strategy_version": lot["strategy_version"], "from_exit_version": lot["exit_version"],
                            "to_strategy_version": details["target_strategy_version"], "to_exit_version": details["target_exit_version"],
                            "effective_date": details["effective_date"], "business_event_id": event["business_event_id"], "reason": details["reason"], "evidence": details["evidence"]}
                        lot.setdefault("binding_history", []).append(history)
                        lot.update(strategy_version=details["target_strategy_version"], exit_version=details["target_exit_version"], binding_effective_date=details["effective_date"])
                    check(state["lots"] == expected_lots, "显式版本迁移修改了未确认批次或丢失旧版本历史。")
                else:
                    check(kind in {"plan_staged", "plan_commit_proof", "orders_invalidated", "execution_configured"} and state["lots"] == prior["lots"], "非成交事件改写持仓或事件类别未知。")
                check(money(state["cash"]) == expected_cash, "事件前后账户资金不守恒。")
                check(state["receivables"] == expected_receivables, "事件前后应收金额不守恒。")
            if event["event_type"] in {"plan_staged", "plan_commit_proof"}:
                plan_id = event["details"]["plan_id"]
                require(plan_id, "v04_plan", account_id)
                (staged if event["event_type"] == "plan_staged" else proof_events).add(plan_id)
            previous, prior = identity, state
    check(staged == set(plans), "冻结计划缺少对应账户提交事件。")
    for identity, (kind, value) in execution_items():
        if kind in {"v04_plan", "v04_execution_operation", "v04_corporate_event"}:
            check(value.get("account_id") in groups, "执行记录对应的账户不存在。")
        if kind == "v04_execution_operation":
            account_id = value["account_id"]; result = value["result"]
            check(identity == _operation_id(account_id, value["business_event_id"]), "重试收据身份不匹配。")
            if value["operation"] == "publish_plan":
                plan = require(result["plan_id"], "v04_plan", account_id)
                check(plan["business_event_id"] == value["business_event_id"], "重试收据与计划业务身份不符。")
            elif value["operation"] == "create_account":
                check(result["account_id"] == account_id, "开户重试收据归属不符。")
            else:
                event = require(result["event_id"], "v04_account_event", account_id)
                check(value["operation"] in {"execute_open", "invalidate_orders", "account_event", "configure_account", "migrate_lots", "reconcile_account"}
                      and event["business_event_id"] == value["business_event_id"] and result["account"] == event["state"], "重试收据与账户事件不一致。")
                if value["operation"] == "execute_open":
                    check(event["event_type"] == "opening_execution" and result["fills"] == event["details"]["fills"]
                          and result["outcomes"] == event["details"]["outcomes"] and result["execute_date"] == event["details"]["execute_date"],
                          "开盘重试收据与权威成交明细不一致。")
                elif value["operation"] == "reconcile_account":
                    check(event["event_type"] == "ledger_reconciled" and result.get("status") == "reconciled_requires_reactivation"
                          and value["request_sha256"] == digest(event["details"]), "更正重试收据与权威差额、基线或复核证据不一致。")
        elif kind == "v04_corporate_event":
            event = require(value["account_event_id"], "v04_account_event", value["account_id"])
            check(event["event_type"] == "corporate_event" and event["details"]["event"] == value["event"]
                  and identity == "v04-corporate-" + digest([value["account_id"], value["event"]["event_id"]]), "公司事件重复保护与账本不一致。")
        elif kind == "v04_plan_status":
            plan = require(value["plan_id"], "v04_plan")
            check(value["status"] in {"waiting_commit_proof", "effective", "expired_unproved", "clock_unverified", "executed"}, "发布状态未知。")
            proof = value.get("commit_proof")
            if value["status"] != "waiting_commit_proof":
                check(value["plan_id"] in proof_events and isinstance(proof, dict) and proof["plan_sha256"] == digest(plan), "发布状态缺少对应提交证明。")
            if value["status"] in {"effective", "executed"}:
                if plan["mode"] == "live":
                    check(proof["submission_kind"] == "commit_upper_bound" and _cutoff(plan["signal_date"]) <= _stamp(proof["submitted_at_upper_bound"]) <= _cutoff(plan["signal_date"], 23, 0), "正式计划没有在有效窗口提交的证明。")
                else:
                    check(proof["submission_kind"] == "historical_replay", "历史计划证据类别错误。")
    return {"status": "verified", "accounts": len(groups), "events": sum(len(value) for value in groups.values()), "plans": len(plans),
            "documents": sum(len(docs.by_kind.get(kind, ())) for kind in kinds)}
