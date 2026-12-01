"""Rebuilt event loop: vectorised signals + the audited strict-B ledger.

Division of labour
------------------
* data + indicators + funnel: this package (numpy / float64, precomputed once);
* order sizing, reservation, tick rounding, fees, T+1, fills, cash: the
  reference implementation `lqw.v04_execution` (`freeze_plan`, `publish_plan`,
  `execute_open`) and `lqw.rules.TradingRule`, imported read-only.  Reusing it
  is deliberate: those functions are the audited spec of the delivered engine,
  and a second hand-written copy would only add divergence risk (ADR-02).
* exits: `lqw.v04_strategy.evaluate_exits`, again the reference.
* what the new engine replaces: the per-day full-market Decimal scan, the
  13–16 MB/day JSON detail writes, and the SQLite payload reads.

Specification choices (ADR-06, frozen by the user):
  cash 10,000,000; dividend tax OFF (gross dividend credited); D9 = sale
  proceeds usable the same session for a new buy (the reference ledger already
  settles sells and buys in the same opening pass).

Corporate actions are modelled explicitly (the delivered engine blocked instead
of booking them): on the ex-date, before the opening auction, bonus shares are
added as new lots and the gross cash dividend becomes a receivable that turns
into cash on the pay date.  Unresolved events block new entries for the
affected security and are logged; nothing is silently assumed.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import sys
import time
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
SOURCE = pathlib.Path(os.environ.get("LQW_SOURCE") or HERE.parents[1])
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(SOURCE))

import indicators as I  # noqa: E402
import signals as S  # noqa: E402
import corporate_model as C  # noqa: E402
from dataset_rules import RuleResolver  # noqa: E402
from strategy_adapter import StrategyAdapter  # noqa: E402
from lqw import v04_execution as execution  # noqa: E402
from lqw.contracts import money  # noqa: E402
from lqw.rules import TradingRule  # noqa: E402
from lqw.store import Store, digest  # noqa: E402
from lqw.v04_strategy import evaluate_exits, normalize_strategy  # noqa: E402
from lqw.v04_corporate_ledger import _adjust_orders  # noqa: E402
from lqw.v04_corporate_evidence import issue_dates, issue_identity, issue_affects_market  # noqa: E402

ZONE = ZoneInfo("Asia/Shanghai")
ZERO = Decimal(0)
SCALE = 10_000
RULE_FIELDS = ("identity", "buy_min", "buy_step", "sell_step", "stamp_tax_sell", "transfer_fee", "t_plus",
               "price_tick", "sell_odd_lot", "max_order_quantity", "transfer_basis", "transfer_minimum",
               "face_value", "sell_min", "buy_admission", "daily_buy_limit")


def dec(fixed):
    return Decimal(int(fixed)).scaleb(-4)


def trading_rule(raw):
    """Reference `_rule` reduced to the supported TradingRule fields."""
    if not raw:
        return None
    values = {key: raw[key] for key in RULE_FIELDS if key in raw}
    for key in ("buy_min", "buy_step", "sell_step", "t_plus", "max_order_quantity", "sell_min", "daily_buy_limit"):
        if values.get(key) is not None:
            values[key] = int(values[key])
    for key in ("stamp_tax_sell", "transfer_fee", "price_tick", "transfer_minimum", "face_value"):
        if values.get(key) is not None:
            values[key] = Decimal(str(values[key]))
    if values.get("buy_admission") is not None and not isinstance(values["buy_admission"], str):
        values["buy_admission"] = None
    if "daily_buy_limit_source_refs" in raw:
        values["daily_buy_limit_source_refs"] = tuple(raw.get("daily_buy_limit_source_refs") or ())
    return TradingRule(**values)


def valuation(account, closes, last_close=None):
    """Mark ordinary lots and non-tradable conversion claims separately.

    ``receivables`` remains cash entitlement. A pending share exchange is not
    cash and cannot be sold; its target exposure is included in total equity.
    """
    last_close = last_close or {}
    receivables = sum((Decimal(item["remaining_amount"]) for item in account.get("receivables", {}).values()), ZERO)
    total = Decimal(account["cash"]) + receivables
    positions, missing, frozen = {}, [], []
    for lot in account["lots"]:
        sid = lot["security_id"]
        close = closes.get(sid)
        if close is None:
            close = last_close.get(sid)
            if close is None:
                missing.append(sid)
                continue
            frozen.append(sid)
        value = Decimal(close) * lot["quantity"]
        positions[sid] = positions.get(sid, ZERO) + value
        total += value
    claim_marks, claim_total = [], ZERO
    for identity, claim in account.get("conversion_claims", {}).items():
        target = claim["target_security_id"]
        close, price_date, method = closes.get(target), None, "current_close"
        if close is None:
            close, price_date, method = last_close.get(target), claim.get("target_last_price_date"), "known_halt_last_close"
        if close is None:
            # Only an explicitly sourced valuation reference is allowed; this
            # never becomes a tradable price or a fabricated target-market row.
            close, price_date, method = claim["reference_price"], claim["entitlement_date"], "explicit_reference"
        else:
            price_date = price_date or claim.get("valuation_date")
        value = money(Decimal(close) * claim["quantity"])
        claim_total += value
        positions[target] = positions.get(target, ZERO) + value
        total += value
        claim_marks.append({"claim_id": identity, "source_security_id": claim["security_id"],
            "target_security_id": target, "quantity": claim["quantity"], "sellable_quantity": 0,
            "price": str(close), "price_date": price_date, "valuation_method": method,
            "value": str(value), "carried_cost": claim["cost"]})
        if method != "current_close":
            frozen.append("claim:" + identity)
    valid = not missing
    return {"date": None, "cash": account["cash"], "equity": None if not valid else str(total),
            "holdings_value": None if not valid else str(sum(positions.values(), ZERO) or ZERO),
            "conversion_claims_value": None if not valid else str(claim_total),
            "receivables": str(receivables), "conversion_claims": claim_marks,
            "status": "unknown" if not valid else ("frozen" if frozen else "known"),
            "missing": sorted(set(missing)), "frozen": sorted(set(frozen)),
            "position_weights": {} if not valid or not total else {sid: str(v / total) for sid, v in positions.items()},
            "lots": len(account["lots"])}


class Corporate:
    """Read distributions and independent phased exchanges fail-closed."""

    def __init__(self, panel):
        self.panel = panel
        index = {row["security_id"]: ordinal for ordinal, row in enumerate(panel.securities)}
        self.by_ex_date, self.by_pay_date, self.by_record_date, self.unresolved = {}, {}, {}, {}
        self.by_security = {}
        self.transfer_by_entitlement = {}
        self.exchange_by_entitlement, self.exchange_by_listing, self.exchange_by_security = {}, {}, {}
        root = getattr(panel, "root", "") or ""
        source = (pathlib.Path(root) / "corporate.json") if root else (HERE / "data2" / "corporate.json")
        corporate = json.loads(source.read_text())
        seen = set()
        economic_events = set()
        for event in corporate.get("distributions", []):
            ordinal = index.get(event["security_id"])
            if ordinal is None:
                raise ValueError(f"公司行为 {event.get('event_id')} 的证券ID不在本数据集: {event['security_id']}")
            if event["event_id"] in seen:
                raise ValueError(f"公司行为ID重复: {event['event_id']}")
            seen.add(event["event_id"])
            item = C.distribution(event, ordinal)
            if item is None:
                continue
            economic_key = (item["security_id"], item["record_date"], item["ex_date"], item["kind"])
            if economic_key in economic_events:
                raise ValueError(f"同一股票、登记日和除权日的公司行为重复: {economic_key}")
            economic_events.add(economic_key)
            self.by_ex_date.setdefault(item["ex_date"], []).append(item)
            self.by_pay_date.setdefault(item["pay_date"], []).append(item)
            self.by_record_date.setdefault(item["record_date"], []).append(item)
            self.by_security.setdefault(item["security_id"], []).append(item)
        for original in corporate.get("share_transfers", []):
            item = C.share_transfer(original, index)
            if item["event_id"] in seen:
                raise ValueError(f"公司行为ID重复: {item['event_id']}")
            seen.add(item["event_id"])
            economic_key = (item["security_id"], item["record_date"], item["entitlement_date"], item["kind"])
            if economic_key in economic_events:
                raise ValueError(f"同一股份对价事件重复: {economic_key}")
            economic_events.add(economic_key)
            for key in ("record_date", "entitlement_date", "share_available_date"):
                if hasattr(panel, "calendar") and item[key] not in panel.calendar:
                    raise ValueError(f"股份对价{key}不在已验证交易日历内: {item['event_id']}")
            self.by_record_date.setdefault(item["record_date"], []).append(item)
            self.transfer_by_entitlement.setdefault(item["entitlement_date"], []).append(item)
        for original in corporate.get("share_exchanges", []):
            if original.get("event_id") in seen:
                raise ValueError(f"公司行为ID重复: {original.get('event_id')}")
            item = C.share_exchange(original, index)
            seen.add(item["event_id"])
            self.by_record_date.setdefault(item["record_date"], []).append(item)
            self.exchange_by_entitlement.setdefault(item["entitlement_date"], []).append(item)
            self.exchange_by_listing.setdefault(item["share_listing_date"], []).append(item)
            self.exchange_by_security.setdefault(item["security_id"], []).append(item)
        self.issues_by_sid, self.issues_by_record_date, self.covered_issues = {}, {}, []
        for original in corporate.get("issues", []):
            issue = deepcopy(original)
            sid = issue.get("security_id")
            dates = issue_dates(issue)
            issue.update(issue_id=issue_identity(original), parsed_dates=dates)
            matching = [event for event in self.by_ex_date.get(dates["ex_date"], [])
                        if event["security_id"] == sid and event["record_date"] == dates["record_date"]]
            # A retained incomplete row can coexist with a complete revision.
            # Conflicts require an explicit resolution and never pass here.
            if len(matching) == 1 and issue.get("code") in {"corporate_terms_unknown", "corporate_row_incomplete"}:
                if issue.get("original_row"):
                    from lqw.v04_corporate_evidence import validate_issue_completion
                    validate_issue_completion(issue, {**C.action_terms(matching[0]),
                        "kind": matching[0]["kind"], "record_date": matching[0]["record_date"],
                        "pay_date": matching[0]["pay_date"],
                        "share_available_date": matching[0]["share_available_date"]})
                self.covered_issues.append({"issue_id": issue["issue_id"], "event_id": matching[0]["event_id"]})
                continue
            self.issues_by_sid.setdefault(sid, []).append(issue)
            if dates["record_date"]:
                self.issues_by_record_date.setdefault(dates["record_date"], []).append(issue)
            if sid and dates["ex_date"]:
                self.unresolved.setdefault(dates["ex_date"], set()).add(sid)
        self.applied, self.paid, self.blocked_entries = [], [], []

    def ex_date_events(self, day):
        return self.by_ex_date.get(day, [])

    def known_events(self, signal_day, execute_day, security_id):
        """A proposal announcement does not certify the later implementation date."""
        return [event for event in self.ex_date_events(execute_day)
                if event["security_id"] == security_id
                and event["implementation_announcement_date"] is not None
                and event["implementation_announcement_date"] <= signal_day]

    def blocked(self, day, security_id):
        return any(issue_affects_market(issue, day) for issue in self.issues_by_sid.get(security_id, []))


class Engine:
    def __init__(self, panel, table, spec, *, out_dir, cash="10000000", kdj_mode="full", tag="run",
                 corporate=None, initial_lots=None, account_id=None, workspace=None, fresh=True,
                 fill_model="full", participation="0.05", exit_policy="frozen_close",
                 dividend_tax="none", data_requirement=None, corporate_evidence_gaps=None,
                 fractional_shares="require_evidence", delisting_policy="require_evidence", rebalance_at_open=False,
                 history_calendar_window=None, registered_inputs=False, joinquant_target_shares=False, joinquant_reference_fees=False, recorded_openings=None, research_window=None):
        self.panel, self.table, self.spec = panel, table, normalize_strategy(spec)
        self.data_requirement = data_requirement
        self.corporate_evidence_gaps = corporate_evidence_gaps or {}
        self.dividend_tax = dividend_tax
        if fractional_shares not in {"require_evidence", "account_nearest"}:
            raise ValueError("未知送转零碎股规则")
        if delisting_policy not in {"require_evidence", "last_close_cash"}:
            raise ValueError("未知退市结算规则")
        self.fractional_shares, self.delisting_policy = fractional_shares, delisting_policy
        self.rebalance_at_open, self._opening_intent = rebalance_at_open, None
        self.recorded_openings = recorded_openings or {}
        self.research_window = research_window
        self.joinquant_reference_fees = joinquant_reference_fees
        self.joinquant_target_shares = joinquant_target_shares
        self.history_calendar_window = history_calendar_window
        if rebalance_at_open and self.spec['kind'] != 'python':
            raise ValueError('开盘目标模式要求 Python 策略返回 rebalance 和 selected 状态')
        self.out = pathlib.Path(out_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        self.cash = cash
        self.tag = tag
        self.kdj_mode = kdj_mode
        self.corporate = corporate or Corporate(panel)
        self.rules = RuleResolver(panel)
        self._corporate_reconciled = {}
        fast_bbi = self.spec["kind"] == "bbi_pullback" and not self.spec["factor_layers"] and not research_window
        self.funnel = S.Funnel(panel, table, self.spec) if fast_bbi else None
        self.strategy_adapter = None if fast_bbi else StrategyAdapter(panel, self.spec, kdj_mode=kdj_mode, table=table,
                                                                       data_requirement=data_requirement, history_calendar_window=history_calendar_window, registered_inputs=registered_inputs)
        self.account_id = account_id or ("rebuild-" + digest([tag, kdj_mode])[:16])
        self.exit_reasons = {}
        self.exit_unknown = {}
        self._rule_log = []
        self._rule_blocked = {}
        self.workspace = pathlib.Path(workspace or (HERE / "run" / tag))
        if fresh and (HERE / "run") in self.workspace.resolve().parents:
            import shutil
            shutil.rmtree(self.workspace, ignore_errors=True)
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.workspace)
        self.initial_lots = initial_lots or []
        self.index_of = {day: i for i, day in enumerate(panel.calendar)}
        self.log = []
        self.day_cache = {}
        if fill_model not in {"full", "capped"}:
            raise ValueError(f"unknown fill model {fill_model!r}")
        self.fill_model = fill_model
        if exit_policy not in {"frozen_close", "legacy"}:
            raise ValueError(f"unknown exit policy {exit_policy!r}")
        self.exit_policy = exit_policy
        self.exit_deferred_resume = 0
        self.participation = Decimal(str(participation)) if fill_model == "capped" else None
        if self.participation is not None and not (0 < self.participation <= 1):
            raise ValueError("participation must be in (0, 1]")
        self.cap_log = []
        self._last_close = {}
        self._last_close_dates = {}
        self._cap_templates = {}

    # -- setup ---------------------------------------------------------------
    def configuration(self):
        spec = self.spec
        return {"model": spec["execution"]["model"], "cash_policy": spec["execution"]["cash_policy"],
                "commission_rate": spec["execution"]["commission_rate"],
                "minimum_commission": spec["execution"]["minimum_commission"],
                "slippage_bps": spec["execution"]["slippage_bps"],
                "max_positions": spec["portfolio"]["max_positions"],
                "max_buy_securities": spec["portfolio"]["max_buy_securities"],
                "max_single_weight": spec["portfolio"]["max_single_weight"],
                **({"price_rounding": spec["execution"]["price_rounding"]} if "price_rounding" in spec["execution"] else {})}

    def create(self):
        execution.create_account(self.store, account_id=self.account_id, initial_cash=self.cash,
                                 execution_config=self.configuration(), strategy_family_id=self.spec["family_id"],
                                 evidence="latest_exploration", mode="historical_replay",
                                 initial_lots=self.initial_lots)
        return self

    # -- market rows ---------------------------------------------------------
    def _row(self, day_ordinal, ordinal):
        rows = self.panel.day_slice(day_ordinal)
        positions = self.panel.arrays["sid"][rows]
        offset = np.searchsorted(positions, ordinal)
        if offset >= len(rows) or positions[offset] != ordinal:
            return None
        return int(rows[offset])

    def _closing_prices(self, day_ordinal):
        """One dated price decision shared by NAV, weights, exits and budgets."""
        panel = self.panel
        day = panel.calendar[day_ordinal]
        current, frozen, sources = {}, {}, {}
        for raw_row in panel.day_slice(day_ordinal):
            row = int(raw_row)
            ordinal = int(panel.arrays["sid"][row])
            security = panel.securities[ordinal]
            sid = security["security_id"]
            if security.get("delist_date") and security["delist_date"] < day:
                continue
            if self.corporate.blocked(day, sid):
                continue
            pending = bool(panel.arrays["corporate_action_pending"][row])
            changed = bool(panel.arrays["share_unit_changed"][row])
            events = [event for event in self.corporate.ex_date_events(day) if event["security_id"] == sid]
            if (pending and not events) or (changed and not any(event["bonus"] for event in events)):
                continue
            close = int(panel.arrays["close"][row])
            if close > 0:
                current[sid] = str(dec(close))
                sources[sid] = {"price": current[sid], "price_date": day, "status": "current_close"}
            elif panel.arrays["suspended"][row] == 1 and sid in self._last_close:
                price_date = self._last_close_dates[sid]
                crossed = sorted((event for event in self.corporate.by_security.get(sid, [])
                    if price_date < event["ex_date"] <= day), key=lambda event: (event["ex_date"], event["event_id"]))
                price = Decimal(self._last_close[sid])
                if crossed:
                    resolved = self.rules.opening(day, sid, self._rule_state(row))
                    if not resolved.get("rule"):
                        continue
                    rule = trading_rule(resolved["rule"])
                    for ex in sorted({event["ex_date"] for event in crossed}):
                        for event in (event for event in crossed if event["ex_date"] == ex):
                            price = (price - event["price_cash"]) / (event["retained_ratio"] + event["price_share_change"])
                        price = rule.price(price)
                    if price <= 0:
                        continue
                frozen[sid] = str(price)
                sources[sid] = {"price": frozen[sid], "price_date": price_date,
                    "status": "known_halt_corporate_adjusted" if crossed else "known_halt_last_close"}
                if crossed:
                    sources[sid].update(corporate_event_ids=[event["event_id"] for event in crossed],
                        price_units_date=crossed[-1]["ex_date"], original_close=self._last_close[sid])
        return current, frozen, sources

    def signal_market(self, day_ordinal, execute_date, securities):
        """Reference `signal_market`: T-visible execution terms, never derived."""
        panel, out = self.panel, {}
        securities = set(securities) - self._delisting_securities(execute_date)
        signal_day = panel.calendar[day_ordinal]
        problems = [{"security_id": sid, "date": day, "issue_id": issue["issue_id"]}
                    for sid in sorted(set(securities))
                    for day in (signal_day, execute_date)
                    for issue in self.corporate.issues_by_sid.get(sid, [])
                    if issue_affects_market(issue, day)]
        if problems:
            self._corporate_failure = {"date": signal_day, "phase": "candidate_or_held_market_terms", "problems": problems}
            raise RuntimeError("corporate candidate terms incomplete: " + ", ".join(sorted({p["security_id"] for p in problems})))
        day = panel.calendar[day_ordinal]
        current_prices, frozen_prices, price_sources = self._closing_prices(day_ordinal)
        valuation_prices = {**frozen_prices, **current_prices}
        rows = panel.day_slice(day_ordinal)
        ordinals = panel.arrays["sid"][rows]
        wanted = {self._ordinal(sid) for sid in securities}
        for position, row in enumerate(rows):
            ordinal = int(ordinals[position])
            if ordinal not in wanted:
                continue
            row = int(row)
            sid = panel.securities[ordinal]["security_id"]
            close = panel.arrays["close"][row]
            entry = {"close": valuation_prices.get(sid),
                     "valuation_price": price_sources.get(sid),
                     "eligible": (bool(self.funnel.membership[ordinal, day_ordinal] == 1)
                                  if self.funnel is not None else
                                  self.strategy_adapter.membership(sid, day)["status"] == "included"),
                     "known_at": None, "known_at_assumption": "business_date_exploration"}
            resolved = self.rules.signal(day, execute_date, sid, self._rule_state(row))
            if resolved.get("rule"):
                entry["rule"] = resolved["rule"]
                entry["rule_evidence"] = resolved.get("rule_evidence")
                limits = resolved.get("price_limits") or {}
                entry["price_limits"] = limits
                if entry["close"] is not None and limits.get("limited"):
                    known = self.corporate.known_events(day, execute_date, sid)
                    self._require_corporate_evidence(known, day, "candidate_price_terms")
                    entry.update(C.frozen_terms(known, entry["close"], trading_rule(entry["rule"]), limits))
            else:
                self._rule_blocked[sid] = {"security_id": sid, "execute_date": execute_date,
                                           "gaps": resolved.get("gaps", []), "reason": "rule_not_known_at_signal"}
            if self.spec["kind"] == "bbi_pullback" and entry.get("upper_price") and entry.get("reference_price"):
                low, bar_close = panel.arrays["low"][row], close
                if low > 0 and bar_close > 0:
                    ref = Decimal(entry["reference_price"])
                    entry["buy_open_min"] = str(dec(low) * Decimal(self.spec["buy_conditions"]["gap_guard"]) * ref / dec(bar_close))
                    entry["buy_open_max"] = str(ref + (Decimal(entry["upper_price"]) - ref)
                                                * Decimal(self.spec["buy_conditions"]["open_gain_fraction"]))
            out[sid] = entry
        return out

    def _rule_state(self, row):
        return {key: None if self.panel.arrays[key][row] == -1 else bool(self.panel.arrays[key][row])
                for key in ("st", "delisting")}

    def opening_market(self, day_ordinal, securities):
        """Reference `opening_market` for the securities the plan actually names."""
        panel, out = self.panel, {}
        day = panel.calendar[day_ordinal]
        rows = panel.day_slice(day_ordinal)
        ordinals = panel.arrays["sid"][rows]
        wanted = {self._ordinal(sid) for sid in securities}
        for position, row in enumerate(rows):
            ordinal = int(ordinals[position])
            if ordinal not in wanted:
                continue
            row = int(row)
            sid = panel.securities[ordinal]["security_id"]
            resolved = self.rules.opening(day, sid, self._rule_state(row))
            rule_raw = resolved.get("rule")
            entry = {"date": day,
                     "open": None if panel.arrays["open"][row] <= 0 else str(dec(panel.arrays["open"][row])),
                     "suspended": None if panel.arrays["suspended"][row] == -1 else bool(panel.arrays["suspended"][row]),
                     "limit_up": None if panel.arrays["limit_up"][row] <= 0 else str(dec(panel.arrays["limit_up"][row])),
                     "limit_down": None if panel.arrays["limit_down"][row] <= 0 else str(dec(panel.arrays["limit_down"][row])),
                     "price_limit_status": ["limited", "unlimited", "unknown", "none"][int(panel.arrays["price_limit_status"][row])],
                     "volume": None if panel.arrays["volume"][row] <= 0 else str(dec(panel.arrays["volume"][row])),
                     "adj_factor": None if np.isnan(panel.arrays["adj_factor"][row]) else repr(float(panel.arrays["adj_factor"][row])),
                     "adj_factor_known_at": None, "known_at": None,
                     "corporate_action_pending": bool(panel.arrays["corporate_action_pending"][row]),
                     "share_unit_changed": bool(panel.arrays["share_unit_changed"][row]),
                     "opening_blocked": (None if panel.arrays["opening_blocked"][row] < 0
                                         else bool(panel.arrays["opening_blocked"][row]))}
            if self.joinquant_target_shares and panel.securities[ordinal].get("board") in ("STAR", "star"):
                entry["requires_market_order_protection"] = True
            opening_original = self.recorded_openings.get((day, panel.securities[ordinal]["code"]))
            if opening_original:
                entry["no_opening_print_source"] = opening_original
            entry["rule"] = rule_raw or {}  # missing evidence cannot fall back to T's rule
            entry["rule_evidence"] = resolved.get("rule_evidence")
            entry["rule_gaps"] = resolved.get("gaps", [])
            reconciled = self._corporate_reconciled.get(day, {}).get(sid)
            if reconciled and not self.corporate.blocked(day, sid):
                share_covered = not entry["share_unit_changed"] or reconciled["has_share_change"]
                if share_covered:
                    entry["corporate_action_pending"] = False
                    entry["share_unit_changed"] = False
                    entry["corporate_action_check"] = deepcopy(reconciled)
            if rule_raw:
                offset = int(rule_raw.get("t_plus", 1))
                if day_ordinal + offset < len(panel.calendar):
                    entry["sellable_date"] = panel.calendar[day_ordinal + offset]
            out[sid] = entry
        return out

    def _range(self, ordinal):
        """Row half-open range of one security (rows are sorted by security)."""
        bounds = getattr(self, "_bounds", None)
        if bounds is None:
            sid_array = self.panel.arrays["sid"]
            count = np.bincount(sid_array, minlength=len(self.panel.securities))
            bounds = np.concatenate([[0], np.cumsum(count)])
            self._bounds = bounds
        return int(bounds[ordinal]), int(bounds[ordinal + 1])

    def _ordinal(self, security_id):
        cache = getattr(self, "_ordinal_cache", None)
        if cache is None:
            cache = {row["security_id"]: i for i, row in enumerate(self.panel.securities)}
            self._ordinal_cache = cache
        return cache[security_id]

    # -- reference-shaped context for exits ----------------------------------
    def _bar_dict(self, row):
        panel = self.panel
        value = {"security_id": panel.securities[int(panel.arrays["sid"][row])]["security_id"],
                 "date": panel.calendar[int(panel.arrays["date"][row])],
                 "open": str(dec(panel.arrays["open"][row])), "high": str(dec(panel.arrays["high"][row])),
                 "low": str(dec(panel.arrays["low"][row])), "close": str(dec(panel.arrays["close"][row])),
                 "adj_factor": None if np.isnan(panel.arrays["adj_factor"][row]) else repr(float(panel.arrays["adj_factor"][row])),
                 "suspended": None if panel.arrays["suspended"][row] == -1 else bool(panel.arrays["suspended"][row]),
                 "st": None if panel.arrays["st"][row] == -1 else bool(panel.arrays["st"][row]),
                 "delisting": None if panel.arrays["delisting"][row] == -1 else bool(panel.arrays["delisting"][row]),
                 "circ_mv": None, "circ_mv_unit": "wan_yuan"}
        return value

    def exit_context(self, day_ordinal, lots):
        panel = self.panel
        day = panel.calendar[day_ordinal]
        rows = panel.day_slice(day_ordinal)
        by_ordinal = {int(panel.arrays["sid"][row]): int(row) for row in rows}
        current, history = {}, {}
        for lot in lots:
            sid = lot["security_id"]
            ordinal = self._ordinal(sid)
            row = by_ordinal.get(ordinal)
            if row is None:
                continue
            bar = self._bar_dict(row)
            allowed_frozen = getattr(self, "_frozen_close_for_day", self._last_close)
            if self.exit_policy == "frozen_close" and bar.get("suspended") is True and sid in allowed_frozen:
                # U-05 option B: a halted name is valued and decided on at the
                # last known close, exactly as the specification values it.
                frozen = allowed_frozen[sid]
                bar = dict(bar, open=frozen, high=frozen, low=frozen, close=frozen,
                           suspended=False, frozen_price=True)
            current[sid] = bar
            begin, stop = self._range(ordinal)
            ids = np.arange(begin, stop)
            # The BBI contract counts effective bars, not calendar rows.
            # A long halt must not evict pre-halt observations from its window.
            ids = ids[(panel.arrays["date"][ids] <= day_ordinal)
                      & (panel.arrays["suspended"][ids] != 1)][-80:]
            history[sid] = [self._bar_dict(int(item)) for item in ids]
        return {"date": day, "current": current, "history": history,
                "calendar_through_date": panel.calendar[:day_ordinal + 1],
                "securities": sorted({lot["security_id"] for lot in lots})}

    # -- corporate -----------------------------------------------------------
    def _require_corporate_evidence(self, events, day, phase):
        problems = [{"event_id": event["event_id"], "security_id": event["security_id"],
                     "findings": self.corporate_evidence_gaps[event["event_id"]]}
                    for event in events if event["event_id"] in self.corporate_evidence_gaps]
        if problems:
            self._corporate_failure = {"date": day, "phase": phase, "problems": problems}
            raise RuntimeError("actual corporate event evidence incomplete: " +
                               ", ".join(sorted({p["security_id"] for p in problems})))

    def _register_corporate_rights(self, day, account):
        """Capture record-date closing lots after that day's trading."""
        events = self.corporate.by_record_date.get(day, [])
        issues = self.corporate.issues_by_record_date.get(day, [])
        if not events and not issues:
            return account
        with self.store.freeze(), self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            account = execution._account(db, self.account_id)
            held = {lot["security_id"] for lot in account["lots"] if lot["quantity"]}
            self._require_corporate_evidence([event for event in events if event["security_id"] in held],
                                             day, "held_record_close")
            state = account.setdefault("rebuild_corporate", {})
            registrations = state.setdefault("registrations", {})
            registered = []
            for event in events:
                identity, sid = event["event_id"], event["security_id"]
                if identity in registrations:
                    continue
                lots = [deepcopy(lot) for lot in account["lots"] if lot["security_id"] == sid]
                registrations[identity] = {
                    "security_id": sid, "record_date": day, "lots": lots,
                    "quantity": sum(lot["quantity"] for lot in lots),
                    "account_event_id": account["last_event_id"],
                    "source": "record_date_close",
                }
                registered.append({"event_id": identity, "security_id": sid,
                                   "quantity": registrations[identity]["quantity"]})
            unresolved = state.setdefault("unresolved_registrations", {})
            for issue in issues:
                sid, identity = issue["security_id"], issue["issue_id"]
                lots = [deepcopy(lot) for lot in account["lots"] if lot["security_id"] == sid]
                if not lots or identity in unresolved:
                    continue
                unresolved[identity] = {"security_id": sid, "record_date": day,
                    "ex_date": issue["parsed_dates"]["ex_date"], "lots": lots,
                    "quantity": sum(lot["quantity"] for lot in lots), "source_issue": issue}
                registered.append({"issue_id": identity, "security_id": sid,
                                   "quantity": unresolved[identity]["quantity"], "unresolved": True})
            if registered:
                account["latest_balance_date"] = day
                at = datetime.fromisoformat(day + "T15:01:00+08:00").astimezone(ZONE)
                account = execution._append(db, account, "corporate_registration",
                                            "corporate-registration:" + day,
                                            {"date": day, "registrations": registered}, at)
        return account

    def _check_corporate_completeness(self, day, account, *, terminal=False):
        """Check owned and registered rights independently of today's orders."""
        problems = []
        if terminal:
            for claim_id, claim in account.get("conversion_claims", {}).items():
                problems.append({"security_id": claim["security_id"], "target_security_id": claim["target_security_id"],
                                 "reason": "unresolved_share_exchange_claim", "claim_id": claim_id,
                                 "scheduled_listing_date": claim["share_listing_date"]})
        for identity, registered in account.get("rebuild_corporate", {}).get("unresolved_registrations", {}).items():
            ex = registered.get("ex_date")
            if registered["quantity"] and (terminal or not ex or ex <= day):
                problems.append({"issue_id": identity, "security_id": registered["security_id"],
                                 "reason": "unresolved_registered_right", "registration": registered})
        for sid in sorted({lot["security_id"] for lot in account["lots"]}):
            for issue in self.corporate.issues_by_sid.get(sid, []):
                if issue_affects_market(issue, day):
                    problems.append({"security_id": sid, "reason": "unresolved_held_corporate_action",
                                     "source_issue": issue})
            row = self._row(self.index_of[day], self._ordinal(sid))
            if row is None:
                continue
            pending = bool(self.panel.arrays["corporate_action_pending"][row])
            share_change = bool(self.panel.arrays["share_unit_changed"][row])
            covered = [event for event in self.corporate.ex_date_events(day) if event["security_id"] == sid]
            if (pending or share_change) and (not covered or (share_change and not any(event["bonus"] for event in covered))):
                problems.append({"security_id": sid, "reason": "unresolved_held_price_units",
                                 "corporate_action_pending": pending, "share_unit_changed": share_change})
        if problems:
            self._corporate_failure = {"date": day, "problems": problems}
            raise RuntimeError(f"corporate rights incomplete on {day}: " +
                               ", ".join(sorted({item["security_id"] for item in problems})))

    def _dividend_tax(self, day, lots, cash_per_share):
        """The observed JQ simulator deducts 20% at every holding duration.

        ``none`` keeps the original gross-dividend research specification.
        Personal tax assessed on a later sale is a different model.
        """
        selected = C.profile(self.dividend_tax)
        quantity = sum(lot["quantity"] for lot in lots)
        return money(Decimal(quantity) * cash_per_share * selected["tax_rate"])

    def _exchange_pass(self, day, *, phase="open"):
        """Move old lots through a pending claim into successor lots, never cash trades.

        A same-day record/entitlement is processed only after that session's
        fills and record-close snapshot. This is required by issuer terms such
        as 601299's 2015-05-20 close-of-business conversion.
        """
        if phase not in {"open", "record_close"}:
            raise ValueError("未知换股处理阶段: " + phase)
        changes = {"exchange_entitlements": [], "exchange_listings": [], "exchange_cash": [],
                   "cancelled_exchange_orders": [], "consumed_registrations": []}
        if phase == "open":
            candidates = self.corporate.exchange_by_entitlement.get(day, []) + self.corporate.exchange_by_listing.get(day, [])
        else:
            candidates = [event for event in self.corporate.exchange_by_entitlement.get(day, [])
                          if event["record_date"] == day] + self.corporate.exchange_by_listing.get(day, [])
        events = {event["event_id"]: event for event in candidates}
        if not events:
            return changes
        if not hasattr(self, "_corporate_start"):
            self._corporate_start = day
        # Cancel old-code orders before execute_open can turn a delisted market
        # absence into a false pending obligation. Other securities stay intact.
        for event in events.values():
            if phase != "open" or event["entitlement_date"] != day:
                continue
            account = execution.get_account(self.store, self.account_id)
            candidates = [order for plan in account["active_plans"].values() for order in plan["orders"]
                          if order["security_id"] == event["security_id"]
                          and order["status"] in {"pending", "unknown", "pending_sell_transferred"}]
            candidates += [order for order in account["pending_sells"].values()
                           if order["security_id"] == event["security_id"]]
            order_ids = sorted({order["order_id"] for order in candidates})
            if order_ids:
                receipt = execution.invalidate_orders(self.store, self.account_id, order_ids,
                    business_event_id="exchange-cancel:" + event["event_id"] + ":" + day,
                    reason="share_exchange_old_security_orders_cancelled_for_replan",
                    evidence={"event_id": event["event_id"], "terms_sha256": event["terms_sha256"],
                              "source_refs": event["source_refs"]})
                changes["cancelled_exchange_orders"].append({"event_id": event["event_id"],
                    "security_id": event["security_id"], "order_ids": order_ids, "receipt": receipt["status"]})
        with self.store.freeze(), self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            account = execution._account(db, self.account_id)
            state = account.setdefault("rebuild_corporate", {})
            registrations = state.setdefault("registrations", {})
            entitled = state.setdefault("exchange_entitlements", [])
            listed = state.setdefault("exchange_listings", [])
            claims = account.setdefault("conversion_claims", {})
            for event in self.corporate.exchange_by_entitlement.get(day, []):
                identity, sid = event["event_id"], event["security_id"]
                if identity in entitled:
                    continue
                if phase == "open" and event["record_date"] == day:
                    # 登记日收市后才确定权益；开盘只取消旧代码委托。
                    continue
                registration = registrations.get(identity)
                if registration is None:
                    initial = [lot for lot in self.initial_lots if lot["security_id"] == sid]
                    if event["record_date"] < self._corporate_start and not initial:
                        registration = {"security_id": sid, "record_date": event["record_date"],
                                        "lots": [], "source": "empty_account_at_start"}
                    else:
                        raise ValueError(f"缺少换股登记日完整持仓: {sid} / {event['record_date']} / {identity}")
                if registration["security_id"] != sid or registration["record_date"] != event["record_date"]:
                    raise ValueError(f"换股登记与条款不一致: {identity}")
                held = registration["lots"]
                current = {lot["lot_id"]: lot for lot in account["lots"] if lot["security_id"] == sid}
                if held:
                    self._require_corporate_evidence([event], day, "exchange_entitlement")
                if (sum(lot["quantity"] for lot in current.values()) != sum(lot["quantity"] for lot in held)
                        or any(lot["lot_id"] not in current or current[lot["lot_id"]]["quantity"] != lot["quantity"] for lot in held)):
                    raise ValueError(f"换股登记后持仓发生变化，缺少权益归属证据: {identity}")
                allocations = C.exchange_allocation(event, held)
                for allocation in allocations:
                    old = deepcopy(current[allocation["lot_id"]])
                    quantity, compensation = allocation["new_quantity"], allocation["cash_compensation"]
                    amount = money(compensation)
                    if amount != compensation:
                        raise ValueError("零碎股现金补偿必须精确到分")
                    claim_id = "exchange-claim-" + digest([identity, old["lot_id"]])
                    record = {"event_id": identity, "claim_id": claim_id, "security_id": sid,
                              "target_security_id": event["target_security_id"],
                              "source_lot_id": old["lot_id"], "old_quantity": old["quantity"],
                              "new_quantity": quantity, "carried_cost": old["cost"],
                              "buy_date": old["buy_date"], "cash_compensation": str(amount),
                              "source_refs": event["source_refs"], "terms_sha256": event["terms_sha256"]}
                    if quantity:
                        if claim_id in claims:
                            raise ValueError(f"换股待到账权益重复: {claim_id}")
                        claims[claim_id] = {"event_id": identity, "security_id": sid,
                            "target_security_id": event["target_security_id"], "quantity": quantity,
                            "cost": old["cost"], "source_lot": old, "reference_price": str(event["reference_price"]),
                            "entitlement_date": day, "share_listing_date": event["share_listing_date"],
                            "terms_sha256": event["terms_sha256"], "source_refs": event["source_refs"]}
                    if amount:
                        receivable_id = identity + ":fractional:" + old["lot_id"]
                        account.setdefault("receivables", {})[receivable_id] = {
                            "security_id": sid, "entitlement_date": day, "record_date": event["record_date"],
                            "original_amount": str(amount), "remaining_amount": str(amount),
                            "pay_date": event["cash_payment_date"], "entitlement_source": "rebuild-exchange-fraction",
                            "profile": "exchange_fraction_no_dividend_tax", "source_refs": event["source_refs"]}
                        changes["exchange_cash"].append({"event_id": receivable_id, "exchange_event_id": identity,
                            "security_id": sid, "gross": str(amount), "tax": "0.00", "amount": str(amount),
                            "entitled_lots": [{"lot_id": old["lot_id"], "gross": str(amount),
                                               "tax": "0.00", "amount": str(amount)}],
                            "pay_date": event["cash_payment_date"], "source_refs": event["source_refs"]})
                    changes["exchange_entitlements"].append(record)
                owned = {lot["lot_id"] for lot in held}
                account["lots"] = [lot for lot in account["lots"] if lot["lot_id"] not in owned]
                registrations.pop(identity, None)
                entitled.append(identity)
                changes["consumed_registrations"].append(identity)
            for event in self.corporate.exchange_by_listing.get(day, []):
                identity = event["event_id"]
                target = event["target_security_id"]
                pending = {key: claim for key, claim in claims.items() if claim["event_id"] == identity}
                if not pending:
                    continue
                if identity in listed:
                    raise ValueError(f"换股上市事件重复: {identity}")
                security = self.panel.securities[event["target_ordinal"]]
                row = self._row(self.index_of[day], event["target_ordinal"])
                if (row is None or self.panel.arrays["close"][row] <= 0
                        or self.panel.arrays["suspended"][row] == 1
                        or (security.get("list_date") and security["list_date"] > day)
                        or (security.get("delist_date") and security["delist_date"] < day)):
                    raise ValueError(f"换股目标在实际可卖日缺少有效身份和估值行情: {identity} / {target}")
                for claim_id, claim in pending.items():
                    old, quantity = claim["source_lot"], claim["quantity"]
                    new_id = "v04-lot-" + digest([claim_id, "listed"])
                    if any(lot["lot_id"] == new_id for lot in account["lots"]):
                        raise ValueError(f"换股到账批次重复: {new_id}")
                    new = deepcopy(old)
                    new.update(lot_id=new_id, security_id=target, quantity=quantity,
                        sellable_date=day, fill_price=str(Decimal(claim["cost"]) / quantity), cost=claim["cost"],
                        corporate_entitlement_date=claim["entitlement_date"], corporate_parent_lot_id=old["lot_id"],
                        corporate_exchange_event_id=identity,
                        anchors={**old.get("anchors", {}), "corporate_origin": identity,
                                 "corporate_record_date": event["record_date"], "corporate_source_security_id": old["security_id"]})
                    account["lots"].append(new)
                    changes["exchange_listings"].append({"event_id": identity, "claim_id": claim_id,
                        "security_id": old["security_id"], "target_security_id": target,
                        "parent_lot_id": old["lot_id"], "created_lots": [{"lot_id": new_id,
                            "parent_lot_id": old["lot_id"], "quantity": quantity}],
                        "quantity": quantity, "carried_cost": claim["cost"], "buy_date": old["buy_date"],
                        "share_listing_date": day, "source_refs": event["source_refs"]})
                    del claims[claim_id]
                listed.append(identity)
            if any(changes[key] for key in ("exchange_entitlements", "exchange_listings", "exchange_cash", "cancelled_exchange_orders")):
                account["latest_balance_date"] = day
                at = datetime.fromisoformat(day + ("T15:02:00" if phase == "record_close" else "T08:40:00") + "+08:00").astimezone(ZONE)
                execution._append(db, account, "share_exchange", "share-exchange:" + phase + ":" + day,
                                  {"date": day, "phase": phase, "changes": changes}, at)
        return changes

    def _corporate_pass(self, day, account):
        """Settle registered rights before the opening auction, then pay cash."""
        corporate = self.corporate
        C.profile(self.dividend_tax)
        if not hasattr(self, "_corporate_start"):
            self._corporate_start = day
        changes = {"bonus": [], "cash": [], "paid": [], "blocked": [], "consumed_registrations": [],
                   "order_adjustments": []}
        with self.store.freeze(), self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            account = execution._account(db, self.account_id)
            state = account.setdefault("rebuild_corporate", {})
            registrations = state.setdefault("registrations", {})
            events = corporate.transfer_by_entitlement.get(day, []) + corporate.ex_date_events(day)
            if events and state.get("processed_date") != day:
                state.update(processed_date=day, processed_events=[], reconciled={})
            for event in events:
                identity = event["event_id"]
                if identity in state["processed_events"]:
                    continue
                sid, bonus, cash = event["security_id"], event["bonus"], event["cash"]
                registration = registrations.get(identity)
                if registration is None:
                    # A fresh empty account has no ownership before its start.
                    # Seeded holdings cannot reconstruct an earlier record close.
                    initial = [lot for lot in self.initial_lots if lot["security_id"] == sid]
                    if event["record_date"] < self._corporate_start and not initial:
                        registration = {"security_id": sid, "record_date": event["record_date"],
                                        "lots": [], "source": "empty_account_at_start"}
                    else:
                        raise ValueError(f"缺少登记日持仓记录: {sid} / {event['record_date']} / {identity}；"
                                         "请从登记日前开始回测，或提供该登记日的完整持仓记录")
                if registration["security_id"] != sid or registration["record_date"] != event["record_date"]:
                    raise ValueError(f"登记权益与公司行为不一致: {identity}")
                held = registration["lots"]
                transforms = {}
                if held:
                    self._require_corporate_evidence([event], day, "distribution_entitlement")
                    terms = C.settlement_terms(event, self.dividend_tax, self.panel.calendar, self.index_of)
                    if bonus > 0:
                        created = []
                        fractional = C.simulated_distribution_allocation(event, held, account["account_id"],
                            getattr(self, "fractional_shares", "require_evidence"))
                        if fractional is not None:
                            event = {**event, "fractional_allocation": fractional}
                        allocations = C.distribution_allocation(event, held, account["account_id"])
                        for lot, allocation in zip(held, allocations):
                            extra = allocation["bonus_quantity"]
                            if not extra:
                                continue
                            new = dict(lot)
                            new.update(lot_id="v04-lot-" + digest([lot["lot_id"], identity]), quantity=extra,
                                       sellable_date=terms["sellable_date"],
                                       fill_price=lot["fill_price"], cost="0.00",
                                       corporate_entitlement_date=day,
                                       corporate_parent_lot_id=lot["lot_id"],
                                       anchors={**lot.get("anchors", {}), "corporate_origin": identity,
                                                "corporate_record_date": event["record_date"]})
                            # buy_date is inherited: distribution is not a new purchase.
                            created.append(new)
                            current = next((item for item in account["lots"] if item["lot_id"] == lot["lot_id"]), None)
                            if current is not None:
                                transforms[lot["lot_id"]] = {
                                    "original_quantity": current["quantity"], "retained_quantity": current["quantity"],
                                    "bonus_quantity": extra, "bonus_lot_id": new["lot_id"]}
                        account["lots"].extend(created)
                        changes["bonus"].append({"security_id": sid, "event_id": identity,
                                                 "record_date": event["record_date"], "ratio": str(bonus),
                                                 "lots": len(created), "shares": sum(item["quantity"] for item in created),
                                                 "created_lots": [{"lot_id": item["lot_id"],
                                                                   "parent_lot_id": item["corporate_parent_lot_id"],
                                                                   "quantity": item["quantity"]} for item in created],
                                                 "source": event["source"],
                                                 "source_refs": sorted(set(event["source_refs"]) | set(
                                                     event.get("fractional_allocation", {}).get("source_refs", []))),
                                                 **({"account_fractional_allocation": event["fractional_allocation"]}
                                                    if event.get("fractional_allocation") is not None else {}), **terms})
                    if cash > 0:
                        quantity = sum(lot["quantity"] for lot in held)
                        gross = money(cash * quantity)
                        tax = self._dividend_tax(day, held, cash)
                        amount = money(gross - tax)
                        # Cumulative rounding attributes cents to original lots
                        # while preserving the exact event-level cash and tax.
                        entitlements = []
                        assigned_gross = assigned_tax = ZERO
                        assigned_quantity = 0
                        rate = C.profile(self.dividend_tax)["tax_rate"]
                        for lot in held:
                            assigned_quantity += lot["quantity"]
                            cumulative_gross = money(cash * assigned_quantity)
                            cumulative_tax = money(cash * assigned_quantity * rate)
                            lot_gross = cumulative_gross - assigned_gross
                            lot_tax = cumulative_tax - assigned_tax
                            entitlements.append({"lot_id": lot["lot_id"], "quantity": lot["quantity"],
                                                 "buy_date": lot["buy_date"], "gross": str(lot_gross),
                                                 "tax": str(lot_tax), "amount": str(money(lot_gross - lot_tax))})
                            assigned_gross, assigned_tax = cumulative_gross, cumulative_tax
                        account.setdefault("receivables", {})[identity] = {
                            "security_id": sid, "entitlement_date": day,
                            "record_date": event["record_date"], "original_amount": str(amount),
                            "remaining_amount": str(amount), "pay_date": terms["pay_date"],
                            "entitlement_source": "rebuild-distribution", "profile": terms["profile"],
                            "source_refs": event["source_refs"]}
                        changes["cash"].append({"security_id": sid, "event_id": identity,
                                                "record_date": event["record_date"], "quantity": quantity,
                                                "amount": str(amount), "gross": str(gross), "tax": str(tax),
                                                "cash_gross_per_share": str(cash), "entitled_lots": entitlements,
                                                "source": event["source"], "source_refs": event["source_refs"], **terms})
                # The same revision function handles both active plans and
                # until-fill obligations, including a separate bonus-share sell.
                before_orders = {order["order_id"]: deepcopy(order)
                    for group in [*(plan["orders"] for plan in account["active_plans"].values()),
                                  list(account["pending_sells"].values())] for order in group}
                _adjust_orders(account, C.action_terms(event), transforms, {"date": day})
                revised = [deepcopy(order) for group in [
                    *(plan["orders"] for plan in account["active_plans"].values()),
                    list(account["pending_sells"].values())] for order in group
                    if order != before_orders.get(order["order_id"])]
                changes["order_adjustments"].append({"security_id": sid, "event_id": identity,
                    "revision_id": event["revision_id"], "orders": revised,
                    "source_refs": event["source_refs"]})
                if event.get("kind") != "share_transfer":
                    reconciled = state.setdefault("reconciled", {}).setdefault(sid, {
                        "status": "verified_adjusted", "event_ids": [], "revision_ids": [],
                        "has_share_change": False, "source_refs": []})
                    reconciled["event_ids"].append(identity)
                    reconciled["revision_ids"].append(event["revision_id"])
                    reconciled["has_share_change"] |= bonus > 0
                    reconciled["source_refs"] = sorted(set(reconciled["source_refs"]) | set(event["source_refs"]))
                registrations.pop(identity, None)
                state["processed_events"].append(identity)
                changes["consumed_registrations"].append(identity)
            for identity, receivable in account.get("receivables", {}).items():
                due = receivable.get("pay_date")
                if receivable.get("entitlement_source") not in {"rebuild-distribution", "rebuild-exchange-fraction"} or not due or due > day:
                    continue
                if Decimal(receivable["remaining_amount"]) > 0:
                    amount = Decimal(receivable["remaining_amount"])
                    account["cash"] = str(money(Decimal(account["cash"]) + amount))
                    receivable["remaining_amount"] = "0.00"
                    changes["paid"].append({"security_id": receivable["security_id"], "event_id": identity,
                                            "amount": str(amount), "scheduled_pay_date": due,
                                            "profile": receivable["profile"]})
            if any(changes[key] for key in ("bonus", "cash", "paid", "consumed_registrations")):
                account["latest_balance_date"] = day
                at = datetime.fromisoformat(day + "T08:45:00+08:00").astimezone(ZONE)
                account = execution._append(db, account, "corporate_event",
                                            "corporate:" + day + ":" + digest(changes)[:8],
                                            {"date": day, "changes": changes}, at)
            if not hasattr(self, "_corporate_reconciled"):
                self._corporate_reconciled = {}
            if state.get("processed_date") == day:
                self._corporate_reconciled[day] = deepcopy(state.get("reconciled", {}))
        return account, changes

    # -- liquidity -----------------------------------------------------------
    def _apply_liquidity_caps(self, day, market):
        """Share a security's session participation limit across all its orders.

        The cap is written into the plan *before* settlement, so the delivered
        ledger's cash check, T+n stamp and fee arithmetic all see the reduced
        quantity and the fill stays internally consistent.  A buy remainder is
        dropped (the strategy re-signals every session anyway); a sell remainder
        is carried as an explicit obligation and retried next session.
        """
        records = []
        with self.store.freeze(), self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            account = execution._account(db, self.account_id)
            candidates = []
            for plan in account["active_plans"].values():
                if plan["execute_date"] == day and plan["status"] == "effective":
                    candidates.extend((order, plan["execution_config"], "plan") for order in plan["orders"]
                                      if order["status"] == "pending")
            for order in account.get("pending_sells", {}).values():
                if order.get("last_attempt_date") != day:
                    candidates.append((order, order["execution_config"], "pending_sell"))
            candidates.sort(key=lambda item: (item[0]["side"] == "buy", item[0].get("priority", 0), item[0]["order_id"]))
            used = {}
            for order, config, source in candidates:
                row = market.get(order["security_id"]) or {}
                if not row.get("rule"):
                    # Let the execution ledger report the missing rule; a
                    # volume cap must not hide an unknown execution input.
                    continue
                rule = trading_rule(row["rule"])
                raw = row.get("volume")
                volume = Decimal(raw) if raw else ZERO
                quantity = int(order["quantity"])
                sid = order["security_id"]
                available = max(0, int(volume * self.participation) - used.get(sid, 0))
                allowed = min(available, quantity)
                if order["side"] == "buy":
                    allowed = rule.buy_quantity(allowed)
                else:
                    held = next(lot["quantity"] for lot in account["lots"] if lot["lot_id"] == order["lot_id"])
                    allowed = rule.sell_quantity(allowed, held)
                used[sid] = used.get(sid, 0) + allowed
                if allowed >= quantity:
                    continue
                records.append({"order_id": order["order_id"], "security_id": order["security_id"],
                                "side": order["side"], "lot_id": order.get("lot_id"), "source": source,
                                "quantity": quantity, "allowed": allowed, "deferred": quantity - allowed,
                                "volume": str(volume), "execution_config": config,
                                "strategy_version": order["strategy_version"], "exit_version": order["exit_version"]})
                self._cap_templates[order["order_id"]] = deepcopy(order)
                if allowed:
                    order["quantity"] = allowed
                else:
                    order["status"] = "cancelled"
                    order["execution_reason"] = "liquidity_participation_zero"
                    if source == "pending_sell":
                        # execute_open visits every item in pending_sells;
                        # remove this zero-cap attempt and restore it below.
                        account["pending_sells"].pop(order["order_id"], None)
            if records:
                at = datetime.fromisoformat(day + "T09:20:00+08:00").astimezone(ZONE)
                execution._append(db, account, "liquidity_cap", "liquidity:" + day,
                                  {"date": day, "participation": str(self.participation), "caps": records}, at)
        self.cap_log.extend({"date": day, **{key: value for key, value in record.items() if key != "execution_config"}}
                            for record in records)
        return records

    def _defer_capped_remainders(self, day, caps, account, fills):
        """Keep every unsold share reserved until its existing exit fills."""
        deferred = [record for record in caps if record["side"] == "sell" and record["deferred"]]
        if not deferred:
            return account, 0
        filled = {}
        for fill in fills:
            if fill["side"] == "sell":
                identity = fill.get("split_from_order_id", fill["order_id"])
                filled[identity] = filled.get(identity, 0) + fill["quantity"]
        with self.store.freeze(), self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current = execution._account(db, self.account_id)
            records = []
            for record in deferred:
                identity = record["order_id"]
                remaining = record["quantity"] - filled.get(identity, 0)
                template = deepcopy(self._cap_templates.pop(identity))
                template.update(quantity=remaining, status="pending", execution_config=record["execution_config"],
                                last_attempt_date=day, last_attempt_status="rejected",
                                last_attempt_reason="liquidity_participation_remainder")
                for child_id, child in list(current["pending_sells"].items()):
                    if child.get("split_from_order_id") == identity:
                        del current["pending_sells"][child_id]
                current["pending_sells"][identity] = template
                records.append({"order_id": identity, "quantity": remaining})
            at = datetime.fromisoformat(day + "T09:35:00+08:00").astimezone(ZONE)
            account = execution._append(db, current, "sell_liquidity_remainder", "sell-remainder:" + day,
                                        {"date": day, "remaining": records}, at)
        return account, len(records)

    def _opening_marks(self, day, market):
        """Adjust cached pre-open marks for crossed distributions, never E close."""
        marks = dict(self._last_close)
        for sid, row in market.items():
            if sid not in marks or not row.get('suspended'):
                continue
            price_date = self._last_close_dates[sid]
            crossed = sorted((event for event in self.corporate.by_security.get(sid, [])
                              if price_date < event['ex_date'] <= day), key=lambda event: (event['ex_date'], event['event_id']))
            if not crossed:
                continue
            rule = trading_rule(row.get('rule'))
            if rule is None:
                raise ValueError('停牌开盘估价缺少历史价格单位: ' + sid)
            price = Decimal(marks[sid])
            for ex in sorted({event['ex_date'] for event in crossed}):
                for event in (event for event in crossed if event['ex_date'] == ex):
                    price = (price - event['price_cash']) / (event['retained_ratio'] + event.get('price_share_change', event['bonus']))
                price = rule.price(price)
            marks[sid] = str(price)
        return marks

    def _delisting_securities(self, day):
        if getattr(self, "delisting_policy", "require_evidence") != "last_close_cash":
            return set()
        return {s["security_id"] for s in self.panel.securities
                if s.get("delist_date") and s["delist_date"] <= day}

    def _delisting_pass(self, day):
        """Explicit platform comparison assumption, never an exchange fill."""
        due = self._delisting_securities(day)
        # The old address is no longer tradable, but registration must still
        # see the shares when the issuer converts them into the successor.
        conversions = self.corporate.exchange_by_security
        due = {sid for sid in due if not any(
            event["share_listing_date"] >= self.panel.securities[self._ordinal(sid)]["delist_date"]
            for event in conversions.get(sid, ())
        )}
        if not due:
            return []
        account = execution.get_account(self.store, self.account_id)
        orders = [o for p in account["active_plans"].values() for o in p["orders"]
                  if o["status"] in {"pending", "unknown", "pending_sell_transferred"}]
        orders += list(account["pending_sells"].values())
        ids = sorted({o["order_id"] for o in orders if o["security_id"] in due})
        if ids:
            execution.invalidate_orders(self.store, self.account_id, ids,
                business_event_id="delisting-cancel:" + day, reason="simulated_delisting_settlement",
                evidence={"policy": self.delisting_policy, "evidence_kind": "simulation_assumption"})
        if not any(lot["security_id"] in due for lot in account["lots"]):
            return []
        with self.store.freeze(), self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            account = execution._account(db, self.account_id)
            settled = []
            for lot in account["lots"]:
                sid = lot["security_id"]
                if sid not in due:
                    continue
                price = Decimal(self._last_close.get(sid, "0"))
                price_date = self._last_close_dates.get(sid)
                if price <= 0 or not price_date or price_date >= day:
                    raise ValueError("模拟退市结算缺少退市前的有效收盘价: " + sid)
                amount = money(price * lot["quantity"])
                account["cash"] = str(money(Decimal(account["cash"]) + amount))
                security = self.panel.securities[self._ordinal(sid)]
                settled.append({"security_id": sid, "lot_id": lot["lot_id"], "quantity": lot["quantity"],
                    "price": str(price), "price_date": price_date, "amount": str(amount),
                    "delist_date": security["delist_date"], "policy": "last_close_cash",
                    "evidence_kind": "simulation_assumption", "fees": "0.00"})
            account["lots"] = [lot for lot in account["lots"] if lot["security_id"] not in due]
            execution._append(db, account, "simulated_delisting_settlement", "delisting-settle:" + day,
                {"date": day, "settlements": settled},
                datetime.fromisoformat(day + "T08:50:00+08:00").astimezone(ZONE))
        return settled

    # -- run -----------------------------------------------------------------
    def run(self, start="2012-01-04", end="2026-09-30", progress_every=250,
            checkpoint=None, resume=False, checkpoint_every=50):
        panel, spec = self.panel, self.spec
        begin, finish = self.index_of[start], self.index_of[end]
        curve_path = self.out / f"daily-{self.tag}.jsonl"
        trade_path = self.out / f"trades-{self.tag}.jsonl"
        paths = [curve_path, trade_path, self.out / f"decisions-{self.tag}.jsonl",
                 self.out / f"execution-outcomes-{self.tag}.jsonl"]
        if resume and checkpoint is None:
            raise ValueError("继续运行需要已保存的完整交易日。")
        saved = checkpoint.restore(self, paths) if resume else {}
        streams = [path.open("a" if resume else "w", encoding="utf-8") for path in paths]
        curve_stream, trade_stream, decision_stream, outcome_stream = streams
        started = time.time()
        elapsed_before = saved.get("elapsed_seconds", 0)
        fills_total = saved.get("fills_total", 0)
        unknown_days = saved.get("unknown_days", 0)
        events = saved.get("events", [])
        completed_sessions = saved.get("completed_sessions", 0)
        next_ordinal = saved.get("next_ordinal", begin)
        completed = False
        day = None
        executed = None
        failure = None
        failure_path = self.out / "run_failure.json"
        failure_path.unlink(missing_ok=True)

        def save(next_day):
            if checkpoint:
                checkpoint.save(self, streams, {"date": day, "next_ordinal": next_day,
                    "completed_sessions": completed_sessions, "fills_total": fills_total,
                    "unknown_days": unknown_days, "events": events,
                    "elapsed_seconds": elapsed_before + time.time() - started})

        try:
            if not resume:
                save(begin)
            else:
                print(f"  从保存点继续：已完成 {completed_sessions} 个交易日", flush=True)
            for day_ordinal in range(next_ordinal, finish + 1):
                day = panel.calendar[day_ordinal]
                executed = None
                settlements = self._delisting_pass(day)
                if settlements:
                    events.append({"date": day, "delisting_settlements": settlements})
                account = execution.get_account(self.store, self.account_id)
                self._check_corporate_completeness(day, account)
                exchange_changes = self._exchange_pass(day)
                exchange_keys = ("exchange_entitlements", "exchange_listings", "exchange_cash", "cancelled_exchange_orders")
                if any(exchange_changes[key] for key in exchange_keys):
                    events.append({"date": day, **{key: exchange_changes[key] for key in exchange_keys}})
                account, changes = self._corporate_pass(day, None)
                if any(changes[key] for key in ("bonus", "cash", "paid", "order_adjustments")):
                    events.append({"date": day, **{key: changes[key] for key in ("bonus", "cash", "paid", "order_adjustments")}})
                executed = None
                if day_ordinal > begin or account.get("pending_sells"):
                    securities = {plan_order["security_id"]
                                  for plan in account.get("active_plans", {}).values() for plan_order in plan["orders"]}
                    securities |= {row["security_id"] for row in account.get("pending_sells", {}).values()}
                    if self.rebalance_at_open and self._opening_intent is not None:
                        securities |= set(self._opening_intent['weights']) | {lot['security_id'] for lot in account['lots']}
                        securities |= {claim['target_security_id'] for claim in account.get('conversion_claims', {}).values()}
                    market = self.opening_market(day_ordinal, securities) if securities else {}
                    caps = self._apply_liquidity_caps(day, market) if (market and self.fill_model == "capped") else []
                    if self.rebalance_at_open and self._opening_intent is not None:
                        from lqw.opening_targets import execute_targets
                        executed = execute_targets(self.store, self.account_id, self._opening_intent,
                            market, self.configuration(), self._opening_marks(day, market), participation=self.participation,
                            joinquant_target_shares=self.joinquant_target_shares, joinquant_reference_fees=self.joinquant_reference_fees)
                        self._opening_intent = None
                    else:
                        executed = execution.execute_open(self.store, self.account_id, day, market,
                                                          business_event_id="backtest-open:" + day)
                    outcome_stream.write(json.dumps({"date": day, "outcomes": executed["outcomes"]}, ensure_ascii=False) + "\n")
                    outcome_stream.flush()
                    for fill in executed["fills"]:
                        code = panel.securities[self._ordinal(fill["security_id"])]["code"]
                        trade_stream.write(json.dumps({"date": day, "code": code, **fill}, ensure_ascii=False) + "\n")
                    fills_total += len(executed["fills"])
                    trade_stream.flush()
                    account = executed["account"]
                    if caps:
                        account, deferred = self._defer_capped_remainders(day, caps, account, executed["fills"])
                        events.append({"date": day, "liquidity_caps": len(caps), "deferred_sells": deferred})
                    if executed["status"] == "partial_unknown":
                        unknown_days += 1
                        reasons = [(row["security_id"], row["side"], row["reason"]) for row in executed["outcomes"]
                                   if row["status"] == "unknown"]
                        raise RuntimeError(f"execution unknown on {day}: {reasons}")
                account = self._register_corporate_rights(day, account)
                close_exchange_changes = self._exchange_pass(day, phase="record_close")
                if any(close_exchange_changes[key] for key in exchange_keys):
                    events.append({"date": day, **{key: close_exchange_changes[key] for key in exchange_keys}})
                    account = execution.get_account(self.store, self.account_id)
                self._check_corporate_completeness(day, account, terminal=day_ordinal == finish)
                closes, frozen_prices, price_sources = self._closing_prices(day_ordinal)
                self._last_close.update(closes)
                self._last_close_dates.update({sid: day for sid in closes})
                self._frozen_close_for_day = {**frozen_prices, **closes}
                for claim in account.get("conversion_claims", {}).values():
                    target = claim["target_security_id"]
                    if target in closes:
                        claim["valuation_date"] = day
                    if target in self._last_close_dates:
                        claim["target_last_price_date"] = self._last_close_dates[target]
                mark = valuation(account, closes, frozen_prices)
                mark["valuation_prices"] = {sid: price_sources[sid] for sid in
                    {lot["security_id"] for lot in account["lots"]} if sid in price_sources}
                mark["date"] = day
                mark["fills"] = None if executed is None else len(executed["fills"])
                mark["unknown_orders"] = None if executed is None else sum(1 for row in executed["outcomes"] if row["status"] == "unknown")
                curve_stream.write(json.dumps(mark, ensure_ascii=False) + "\n")
                completed_sessions += 1
                if mark["equity"] is None:
                    raise RuntimeError(f"holding valuation unknown on {day}: {mark['missing']}")
                if day_ordinal == finish:
                    save(finish + 1)
                    break
                execute_date = panel.calendar[day_ordinal + 1]
                lots = account["lots"]
                if self.strategy_adapter is None:
                    candidates, trace = self.funnel.candidates(day_ordinal)
                    context = self.exit_context(day_ordinal, lots)
                    exit_rows, proposals = evaluate_exits(spec, context, lots) if lots else ([], [])
                    held = {lot["security_id"] for lot in lots}
                    selling_lots = {proposal["lot_id"] for proposal in proposals}
                    selling = {lot["security_id"] for lot in lots if lot["lot_id"] in selling_lots}
                    candidates = [row for row in candidates if row["security_id"] not in selling
                                  and (spec["portfolio"]["add_to_existing"] or row["security_id"] not in held)]
                else:
                    macro = None
                    if self.research_window is not None:
                        window = self.research_window
                        macro = {"mode": "linked", "date": day, "rule_version": window["version"],
                                 "status": "allow" if window["start"] <= day <= window["end"] else "deny",
                                 "evidence_kind": "retrospective_window"}
                    candidates, trace, exit_rows, proposals = self.strategy_adapter.evaluate(
                        day_ordinal, account, exit_policy=self.exit_policy, last_close=self._frozen_close_for_day, macro=macro)
                for row in exit_rows:
                    for reason in row.get("reasons") or ["none"]:
                        self.exit_reasons[reason.split(":")[0]] = self.exit_reasons.get(reason.split(":")[0], 0) + 1
                    for reason in row.get("unknown") or []:
                        self.exit_unknown[reason.split(":")[0]] = self.exit_unknown.get(reason.split(":")[0], 0) + 1
                lot_security = {lot["lot_id"]: lot["security_id"] for lot in lots}
                settling = self._delisting_securities(execute_date)
                candidates = [row for row in candidates if row["security_id"] not in settling]
                proposals = [row for row in proposals if lot_security.get(row["lot_id"]) not in settling]
                self._rule_blocked = {}
                target_ids = []
                if self.rebalance_at_open:
                    target_state = self.strategy_adapter.state.get('entry_by_version', {}).get(spec['version'], {})
                    if target_state.get('rebalance'):
                        target_ids = target_state.get('selected', [])
                market = self.signal_market(day_ordinal, execute_date,
                                            [row["security_id"] for row in candidates] + target_ids
                                            + [lot["security_id"] for lot in lots]
                                            + [row["security_id"] for row in account.get("pending_sells", {}).values()])
                if self._rule_blocked:
                    if self.data_requirement is not None:
                        self._rule_failure = {"signal_date": day, "execute_date": execute_date,
                            "problems": [self._rule_blocked[key] for key in sorted(self._rule_blocked)]}
                        raise RuntimeError("actual candidate or holding rule unknown: " +
                                           ", ".join(sorted(self._rule_blocked)))
                    candidates = [row for row in candidates if row["security_id"] not in self._rule_blocked]
                    proposals = [row for row in proposals if lot_security.get(row["lot_id"]) not in self._rule_blocked]
                    events.append({"date": day, "execute_date": execute_date,
                                   "rule_deferred": [self._rule_blocked[key] for key in sorted(self._rule_blocked)]})
                if self.rebalance_at_open:
                    state = (self.strategy_adapter.state.get('entry_by_version', {}).get(spec['version'])
                             or {'rebalance': False, 'selected': []})
                    if type(state.get('rebalance')) is not bool or not isinstance(state.get('selected'), list):
                        raise ValueError('开盘目标策略状态缺少 rebalance 或 selected')
                    selected = state['selected']
                    if len(selected) != len(set(selected)) or set(selected) - set(self.strategy_adapter.entry_ids):
                        raise ValueError('开盘目标证券不在声明股票池中或重复')
                    intent = None
                    if state['rebalance']:
                        selected = [sid for sid in selected if sid not in settling]
                        weight = str(Decimal(1) / len(selected)) if selected else '0'
                        intent = {'signal_date': day, 'execute_date': execute_date,
                            'weights': {sid: weight for sid in selected}, 'strategy_version': spec['version'],
                            'codes': {sid: panel.securities[self._ordinal(sid)]['code'] for sid in set(selected) | set(lot_security.values())},
                            'anchors': {row['security_id']: row.get('anchors', {}) for row in candidates},
                            'input_manifest': self._manifest(day)}
                        self._opening_intent = intent
                    plan = {'orders': [], 'excluded': [], 'opening_target_intent': intent}
                    traces = []
                else:
                    rounded, traces = self._round_sells(proposals, account, market)
                    buys = [{key: row[key] for key in ("security_id", "target_weight", "anchors") if key in row}
                            | {"reason": row.get("reason", "完整策略入场")} for row in candidates]
                    draft = execution.freeze_plan(
                        account, signal_date=day, execute_date=execute_date, buys=buys, sells=rounded,
                        market_by_sid=market, strategy_version=spec["version"], exit_version=spec["version"],
                        input_manifest=self._manifest(day), mode=account["mode"], strategy_family_id=spec["family_id"])
                    plan = execution.publish_plan(self.store, draft, business_event_id="backtest-plan:" + day)
                decision_stream.write(json.dumps({"date": day, "candidates": candidates, "exit_checks": exit_rows,
                    "plan": plan, "evaluation": getattr(self.strategy_adapter, "last_evaluation", None)}, ensure_ascii=False) + "\n")
                decision_stream.flush()
                self.log.append({"date": day, "candidates": len(candidates), "orders": len(plan["orders"]),
                                 "excluded": len(plan["excluded"]), "trace": trace,
                                 "exit_rows": len(exit_rows), "fill_sell_rounding": traces})
                if completed_sessions % checkpoint_every == 0:
                    save(day_ordinal + 1)
                if progress_every and (day_ordinal - begin) % progress_every == 0:
                    print(f"  {day} orders={len(plan['orders'])} fills={fills_total} "
                          f"elapsed={time.time()-started:.0f}s", flush=True)
            completed = True
        except BaseException as exc:
            failure = {"run_complete": False, "date": day, "error_type": type(exc).__name__,
                       "message": str(exc), "account_id": self.account_id,
                       "execution_receipt": executed,
                       "trading_rules": getattr(self, "_rule_failure", None),
                       "corporate_rights": getattr(self, "_corporate_failure", None)}
            failure_path.write_text(json.dumps(failure, ensure_ascii=False, indent=2))
            raise
        finally:
            curve_stream.close()
            trade_stream.close()
            decision_stream.close()
            outcome_stream.close()
            summary = {"tag": self.tag, "start": start, "end": end, "sessions": completed_sessions,
                       "requested_sessions": finish - begin + 1, "run_complete": completed,
                       "failure": None if failure is None else {key: value for key, value in failure.items() if key != "execution_receipt"},
                       "fills": fills_total, "unknown_execution_days": unknown_days,
                       "elapsed_seconds": round(elapsed_before + time.time() - started, 1), "kdj_mode": self.kdj_mode,
                       "corporate_events": events, "account_id": self.account_id,
                       "exit_reasons": dict(sorted(self.exit_reasons.items())),
                       "exit_unknown": dict(sorted(self.exit_unknown.items())),
                       "corporate_deferred_sessions": sum(1 for event in events if "corporate_deferred" in event),
                       "rule_deferred_sessions": sum(1 for event in events if "rule_deferred" in event),
                       "exit_policy": self.exit_policy, "exit_deferred_resume": self.exit_deferred_resume,
                       "rule_changes": self._rule_log}
            (self.out / f"summary-{self.tag}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
            (self.out / f"plans-{self.tag}.json").write_text(json.dumps(self.log, ensure_ascii=False))
        return summary

    def _round_sells(self, proposals, account, market):
        lots = {lot["lot_id"]: lot for lot in account["lots"]}
        reserved = {}
        for order in account.get('pending_sells', {}).values():
            reserved[order['lot_id']] = reserved.get(order['lot_id'], 0) + order['quantity']
        result, traces = [], []
        for proposal in proposals:
            lot = lots.get(proposal["lot_id"])
            if lot is None:
                continue
            entry = market.get(lot["security_id"], {})
            rule = trading_rule(entry.get("rule")) if entry.get("rule") else None
            if rule is None:
                result.append(proposal)
                continue
            prior = reserved.get(lot['lot_id'], 0)
            additional = rule.sell_quantity(max(0, proposal['quantity'] - prior), max(0, lot['quantity'] - prior))
            legal = prior + additional if additional else 0
            traces.append({"lot_id": lot["lot_id"], "proposed": proposal["quantity"], "already_reserved": prior, "legal": legal})
            if legal:
                result.append({**proposal, "quantity": legal})
        return result, traces

    def _manifest(self, day):
        """Input snapshot the plan was frozen against (U-07).

        `sources` carries the dataset identity and a sha256 over the raw fixed
        point columns of that session, so a plan can be re-derived from a
        specific data file without trusting this repository.
        """
        ordinal = self.index_of[day]
        rows = self.panel.day_slice(ordinal)
        payload = b"".join(np.asarray(self.panel.arrays[name][rows]).tobytes()
                           for name in ("sid", "open", "close", "limit_up", "limit_down",
                                        "adj_factor", "volume"))
        source = {"id": "v04-dataset-snapshot:" + digest([self.panel.meta.get("source_dataset_sha256"), day])[:32],
                  "dataset_sha256": self.panel.meta.get("source_dataset_sha256"),
                  "date": day, "rows": int(len(rows)),
                  "rows_sha256": hashlib.sha256(payload).hexdigest()}
        return {"id": "rebuild-manifest-" + digest([self.tag, day])[:16], "signal_date": day,
                "evidence_type": "latest_exploration", "availability_policy": "business_date_exploration",
                "sources": [source]}
