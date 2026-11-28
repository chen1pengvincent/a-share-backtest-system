"""Phased, evidenced equity events with explicit account rights and cost carry.

No adjustment factor, blanket rounding or inferred cash election is accepted.
The phase clock is checked when that phase takes effect, not at registration.
"""
from __future__ import annotations

import bisect
from copy import deepcopy
from datetime import datetime, time, timedelta, timezone
import hashlib
import json
from decimal import Decimal

from .contracts import ResearchBlocked, decimal, integer, iso_date, money
from .conversion_claim import checked_metadata as checked_conversion_claim
from .identity_scope import ELECTIONS

VERSION = "lqw-corporate-action-v2"
RESEARCH_VERSION = "lqw-corporate-action-research-v1"
ZONE = timezone(timedelta(hours=8))
ZERO = Decimal(0)
KINDS = {"distribution", "rights_issue", "share_exchange"}
PHASES = {"registration", "subscription", "entitlement", "cash_payment", "share_listing"}


def _fail(code, message):
    raise ResearchBlocked(code, message)


def terms_hash(terms):
    try:
        return hashlib.sha256(json.dumps(terms, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError):
        _fail("corporate_terms", "公司行为条款必须是有限 JSON 对象。")


def _timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError
        return result
    except (AttributeError, TypeError, ValueError):
        _fail("corporate_publication", "公司行为每个阶段须有带时区的公开时间。")


def validate_event(source, *, securities=None, calendar=None, allow_research=False):
    """Pure schema validator shared with normalization; never trusts a badge."""
    research = isinstance(source, dict) and source.get("schema_version") == RESEARCH_VERSION and allow_research
    fields = {"schema_version", "id", "security_id", "kind", "stages"}
    if research and 'transition_claim' in source:
        fields.add('transition_claim')
    if research and 'conversion_election' in source:
        fields.add('conversion_election')
    if not isinstance(source, dict) or set(source) != fields or (source.get("schema_version") != VERSION and not research):
        _fail("corporate_schema", "复杂公司行为须使用完整的分阶段 v2 合同。")
    event = deepcopy(source)
    if not all(isinstance(event[key], str) and event[key] for key in ("id", "security_id", "kind")) or event["kind"] not in KINDS:
        _fail("corporate_identity", "公司行为类型或稳定身份无效。")
    if securities is not None and event["security_id"] not in securities:
        _fail("corporate_identity", "公司行为证券不属于当前历史身份集合。")
    stages = event["stages"]
    if not isinstance(stages, dict) or set(stages) - PHASES or not {"registration", "entitlement"} <= set(stages):
        _fail("corporate_stages", "公司行为阶段缺失或含未知阶段。")
    for phase, stage in stages.items():
        required = {"date", "known_at", "source_refs", "terms", "terms_sha256"}
        if research:
            required |= {"model_available_at", "publication_date_evidence"}
        if not isinstance(stage, dict) or set(stage) != required:
            _fail("corporate_stage_evidence", "阶段必须包含日期、公开时间、来源、条款和条款指纹。")
        iso_date(stage["date"])
        if not research or stage["known_at"] is not None:
            _timestamp(stage["known_at"])
        if research:
            clock = "15:00:00" if phase == "registration" else "09:30:00"
            if stage["model_available_at"] != stage["date"] + "T" + clock + "+08:00":
                _fail("corporate_model_time", "阶段条款的模型可用时点必须独立记录，不能填入未知的历史公开时间。")
            if stage["publication_date_evidence"] is not None:
                iso_date(stage["publication_date_evidence"])
                if stage["publication_date_evidence"] > stage["date"]:
                    _fail("late_corporate_stage", "条款公告日期晚于生效阶段，不能用于此前账户。")
        refs = stage["source_refs"]
        if not isinstance(refs, list) or not refs or any(not isinstance(ref, str) or not ref for ref in refs) or len(refs) != len(set(refs)):
            _fail("corporate_stage_evidence", "阶段缺少不重复的证据来源引用。")
        if not isinstance(stage["terms"], dict) or stage["terms_sha256"] != terms_hash(stage["terms"]):
            _fail("corporate_terms_hash", "阶段条款内容与已登记指纹不一致。")
        if phase in {"registration", "entitlement", "subscription"} and calendar is not None:
            index = bisect.bisect_left(calendar, stage["date"])
            future_unexecuted = research and stage["date"] > calendar[-1]
            if not future_unexecuted and (index >= len(calendar) or calendar[index] != stage["date"]):
                _fail("corporate_date", "登记、认购和权益确认日期必须属于已验证交易日历。")
    registration, entitlement = stages["registration"], stages["entitlement"]
    if registration["date"] >= entitlement["date"]:
        _fail("corporate_date", "登记必须早于权益确认。")
    if registration["terms"]:
        _fail("corporate_terms", "登记阶段仅记录收盘持仓，不接受未实现条款。")
    kind, terms = event["kind"], entitlement["terms"]
    if kind == "distribution":
        if "subscription" in stages or set(terms) - {"retained_ratio", "bonus_ratio", "cash_per_old_share", "fractional_allocation", "reference_price"} or not {"retained_ratio", "bonus_ratio", "cash_per_old_share"} <= set(terms):
            _fail("corporate_terms", "联合分配须明确旧股保留比例、追加股份比例与每旧股现金。")
        if decimal(terms["retained_ratio"]) <= 0 or decimal(terms["bonus_ratio"]) < 0 or decimal(terms["cash_per_old_share"]) < 0:
            _fail("corporate_value", "联合分配比例与现金不合法。")
        if calendar is not None and entitlement["date"] <= calendar[-1] and calendar[bisect.bisect_left(calendar, entitlement["date"]) - 1] != registration["date"]:
            _fail("corporate_registration_gap", "联合分配登记必须是除权前一交易日，不能猜测中间权益变化。")
        needs_listing = decimal(terms["bonus_ratio"]) > 0
    elif kind == "rights_issue":
        if "subscription" not in stages or "cash_payment" in stages or set(terms) - {"reference_price"}:
            _fail("corporate_terms", "配股须明确认购阶段，权益确认阶段不接受推测性条款。")
        subscription = stages["subscription"]
        subterms = subscription["terms"]
        if not registration["date"] < subscription["date"] <= entitlement["date"] or set(subterms) - {"shares_per_old_share", "subscription_price", "fractional_allocation"} or not {"shares_per_old_share", "subscription_price"} <= set(subterms):
            _fail("corporate_terms", "配股须在登记后、除权前按明确的认购比例和价格扣款。")
        if decimal(subterms["shares_per_old_share"]) <= 0 or decimal(subterms["subscription_price"]) <= 0:
            _fail("corporate_value", "配股比例和认购价格须为正。")
        needs_listing = True
    else:
        if "subscription" in stages or set(terms) - {"target_security_id", "shares_per_old_share", "cash_per_old_share", "reference_price", "fractional_allocation"} or not {"target_security_id", "shares_per_old_share", "cash_per_old_share", "reference_price"} <= set(terms):
            _fail("corporate_terms", "换股须明确新证券身份、换股比例、现金及待到权益参考价。")
        if not isinstance(terms["target_security_id"], str) or terms["target_security_id"] == event["security_id"] or (securities is not None and terms["target_security_id"] not in securities):
            _fail("corporate_identity", "换股目标须为不同且已登记的稳定证券身份。")
        if decimal(terms["shares_per_old_share"]) <= 0 or decimal(terms["cash_per_old_share"]) < 0 or decimal(terms["reference_price"]) <= 0:
            _fail("corporate_value", "换股数量、现金或参考价不合法。")
        needs_listing = True
    if needs_listing != ("share_listing" in stages):
        _fail("corporate_stages", "股份可交易阶段与已登记追加或换股条款不匹配。")
    fractional = (stages.get("subscription", entitlement))["terms"].get("fractional_allocation")
    if fractional is not None:
        if not isinstance(fractional, dict) or set(fractional) != {"method", "record_quantity", "retained_shares", "additional_shares", "cash_compensation"} or fractional["method"] != "explicit_account_allocation":
            _fail("fractional_shares", "零碎股必须有绑定登记数量的明确分配结果，不得统一向下取整。")
        for key in ("record_quantity", "retained_shares", "additional_shares"):
            integer(fractional[key], key)
        if decimal(fractional["cash_compensation"]) < 0:
            _fail("fractional_shares", "零碎股现金补偿不得为负。")
    cash = decimal(terms.get("cash_per_old_share", 0)) + decimal((fractional or {}).get("cash_compensation", 0))
    if (cash > 0) != ("cash_payment" in stages):
        _fail("corporate_stages", "现金支付阶段与已登记现金条款不匹配。")
    for phase in ("cash_payment", "share_listing"):
        if phase in stages and (stages[phase]["terms"] or stages[phase]["date"] < entitlement["date"]):
            _fail("corporate_date", "到账或可交易阶段必须在权益确认后且无额外隐含条款。")
    if "reference_price" in terms and decimal(terms["reference_price"]) <= 0:
        _fail("corporate_value", "除权估值参考价须为正。")
    if 'transition_claim' in event:
        checked_conversion_claim(event['transition_claim'], event)
    if 'conversion_election' in event and (event['kind'] != 'share_exchange'
            or type(event['conversion_election']) is not str or event['conversion_election'] not in ELECTIONS):
        _fail('corporate_election', '换股现金选择必须明确为放弃可选现金，或有来源依据的强制换股。')
    return event


def _quantities(quantity, retained_ratio, additional_ratio, allocation):
    retained, additional = decimal(quantity) * retained_ratio, decimal(quantity) * additional_ratio
    integral = retained == retained.to_integral_value() and additional == additional.to_integral_value()
    if allocation is None:
        if not integral:
            _fail("fractional_shares", "出现零碎权益但没有明确的账户分配结果。")
        return int(retained), int(additional), money(0)
    if integer(allocation["record_quantity"], "record_quantity") != quantity:
        _fail("fractional_account_mismatch", "零碎股分配证据绑定的登记数量与本账户不同。")
    results = [integer(allocation[key], key) for key in ("retained_shares", "additional_shares")]
    if any(abs(decimal(result) - exact) >= 1 or (exact == exact.to_integral_value() and result != exact) for result, exact in zip(results, (retained, additional))):
        _fail("fractional_allocation", "已登记的分配数量不是对应零碎权益可成立的整数结果。")
    compensation = money(allocation["cash_compensation"])
    if integral and compensation:
        _fail("fractional_allocation", "没有零碎权益却登记了零碎股补偿。")
    return *results, compensation


def corporate_policy(value=None):
    policy = {"rights_issue": "block"} if value is None else deepcopy(value)
    if not isinstance(policy, dict) or set(policy) != {"rights_issue"} or policy["rights_issue"] not in {"subscribe_all_or_block", "decline", "block"}:
        _fail("corporate_action_policy", "配股须预登记全额认购且资金不足阻断、主动放弃，或等待人工确定。")
    return policy


class CorporateBook:
    def __init__(self, sources, view, days, policy, *, allow_research=False, after_close_cash=False):
        self.view, self.days, self.claims = view, days, {}
        self.after_close_cash = after_close_cash
        self.policy = corporate_policy(policy)
        self.events = []
        for source in sources:
            event = validate_event(source, securities=view.securities, calendar=view.calendar, allow_research=allow_research)
            event.update(record_quantity=0, record_cycle=None, subscribed_quantity=0, subscription_cost=ZERO,
                         cash_entitlement=ZERO, registered=False, entitled=False)
            event["effective"] = {phase: (view.calendar[index] if index < len(view.calendar) else None)
                for phase, stage in event["stages"].items() for index in [bisect.bisect_left(view.calendar, stage["date"]) ]}
            self.events.append(event)
        keys = [(event["security_id"], event["stages"]["entitlement"]["date"]) for event in self.events]
        if len(keys) != len(set(keys)) or len({event["id"] for event in self.events}) != len(self.events):
            _fail("compound_share_actions", "同证券同日的股份变化须放入同一联合条款，不能靠事件顺序决定数量。")
        self.opening, self.registrations = {}, {}
        for event in self.events:
            registration = event["effective"]["registration"]
            if registration is not None:
                self.registrations.setdefault(registration, []).append(event)
            for day in {day for phase, day in event["effective"].items() if phase != "registration" and day is not None}:
                self.opening.setdefault(day, []).append(event)

    def _known(self, event, phase, day, decision_time=None):
        stage = event["stages"][phase]
        clock = time.fromisoformat(decision_time) if decision_time else time(9, 30)
        cutoff = datetime.combine(datetime.fromisoformat(day).date(), clock, ZONE)
        times = [stage.get("known_at"), stage.get("model_available_at")]
        if any(value is not None and _timestamp(value) > cutoff for value in times):
            _fail("late_corporate_stage", f"{phase} 阶段生效时尚不能核实相应条款。")

    @property
    def value(self):
        return sum((claim["value"] for claim in self.claims.values()), ZERO)

    @property
    def unrealized(self):
        return sum((claim["value"] - claim["cost"] for claim in self.claims.values()), ZERO)

    def close(self, day, positions, active_cycles, decision_time):
        for event in self.registrations.get(day, ()):
            self._known(event, "registration", day, decision_time)
            event["record_quantity"] = positions.get(event["security_id"], 0)
            event["record_cycle"] = active_cycles.get(event["security_id"])
            event["registered"] = True

    @staticmethod
    def cycle(cycle):
        while cycle is not None and cycle.get("_merge_target") is not None:
            cycle = cycle["_merge_target"]
        return cycle

    def open(self, day, cash, realized, positions, costs, lots, active_cycles, last_prices, receivables, begin_cycle, journal, emit):
        changed = set()
        day_index = self.view.index[day]
        events = self.opening.get(day, ())
        # Cash legally payable at this open is available before subscriptions,
        # independent of the arbitrary source/event ordering.
        prepaid = {}
        for event in sorted(events, key=lambda item: item["id"]):
            if self.after_close_cash:
                continue
            if event["effective"].get("cash_payment") != day:
                continue
            self._known(event, "cash_payment", day)
            aid = event["id"]
            if aid in receivables:
                amount = receivables.pop(aid)
            elif event["effective"]["entitlement"] == day:
                self._known(event, "entitlement", day)
                terms, quantity = event["stages"]["entitlement"]["terms"], event["record_quantity"]
                if event["kind"] == "distribution":
                    _, _, compensation = _quantities(quantity, decimal(terms["retained_ratio"]), decimal(terms["bonus_ratio"]), terms.get("fractional_allocation")) if quantity else (0, 0, ZERO)
                else:
                    _, _, compensation = _quantities(quantity, ZERO, decimal(terms["shares_per_old_share"]), terms.get("fractional_allocation")) if quantity else (0, 0, ZERO)
                amount = money(decimal(terms["cash_per_old_share"]) * quantity) + compensation
            else:
                amount = ZERO
            cash += amount
            prepaid[aid] = amount
            if amount:
                emit(day, "corporate_cash_payment", action_id=aid, security_id=event["security_id"],
                     amount=amount, cash_after=cash)
        # Simultaneous rights subscriptions use only opening cash. Event IDs
        # determine logging order; cash shortfall blocks the complete account.
        for event in sorted(events, key=lambda item: item["id"]):
            sid, aid, kind, stages = (event[key] for key in ("security_id", "id", "kind", "stages"))
            quantity = event["record_quantity"]
            effective = event["effective"]
            if effective.get("subscription") == day:
                self._known(event, "subscription", day)
                terms = stages["subscription"]["terms"]
                if quantity and self.policy["rights_issue"] == "block":
                    _fail("rights_election_required", "本账户有配股权益，但尚未预登记认购或放弃。")
                if quantity and self.policy["rights_issue"] == "subscribe_all_or_block":
                    _, subscribed, compensation = _quantities(quantity, ZERO, decimal(terms["shares_per_old_share"]), terms.get("fractional_allocation"))
                    if compensation:
                        _fail("rights_fractional_cash", "配股认购数量合同不能附带未实现的现金补偿。")
                    debit = money(decimal(terms["subscription_price"]) * subscribed)
                    if debit > cash:
                        _fail("rights_cash_insufficient", "预登记全额认购所需现金不足；不得借用同批卖出款或默默减少认购。")
                    cash -= debit
                    event.update(subscribed_quantity=subscribed, subscription_cost=debit)
                    self.claims[aid] = {"value": debit, "cost": debit, "quantity": subscribed, "security_id": sid, "kind": "subscription"}
                    emit(day, "rights_subscription", action_id=aid, security_id=sid, quantity=subscribed, amount=debit, cash_after=cash)
                elif quantity:
                    emit(day, "rights_declined", action_id=aid, security_id=sid, record_quantity=quantity, cash_after=cash)
            if effective["entitlement"] == day:
                self._known(event, "entitlement", day)
                terms = stages["entitlement"]["terms"]
                event["entitled"] = True
                cycle = self.cycle(event["record_cycle"])
                if kind == "distribution":
                    if positions.get(sid, 0) != quantity:
                        _fail("corporate_record_mismatch", "联合分配登记数量与除权前持仓不同，不能猜测权益归属。")
                    retained, additional, compensation = _quantities(quantity, decimal(terms["retained_ratio"]), decimal(terms["bonus_ratio"]), terms.get("fractional_allocation")) if quantity else (0, 0, money(0))
                    amount = money(decimal(terms["cash_per_old_share"]) * quantity) + compensation
                    if quantity:
                        if self.view.bars.get((day, sid), {}).get("close") is None and terms.get("reference_price") is None:
                            _fail("corporate_valuation", "除权日停牌缺少明确参考价，不能沿用未除权估值。")
                        old_lots = lots.get(sid, [])
                        if len({unlock for _, unlock in old_lots}) > 1:
                            transformed = [(decimal(old) * decimal(terms["retained_ratio"]), unlock) for old, unlock in old_lots]
                            if any(q != q.to_integral_value() for q, _ in transformed) or sum(q for q, _ in transformed) != retained:
                                _fail("corporate_lot_allocation", "多个解锁批次的零碎股分配没有明确证据。")
                            lots[sid] = [[int(q), unlock] for q, unlock in transformed if q]
                        else:
                            lots[sid] = [[retained, old_lots[0][1]]] if retained else []
                        if additional:
                            unlock = bisect.bisect_left(self.view.calendar, stages["share_listing"]["date"])
                            lots[sid].append([additional, unlock])
                        positions[sid] = retained + additional
                        if not positions[sid]:
                            realized -= costs.pop(sid)
                            cycle["exit_date"] = day
                            journal.save(cycle)
                            del positions[sid], lots[sid], active_cycles[sid]
                        if terms.get("reference_price") is not None:
                            last_prices[sid] = decimal(terms["reference_price"])
                        if decimal(terms["retained_ratio"]) != 1 or decimal(terms["bonus_ratio"]) != 0:
                            changed.add(sid)
                    emit(day, "joint_distribution", action_id=aid, security_id=sid, record_quantity=quantity,
                         retained_shares=retained, additional_shares=additional, cash_entitlement=amount, cash_after=cash)
                elif kind == "rights_issue":
                    subscribed, amount = event["subscribed_quantity"], ZERO
                    if subscribed or positions.get(sid, 0):
                        if self.view.bars.get((day, sid), {}).get("close") is None and terms.get("reference_price") is None:
                            _fail("corporate_valuation", "配股除权日缺少明确估值价。")
                        if terms.get("reference_price") is not None:
                            last_prices[sid] = decimal(terms["reference_price"])
                    if subscribed:
                        claim = self.claims.pop(aid)
                        if sid not in active_cycles:
                            begin_cycle(sid, day)
                        cycle = active_cycles[sid]
                        cycle["buy_cost"] += claim["cost"]
                        positions[sid] = positions.get(sid, 0) + subscribed
                        costs[sid] = costs.get(sid, ZERO) + claim["cost"]
                        lots.setdefault(sid, []).append([subscribed, bisect.bisect_left(self.view.calendar, stages["share_listing"]["date"])])
                        changed.add(sid)
                    emit(day, "rights_shares_entitlement", action_id=aid, security_id=sid, quantity=subscribed, cash_after=cash)
                else:
                    if positions.get(sid, 0) != quantity:
                        _fail("corporate_record_mismatch", "换股登记与转出数量不一致，缺少期间归属证据。")
                    target = terms["target_security_id"]
                    _, new_quantity, compensation = _quantities(quantity, ZERO, decimal(terms["shares_per_old_share"]), terms.get("fractional_allocation")) if quantity else (0, 0, money(0))
                    amount = money(decimal(terms["cash_per_old_share"]) * quantity) + compensation
                    if quantity:
                        old_cost = costs.pop(sid)
                        old_cycle = active_cycles.pop(sid)
                        del positions[sid], lots[sid]
                        claim_value = money(decimal(terms["reference_price"]) * new_quantity)
                        if new_quantity:
                            self.claims[aid] = {"value": claim_value, "cost": old_cost, "quantity": new_quantity,
                                "security_id": target, "kind": "exchange", "cycle": old_cycle}
                            if 'transition_claim' in event:
                                metadata = deepcopy(event['transition_claim'])
                                self.claims[aid].update(transition_claim=metadata,
                                    valuation_price_date=metadata['valuation']['initial_price_date'],
                                    valuation_price=decimal(metadata['valuation']['initial_price']))
                        else:
                            realized -= old_cost
                            old_cycle["exit_date"] = day
                            journal.save(old_cycle)
                        changed.update((sid, target))
                        cycle = old_cycle
                    role = ({'date_role': event['transition_claim']['date_role'], 'actual_registration_date': None,
                             'valuation_policy': event['transition_claim']['valuation']['method']}
                            if 'transition_claim' in event else {})
                    emit(day, "share_exchange_entitlement", action_id=aid, security_id=sid, target_security_id=target,
                         record_quantity=quantity, quantity=new_quantity, reference_price=terms["reference_price"], cash_entitlement=amount, cash_after=cash, **role)
                event["cash_entitlement"] = amount
                if amount:
                    if aid not in prepaid:
                        receivables[aid] = amount
                    realized += amount
                    if cycle is not None:
                        cycle["dividend_income"] += amount
                        if cycle["exit_date"]:
                            journal.save(cycle)
            if effective.get("share_listing") == day:
                self._known(event, "share_listing", day)
                if kind == "share_exchange" and aid in self.claims:
                    claim = self.claims.pop(aid)
                    target, old_cycle = claim["security_id"], self.cycle(claim["cycle"])
                    if not self.view.active(target, day) or (day, target) not in self.view.bars:
                        _fail("exchange_target_unavailable", "换股到账的新证券缺少当日历史身份或估值行情。")
                    target_cycle = active_cycles.get(target)
                    if target_cycle is None:
                        old_cycle.setdefault("security_chain", [old_cycle["security_id"]]).append(target)
                        active_cycles[target] = old_cycle
                    elif target_cycle is not old_cycle:
                        for field in ("buy_cost", "sell_proceeds", "dividend_income"):
                            target_cycle[field] += old_cycle[field]
                        target_cycle["entry_date"] = min(target_cycle["entry_date"], old_cycle["entry_date"])
                        target_cycle.setdefault("merged_cycle_ids", []).append(old_cycle["id"])
                        old_cycle["merged_into"] = target_cycle["id"]
                        journal.save(old_cycle)
                        old_cycle["_merge_target"] = target_cycle
                    positions[target] = positions.get(target, 0) + claim["quantity"]
                    costs[target] = costs.get(target, ZERO) + claim["cost"]
                    lots.setdefault(target, []).append([claim["quantity"], day_index])
                    changed.add(target)
                    role = ({'prior_claim_date_role': claim['transition_claim']['date_role'],
                             'actual_registration_date': None,
                             'registration_completed_by': claim['transition_claim']['registration_completed_by'],
                             'completion_date_role': claim['transition_claim']['completion_date_role']}
                            if 'transition_claim' in claim else {})
                    emit(day, "share_exchange_listing", action_id=aid, security_id=target, quantity=claim["quantity"], carried_cost=claim["cost"], cash_after=cash, **role)
                elif event["entitled"]:
                    emit(day, "corporate_shares_tradable", action_id=aid, security_id=sid, cash_after=cash)
        return cash, realized, changed

    def pay_after_close(self, day, cash, receivables, emit):
        if not self.after_close_cash:
            return cash
        for event in sorted(self.opening.get(day, ()), key=lambda item: item["id"]):
            if event["effective"].get("cash_payment") != day:
                continue
            self._known(event, "cash_payment", day, "15:00")
            amount = receivables.pop(event["id"], ZERO)
            cash += amount
            if amount:
                emit(day, "corporate_cash_payment", action_id=event["id"], security_id=event["security_id"],
                     amount=amount, cash_after=cash, phase="after_close_before_equity_and_signal", availability_is_model=True)
        return cash

    def mark(self, day, emit=None, *, decision_time='21:30'):
        for aid, claim in self.claims.items():
            if claim["kind"] == "exchange":
                row = self.view.bars.get((day, claim["security_id"]), {})
                if row.get("close") is not None:
                    if 'transition_claim' in claim:
                        cutoff = datetime.combine(datetime.fromisoformat(day).date(), time.fromisoformat(decision_time), ZONE)
                        if any(row.get(field) is not None and _timestamp(row[field]) > cutoff for field in ('known_at', 'model_available_at')):
                            _fail('conversion_claim_market_time', '待换股权益不能按当时尚不可用的目标证券价格估值。')
                    claim["value"] = money(row["close"] * claim["quantity"])
                    if 'transition_claim' in claim:
                        claim.update(valuation_price_date=day, valuation_price=row['close'])
                if 'transition_claim' in claim and emit is not None:
                    emit(day, 'conversion_claim_valuation', action_id=aid, security_id=claim['security_id'],
                         holding_type='nontradable_conversion_claim', quantity=claim['quantity'], sellable=0,
                         valuation_price=claim['valuation_price'], valuation_price_date=claim['valuation_price_date'],
                         value=claim['value'], carried_cost=claim['cost'], actual_registration_date=None,
                         valuation_policy=claim['transition_claim']['valuation']['method'])

    def unresolved_cycles(self):
        return {"claim/" + key: value["cycle"] for key, value in self.claims.items() if "cycle" in value}
