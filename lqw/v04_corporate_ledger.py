"""Pure, independently replayable transitions for versioned corporate actions.

The strategy lot ledger and shareholder tax FIFO are deliberately separate.
No network or implicit market/tax assumption is used in this module.
"""
from copy import deepcopy
from decimal import Decimal

from .contracts import ResearchBlocked, decimal, integer, iso_date, money
from .store import digest
from .v04_corporate_policy import normalize_policy, tax_rates

ZERO = Decimal(0)


def _fail(code, message):
    raise ResearchBlocked("v04_corporate_" + code, message)


def initial_tax_lots(lots):
    return [{"tax_lot_id": "v04-tax-lot-" + digest(lot["lot_id"]), "security_id": lot["security_id"],
             "quantity": lot["quantity"], "acquisition_date": lot["buy_date"], "origin_lot_id": lot["lot_id"]}
            for lot in sorted(lots, key=lambda item: (item["buy_date"], item["lot_id"]))]


def _exact_quantity(value, message):
    result = decimal(value)
    if result < 0 or result != result.to_integral_value():
        _fail("fractional", message)
    return int(result)


def _allocated_quantity(value, allocation, identity, component):
    number = decimal(value)
    if number == number.to_integral_value():
        answer = int(number)
        if allocation and identity in allocation and allocation[identity].get(component) != answer:
            _fail("allocation_conflict", "没有零碎股的批次不能通过人工分配改变股份。")
        return answer
    supplied = allocation.get(identity, {}).get(component) if allocation else None
    if type(supplied) is not int or supplied not in {int(number), int(number) + 1}:
        _fail("fractional", "零碎股须由有来源的账户分配记录给出准确整数结果。")
    return supplied


def _same_terms(action, previous):
    if previous and previous["action"]["revision_id"] != action["revision_id"]:
        _fail("revision_conflict", "同一权益的经济条款已变更，须先完成有依据的更正。")


def _adjust_orders(account, action, transforms, event):
    """Keep original plans immutable and encode every effective order revision."""
    sid = action["security_id"]
    factor = decimal(action["retained_ratio"]) + decimal(action["bonus_ratio"])
    price_factor = decimal(action["retained_ratio"]) + decimal(action.get("price_share_change_ratio", action["bonus_ratio"]))
    if price_factor <= 0:
        _fail("adjustment_price", "公司行为的除权价格因子必须为正数。")
    cash = decimal(action.get("price_cash_per_share", action["cash_gross_per_share"]))
    collections = [plan["orders"] for plan in account["active_plans"].values()]
    collections.append(list(account["pending_sells"].values()))
    for collection in collections:
        additions = []
        for order in collection:
            if order["security_id"] != sid or order["status"] not in {"pending", "unknown"}:
                continue
            if action.get("kind") == "share_transfer" and order["side"] == "buy":
                # A later buyer has no claim on a past holder's consideration.
                # Its price, quantity and reserve are not mechanically rebased.
                continue
            if order["side"] == "buy" and iso_date(order["signal_date"]) >= action["ex_date"]:
                # This close was observed in the post-event price/share basis.
                # Discovering an older distribution later cannot rebase or
                # cancel this new-money order. Sells remain lot-driven: a
                # late share event may still transform an old held batch.
                continue
            if action["revision_id"] in [x["revision_id"] for x in order.get("corporate_adjustments", [])]:
                continue
            before = deepcopy(order)
            history = {"revision_id": action["revision_id"], "event_id": action["event_id"], "date": event["date"],
                       "source_refs": action["source_refs"], "original_order_sha256": digest(before)}
            if order["side"] == "buy":
                if action["revision_id"] not in order.get("frozen_corporate_revisions", []):
                    order.update(status="cancelled", execution_reason="corporate_event_not_in_frozen_inputs")
                elif order.get("corporate_terms_already_adjusted"):
                    # The T plan already froze quantity, price conditions and
                    # fees in E's explicit share units. Reapplying the factor
                    # would adjust the same event twice.
                    pass
                else:
                    from . import v04_execution as execution
                    quantity = _exact_quantity(decimal(order["quantity"]) * factor, "买单调整产生零碎股，须明确取消该单，不能擅自取整。")
                    rule = execution._rule(order["rule"])
                    if not rule.valid_quantity("buy", quantity, 0):
                        order.update(status="cancelled", execution_reason="corporate_adjustment_illegal_buy_unit")
                    else:
                        changes = {"quantity": quantity}
                        for key in ("reference_close", "reference_price", "upper_price", "lower_price", "buy_open_min", "buy_open_max"):
                            if order.get(key) is not None:
                                adjusted = rule.price((decimal(order[key]) - cash) / price_factor)
                                if adjusted <= 0:
                                    _fail("adjustment_price", "除权除息调整后的价格必须为正。")
                                changes[key] = str(adjusted)
                        config = account["active_plans"][order["plan_id"]]["execution_config"]
                        required = execution._fees(rule, "buy", decimal(changes["upper_price"]), quantity, config)[2]
                        if required > money(order["reserve"]):
                            order.update(status="cancelled", execution_reason="corporate_adjustment_exceeds_frozen_reserve")
                        else:
                            order.update(changes)
            elif order.get("lot_id") in transforms:
                change = transforms[order["lot_id"]]
                if order["quantity"] == change["original_quantity"]:
                    retained, bonus = change["retained_quantity"], change["bonus_quantity"]
                else:
                    retained = _exact_quantity(decimal(order["quantity"]) * decimal(action["retained_ratio"]), "部分卖单保留股份产生未确定零碎股。")
                    bonus = _exact_quantity(decimal(order["quantity"]) * decimal(action["bonus_ratio"]), "部分卖单追加股份产生未确定零碎股。")
                order["quantity"] = retained
                if bonus:
                    child = deepcopy(before)
                    child_id = "v04-corporate-order-" + digest([before["order_id"], action["event_id"]])
                    child.update(order_id=child_id, origin_order_id=before.get("origin_order_id", before["order_id"]),
                                 lot_id=change["bonus_lot_id"], quantity=bonus, status="pending")
                    child.setdefault("corporate_adjustments", []).append({**history, "component": "bonus"})
                    # The old obligation and new listed shares remain separate;
                    # delayed listing never prevents the old shares from selling.
                    if "execution_config" in before:
                        account["pending_sells"][child_id] = child
                    else:
                        additions.append(child)
            order.setdefault("corporate_adjustments", []).append({**history, "component": "retained"})
        collection.extend(additions)


def transition(prior, event):
    """Compute a complete next state; the journal adds identity/clock fields."""
    state = deepcopy(prior)
    stage = event.get("stage")
    day = iso_date(event["date"])
    policy = normalize_policy(state.get("corporate_policy"))
    if stage == "block":
        block = deepcopy(event["block"])
        if not block.get("security_id") or not block.get("reason") or not block.get("source_refs"):
            _fail("block_evidence", "人工复核项必须指明证券、原因和来源。")
        state.setdefault("corporate_blocks", {})[block["id"]] = block
        return state
    if not policy:
        _fail("policy_missing", "该账户尚未明确公司行为与税务假设。")
    if stage == "tax_close":
        return _tax_close(state, event)
    if stage == "tax_settlement":
        settle_tax(state, day)
        return state
    action = event["action"]
    from .v04_corporate import validate_actions
    validate_actions([action], {action["security_id"]: {}})
    if stage in {"review", "resolve_issue"}:
        from .v04_inputs import availability_time, cutoff, timestamp
        instant = cutoff(day)
        for source in action["sources"]:
            if (availability_time(source, source_ref=source["id"]) > instant
                    or any(not source.get(key) or timestamp(source[key]) > instant for key in ("acquired_at", "validated_at"))):
                _fail("review_future_source", "补证只能在原件实际取得并校验后应用，不能倒写到更早业务日。")
    if event.get("availability_basis") == "historical_date_reconstruction":
        historical = action.get("historical_availability")
        if state["mode"] != "historical_replay" or not historical or historical["date"] >= day:
            _fail("historical_availability", "历史日期重建只能在明确实施公告日期之后用于历史回放。")
    sid, identity = action["security_id"], action["event_id"]
    rights = state.setdefault("corporate_rights", {})
    previous = rights.get(identity)
    if stage == "resolve_issue":
        from .v04_corporate_evidence import issue_identity, issue_dates, issue_source_refs, validate_issue_completion
        issue = event.get("source_issue")
        selected, evidence = event.get("review_ids"), event.get("review_evidence")
        if not isinstance(issue, dict):
            _fail("issue_identity", "缺项补证必须绑定原始问题。")
        issue_id = issue_identity(issue)
        validate_issue_completion(issue, action)
        if (action.get("resolved_source_issue_id") != issue_id
                or (issue.get("security_id") is not None and issue["security_id"] != sid)
                or not isinstance(selected, list) or not selected or len(selected) != len(set(selected))
                or any(key not in state.get("corporate_blocks", {})
                    or state["corporate_blocks"][key].get("source_issue") != issue
                    or state["corporate_blocks"][key].get("issue_id") != issue_id
                    or state["corporate_blocks"][key]["security_id"] != sid for key in selected)):
            _fail("issue_identity", "缺项补证须点名同一证券、原件和现有核验项。")
        dates = issue_dates(issue)
        if any(dates[key] is not None and dates[key] != action[key] for key in ("record_date", "ex_date")):
            _fail("issue_date_change", "补证不能覆盖已保存的登记或除权日期。")
        if (not isinstance(evidence, dict) or not evidence.get("reason") or not evidence.get("source_refs")
                or not set(evidence["source_refs"]) <= set(action["source_refs"])
                or not set(evidence["source_refs"]) <= {source["id"] for source in action["sources"]}
                or not set(issue_source_refs(issue)) <= set(action["source_refs"])):
            _fail("issue_evidence", "缺项补证须保留原件并提供完整实施条款的新来源。")
        if previous is not None:
            _fail("issue_existing_right", "该完整事件已登记，须核对已有权益后按原事件补证或更正。")
        state = transition(state, {**event, "stage": "register"})
        if event.get("allocation") is not None:
            allocation = event["allocation"]
            if (not isinstance(allocation, dict) or set(allocation) != {"lots", "tax_lots", "source_refs", "evidence_kind"}
                    or not allocation["source_refs"] or allocation["evidence_kind"] not in {"account_statement", "simulation_assumption"}
                    or (state["mode"] == "live" and allocation["evidence_kind"] != "account_statement")):
                _fail("allocation_evidence", "股份分配须有明确原件，正式账户不能使用模拟分配。")
            state["corporate_rights"][identity]["allocation"] = deepcopy(allocation)
        trial = state
        if day >= action["ex_date"]:
            trial = transition(trial, {**event, "stage": "entitlement"})
            if decimal(action["bonus_ratio"]) != 0 or decimal(action["retained_ratio"]) != 1:
                trial = transition(trial, {**event, "stage": "shares"})
        # Trial above must succeed, but ordinary dated phases remain the sole
        # writers of cash, shares and mechanical order adjustments.
        for key in selected:
            state["corporate_blocks"].pop(key)
        state.setdefault("corporate_reviews", []).append({"event_id": event["event_id"], "corporate_event_id": identity,
            "resolved_issue_id": issue_id, "security_id": sid, "review_ids": selected, "date": day,
            "evidence": deepcopy(evidence), "new_revision_id": action["revision_id"]})
        return state
    if stage != "review":
        _same_terms(action, previous)
    if stage == "review":
        if previous is None:
            _fail("review_registration", "公司行为补证需要对应已保存登记权益。")
        old = previous["action"]
        if any(action.get(key) != old.get(key) for key in ("security_id", "kind", "record_date", "ex_date", "retained_ratio", "bonus_ratio", "cash_gross_per_share")):
            _fail("review_economic_change", "补证不能直接改写已经确定的登记日、股份比例或税前现金；需走显式账本更正。")
        old_price_ratio = old.get("price_share_change_ratio", old["bonus_ratio"])
        new_price_ratio = action.get("price_share_change_ratio", action["bonus_ratio"])
        if previous.get("prices_adjusted") and decimal(new_price_ratio) != decimal(old_price_ratio):
            _fail("review_economic_change", "除权报价已经处理，不能用补证直接改写价格比例；需走显式账本更正。")
        old_price_cash = old.get("price_cash_per_share", old["cash_gross_per_share"])
        new_price_cash = action.get("price_cash_per_share", action["cash_gross_per_share"])
        if previous.get("prices_adjusted") and decimal(new_price_cash) != decimal(old_price_cash):
            _fail("review_economic_change", "除息报价已经处理，不能用补证直接改写除息计算金额；需走显式账本更正。")
        if previous["entitled"] and any(action.get(key) != old.get(key) for key in ("cash_net_per_share", "taxable_stock_per_share")):
            _fail("review_paid_terms", "已确认权益的金额或税基变更须走显式账本更正。")
        if previous["shares_applied"] and action.get("bonus_tax_acquisition_date") != old.get("bonus_tax_acquisition_date"):
            _fail("review_applied_shares", "已经登记的新股取得日不能用补证直接改写。")
        evidence = event.get("review_evidence")
        if not isinstance(evidence, dict) or not evidence.get("source_refs") or not evidence.get("reason"):
            _fail("review_evidence", "人工补证须保存具体来源和复核理由。")
        selected = event.get("review_ids")
        if not isinstance(selected, list) or not selected or any(key not in state.get("corporate_blocks", {})
                or state["corporate_blocks"][key]["event_id"] != identity for key in selected):
            _fail("review_identity", "人工补证必须点名该公司事件现有的复核项。")
        allocation = event.get("allocation")
        if allocation is not None:
            if not isinstance(allocation, dict) or not allocation.get("source_refs") or set(allocation) != {"lots", "tax_lots", "source_refs", "evidence_kind"}:
                _fail("allocation_evidence", "零碎股分配须分别列明策略批次、税务批次和账户原件。")
            if allocation["evidence_kind"] not in {"account_statement", "simulation_assumption"} or (state["mode"] == "live" and allocation["evidence_kind"] != "account_statement"):
                _fail("allocation_evidence", "正式账户不能把研究假设当作真实零碎股分配。")
            previous["allocation"] = deepcopy(allocation)
        previous.setdefault("action_versions", []).append(deepcopy(old))
        previous["action"] = deepcopy(action)
        # Trial the affected unapplied transitions before allowing the review
        # items to disappear. A late trade or unresolved tax rule stays blocked.
        for target in ("entitlement", "shares"):
            needed = not previous["entitled"] if target == "entitlement" else not previous["shares_applied"] and (decimal(action["bonus_ratio"]) != 0 or decimal(action["retained_ratio"]) != 1)
            if needed and day >= action["ex_date"]:
                trial = {**event, "stage": target, "registration_id": event["registration_id"]}
                transition(state, trial)
        for key in selected:
            state["corporate_blocks"].pop(key)
        state.setdefault("corporate_reviews", []).append({"event_id": event["event_id"], "corporate_event_id": identity,
            "review_ids": selected, "date": day, "evidence": deepcopy(evidence), "new_revision_id": action["revision_id"]})
        return state
    if stage == "register":
        if previous:
            _fail("registration_duplicate", "登记权益已有记录。")
        registration = deepcopy(event["registration"])
        if registration["record_date"] != action["record_date"] or registration["security_id"] != sid:
            _fail("registration_identity", "登记快照与事件身份不符。")
        if sum(item["quantity"] for item in registration["lots"]) != registration["quantity"]:
            _fail("registration_quantity", "登记股数与各批次快照不符。")
        if sum(item["quantity"] for item in registration["tax_lots"]) != registration["quantity"]:
            _fail("registration_tax_quantity", "税务批次与登记股份不一致。")
        rights[identity] = {"action": deepcopy(action), "registration": registration, "registered_on": day,
                           "entitled": False, "paid": False, "shares_applied": False, "tax_paid": "0.00"}
        return state
    if previous is None:
        _fail("registration_missing", "缺少可核验的股权登记快照。")
    right = previous
    quantity = right["registration"]["quantity"]
    if stage == "entitlement":
        if right["entitled"] or day < action["ex_date"]:
            _fail("entitlement_phase", "权益确认阶段重复或早于除权日。")
        gross = money(decimal(action["cash_gross_per_share"]) * quantity)
        if policy["tax_profile"] == "explicit_net":
            if action.get("cash_net_per_share") is None:
                _fail("net_cash_missing", "该账户需要有依据的税后每股现金。")
            net = money(decimal(action["cash_net_per_share"]) * quantity)
            withholding = gross - net
            if withholding < 0:
                _fail("net_cash_invalid", "税后金额不能超过税前金额。")
        else:
            if quantity and decimal(action["bonus_ratio"]) and action.get("taxable_stock_per_share") is None:
                _fail("stock_tax_basis_missing", "送转缺少应税金额依据，须补实施公告的税务条款。")
            taxable = decimal(action["cash_gross_per_share"]) + decimal(action.get("taxable_stock_per_share") or 0)
            withholding = sum((money(taxable * lot["quantity"] * tax_rates(action["record_date"], lot["acquisition_date"])["withholding_rate"])
                               for lot in right["registration"]["tax_lots"]), ZERO)
            net = gross - withholding
            if net < 0:
                # Tax on stock dividends can exceed the cash component; keep a
                # separate payable instead of a negative receivable/cash gift.
                state.setdefault("tax_payables", {})[identity + ":initial"] = str(-net)
                net = ZERO
        right.update(entitled=True, gross_amount=str(gross), withholding=str(withholding), net_amount=str(net))
        state["receivables"][identity] = {"security_id": sid, "entitlement_date": action["ex_date"],
            "original_amount": str(net), "remaining_amount": str(net), "source_refs": action["source_refs"],
            "entitlement_source": event["registration_id"], "corporate_revision_id": action["revision_id"]}
    elif stage == "payment":
        if not right["entitled"] or right["paid"] or day < action["pay_date"]:
            _fail("payment_phase", "派息尚无权益、重复或早于实际派息日。")
        receivable = state["receivables"][identity]
        amount = money(receivable["remaining_amount"])
        state["cash"] = str(money(state["cash"]) + amount)
        receivable["remaining_amount"] = "0.00"
        right.update(paid=True, paid_on=day)
    elif stage == "shares":
        if right["shares_applied"] or day < action["ex_date"]:
            _fail("shares_phase", "股份处理重复或早于除权日。")
        a, b = decimal(action["retained_ratio"]), decimal(action["bonus_ratio"])
        allocation = right.get("allocation", {})
        transforms, additions = {}, []
        current = {lot["lot_id"]: lot for lot in state["lots"]}
        for registered in right["registration"]["lots"]:
            lot = current.get(registered["lot_id"])
            if lot is None or lot["quantity"] != registered["quantity"] or money(lot["cost"]) != money(registered["cost"]):
                _fail("late_shares_require_review", "股份事件取得较晚且登记批次已交易，须按受影响成交明确更正，不能改写旧损益。")
            retained = _allocated_quantity(decimal(lot["quantity"]) * a, allocation.get("lots"), registered["lot_id"], "retained")
            bonus = _allocated_quantity(decimal(lot["quantity"]) * b, allocation.get("lots"), registered["lot_id"], "bonus")
            cost = money(lot["cost"])
            retained_cost = money(cost * retained / (retained + bonus))
            lot.update(quantity=retained, cost=str(retained_cost))
            child_id = "v04-lot-" + digest([registered["lot_id"], identity])
            transforms[registered["lot_id"]] = {"bonus_lot_id": child_id, "original_quantity": registered["quantity"], "retained_quantity": retained, "bonus_quantity": bonus}
            if bonus:
                child = deepcopy(registered)
                child.update(lot_id=child_id, quantity=bonus, cost=str(cost - retained_cost),
                             sellable_date=action["share_available_date"], corporate_origin=identity,
                             parent_lot_id=registered["lot_id"], corporate_revision_id=action["revision_id"])
                additions.append(child)
        state["lots"].extend(additions)
        _adjust_orders(state, action, transforms, event)
        # A split changes old tax units. Bonus shares have their own acquisition
        # evidence; the adapter must specify the statutory acquisition date.
        for registered in right["registration"]["tax_lots"]:
            lot = next((value for value in state["tax_lots"] if value["tax_lot_id"] == registered["tax_lot_id"]), None)
            if lot is None or lot["quantity"] != registered["quantity"]:
                _fail("late_tax_shares_require_review", "税务股份已发生后续交易，须先核对送转更正。")
            lot["quantity"] = _allocated_quantity(decimal(lot["quantity"]) * a, allocation.get("tax_lots"), registered["tax_lot_id"], "retained")
            bonus = _allocated_quantity(decimal(registered["quantity"]) * b, allocation.get("tax_lots"), registered["tax_lot_id"], "bonus")
            if bonus:
                if action.get("bonus_tax_acquisition_date") is None:
                    _fail("bonus_tax_date_missing", "送转税务取得日期须有明确规则依据。")
                state["tax_lots"].append({"tax_lot_id": "v04-tax-lot-" + digest([registered["tax_lot_id"], identity]),
                    "security_id": sid, "quantity": bonus, "acquisition_date": action["bonus_tax_acquisition_date"],
                    "corporate_origin": identity})
        if sum(lot["quantity"] for lot in state["tax_lots"] if lot["security_id"] == sid) != sum(lot["quantity"] for lot in state["lots"] if lot["security_id"] == sid):
            _fail("allocation_totals", "策略和税务账户的实际分配总股数不一致。")
        right["shares_applied"] = True
    elif stage == "price_adjustment":
        _adjust_orders(state, action, {}, event)
        right["prices_adjusted"] = True
    else:
        _fail("stage", "公司行为处理阶段不明。")
    if event.get("late_observation"):
        state.setdefault("valuation_reviews", {})[identity] = {"security_id": sid, "from_date": action["ex_date"],
            "observed_on": day, "reason": "late_corporate_action", "source_refs": action["source_refs"]}
    state["latest_balance_date"] = max(day, state.get("latest_balance_date") or day)
    return state


def _tax_close(state, event):
    """Apply each day's net changes to the independent FIFO, then settle tax."""
    day = event.get("tax_date", event["date"])
    already = state.setdefault("tax_days", {})
    fills = event.get("fills", [])
    if day in already:
        if already[day] != digest(fills):
            _fail("day_reopened", "该日税务已结算，新增成交须走明确更正。")
        return state
    if already and day <= max(already):
        _fail("tax_date_order", "不能逆序追加税务结算日。")
    net = {}
    for fill in fills:
        if fill["date"] != day:
            _fail("tax_fill_date", "税务日与成交日期不符。")
        sid = fill["security_id"]
        net[sid] = net.get(sid, 0) + (fill["quantity"] if fill["side"] == "buy" else -fill["quantity"])
    for sid, change in sorted(net.items()):
        if change > 0:
            state["tax_lots"].append({"tax_lot_id": "v04-tax-day-" + digest([state["account_id"], sid, day]),
                "security_id": sid, "quantity": change, "acquisition_date": day})
        elif change < 0:
            remaining = -change
            for lot in sorted(state["tax_lots"], key=lambda item:(item["acquisition_date"], item["tax_lot_id"])):
                if lot["security_id"] != sid or not remaining:
                    continue
                removed = min(remaining, lot["quantity"])
                state.setdefault("tax_sales", []).append({"date": day, "security_id": sid, "tax_lot_id": lot["tax_lot_id"],
                    "acquisition_date": lot["acquisition_date"], "quantity": removed})
                lot["quantity"] -= removed
                remaining -= removed
            if remaining:
                _fail("tax_shares_missing", "独立税务股份不足，不能拿策略批次替代。")
            state["tax_lots"] = [lot for lot in state["tax_lots"] if lot["quantity"]]
    already[day] = digest(fills)
    settle_tax(state, day)
    return state


def settle_tax(state, day):
    """A late notice may reveal tax on shares already sold after registration."""
    if state["corporate_policy"]["tax_profile"] != "cn_individual_a_share":
        return
    liabilities = state.setdefault("tax_payables", {})
    for identity, right in state.get("corporate_rights", {}).items():
        if not right.get("entitled"):
            continue
        action = right["action"]
        taxable = decimal(action["cash_gross_per_share"]) + decimal(action.get("taxable_stock_per_share") or 0)
        expected = ZERO
        for registered in right["registration"]["tax_lots"]:
            remaining = registered["quantity"]
            for sale in state.get("tax_sales", []):
                if sale["tax_lot_id"] != registered["tax_lot_id"] or not action["record_date"] < sale["date"] <= day:
                    continue
                quantity = min(remaining, sale["quantity"])
                rates = tax_rates(action["record_date"], registered["acquisition_date"], sale_date=sale["date"])
                expected += money(taxable * quantity * (rates["final_rate"] - rates["withholding_rate"]))
                remaining -= quantity
        paid = money(right.get("tax_paid", 0))
        due = expected - paid
        if due < 0:
            _fail("tax_reversal", "税务负债减少须有明确更正依据。")
        # No historical cash is rewritten. Amounts unavailable at the true sale
        # time are posted now and keep their economic dates in tax_sales.
        available = money(state["cash"])
        payment = min(available, due)
        state["cash"] = str(available - payment)
        right["tax_paid"] = str(paid + payment)
        liabilities[identity] = str(due - payment)
    for identity, amount in list(liabilities.items()):
        if not identity.endswith(":initial"):
            continue
        payment = min(money(state["cash"]), money(amount))
        state["cash"] = str(money(state["cash"]) - payment)
        liabilities[identity] = str(money(amount) - payment)
