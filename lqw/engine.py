"""Deterministic daily account. Money is Decimal; real evidence fails closed.

Public entry: run_backtest(spec, snapshot). No network, database or global strategy state.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import statistics
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, time, timezone, timedelta
from decimal import Decimal, ROUND_FLOOR, localcontext
from types import MappingProxyType

from .contracts import Context, ResearchBlocked, TargetPortfolio, checked_target, decimal, decision_clock, integer, iso_date, money
from .account_records import ExecutionSummary, Records, TradeJournal
from .corporate_actions import CorporateBook, VERSION as CORPORATE_VERSION, RESEARCH_VERSION as CORPORATE_RESEARCH_VERSION
from .multiyear_contract import VERSION as MULTIYEAR_VERSION
from .listing_intervals import checked_intervals, interval_at
from .identity_scope import validate_supporting_events
from .conversion_claim import validate_plan_events as validate_conversion_plan, MarketReferenceAudit
from .rules import RuleBook
from .state_admission import StateBuyGuard, STATES, checked_policy, require_state_rule
from .intraday_halts import OPENING_POLICY, opening_state
from .strategies import history_requirement, load_strategy, strategy_universe
from .research_scope import checked_scope, require_spec, ScopeError
from .daily_contract import EVIDENCE as DAILY, BASE_CASH, ALT_CASH, WARNINGS as DAILY_WARNINGS, checked_contract, check_spec

MODEL = "日线开盘代理模型"
ZERO = Decimal(0)
ONE = Decimal(1)
ZONE = timezone(timedelta(hours=8))


def _hash(value):
    try:
        data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError):
        raise ResearchBlocked("invalid_json", "输入必须是可序列化的有限 JSON 数值和字符串") from None
    return hashlib.sha256(data.encode()).hexdigest()


def _known(value, day, hour=21, minute=30):
    if value is None:
        return True
    try:
        timestamp = datetime.fromisoformat(value)
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=ZONE)
        cutoff = datetime.combine(datetime.fromisoformat(day).date(), time(hour, minute), ZONE)
        return timestamp <= cutoff
    except (TypeError, ValueError):
        raise ResearchBlocked("known_at", "公开时间不是有效 ISO 时间") from None


def publication_us(value):
    if value is None:
        return -(2 ** 63)
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=ZONE)
        delta = timestamp.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise ResearchBlocked("known_at", "公开时间不是有效 ISO 时间") from None


def cutoff_us(day, decision_time="21:30"):
    decision_clock(decision_time)
    return publication_us(day + "T" + decision_time + ":00+08:00")


class Snapshot:
    def __init__(self, raw, *, _defer_conversion_references=False):
        try:
            self.research_scope = checked_scope(raw.get("research_scope"))
        except ScopeError:
            raise ResearchBlocked("research_scope", "冻结个案的范围或计划内容损坏。") from None
        self.identity = raw.get("id")
        self.input_hash = _hash(raw)
        self.evidence = raw.get("evidence")
        if self.evidence not in {"synthetic", "verified", "real_unverified", DAILY}:
            raise ResearchBlocked("evidence", "快照必须明确证据等级")
        self.daily_research = checked_contract(raw.get("daily_research")) if self.evidence == DAILY else None
        self.multiyear = self.daily_research is not None and self.daily_research["schema_version"] == MULTIYEAR_VERSION
        self.state_admission = checked_policy(self.daily_research['plan']) if self.multiyear else None
        if self.evidence != DAILY and raw.get("daily_research") is not None:
            raise ResearchBlocked("daily_contract", "日频研究合同不能改称严格验证或合成数据。")
        if raw.get("quality", {}).get("complete") is not True:
            raise ResearchBlocked("incomplete_data", "关键数据未完整，不能静默删股或将缺行当作停牌")
        if self.evidence == "real_unverified":
            raise ResearchBlocked("real_unverified", "真实样本尚未通过账户所需数据验收，不能执行回测")
        if self.evidence == DAILY and (raw.get("volume_unit") != "shares" or raw.get("research_scope") is not None):
            raise ResearchBlocked("daily_contract", "日频研究成交量须为股，且不得冒用原严格验收资格。")
        if self.evidence == "verified":
            required = {"identity", "calendar", "raw_prices", "corporate_actions", "historical_rules", "point_in_time"}
            if not required <= set(raw.get("quality", {}).get("validated_contracts", [])):
                raise ResearchBlocked("unverified_contracts", "真实快照必须逐项提供历史身份、日历、原始价、公司行为、制度及当时可知验收")
            if raw.get("volume_unit") != "shares":
                raise ResearchBlocked("volume_unit", "真实成交量必须先显式转换成股")
        if raw.get("price_basis", "raw" if self.evidence == "synthetic" else None) != "raw":
            raise ResearchBlocked("adjusted_prices", "账户必须使用未复权价格；不得重复计算复权收益")
        self.calendar = [iso_date(d, "calendar") for d in raw.get("calendar", [])]
        if not self.calendar or self.calendar != sorted(set(self.calendar)):
            raise ResearchBlocked("calendar", "交易日历必须非空、递增且不重复")
        self.index = {d: i for i, d in enumerate(self.calendar)}
        self.securities = {}
        self.listing_intervals = {}
        for sec in raw.get("securities", []):
            sid = sec.get("security_id")
            if not isinstance(sid, str) or not sid or sid in self.securities or not sec.get("board"):
                raise ResearchBlocked("identity", "证券稳定身份重复、缺失或缺少板块")
            iso_date(sec.get("list_date"), "list_date")
            if sec.get("delist_date"):
                iso_date(sec["delist_date"], "delist_date")
                if sec["delist_date"] < sec["list_date"]:
                    raise ResearchBlocked("identity", "退市日期早于上市日期")
            self.securities[sid] = dict(sec)
            self.listing_intervals[sid] = checked_intervals(sec)
        if not self.securities:
            raise ResearchBlocked("identity", "证券集合为空")
        if self.daily_research is not None:
            plan = self.daily_research["plan"]
            if (set(self.securities) != set(plan["selection"]["security_ids"])
                    or self.calendar[0] < plan["dates"]["raw_start"] or self.calendar[-1] > plan["dates"]["raw_end"]):
                raise ResearchBlocked("daily_scope", "证券身份或日期超出已核对的日频资料范围。")
        if self.research_scope is not None:
            frozen = self.research_scope["plan"]
            if (set(self.securities) != set(frozen["selection"]["security_ids"])
                    or self.calendar[0] < frozen["dates"]["raw_start"]
                    or self.calendar[-1] > frozen["dates"]["raw_end"]):
                raise ResearchBlocked("research_scope", "快照内容超出冻结个案的证券或资料日期。")
        self.rules = RuleBook(raw.get("rules", []), self.evidence)
        if self.multiyear and self.daily_research['plan'].get('market_rule_contract') != 'dated-state-price-limit-v1':
            if any(rule.get('price_limit_contract') == 'dated-state-price-limit-v1' or 'price_provision' in rule for rule in raw.get('rules', [])):
                raise ResearchBlocked('opening_order_policy', '新版状态价格条款不能通过删除研究计划合同降级执行。')
        if self.state_admission is None and any(rule.buy_admission is not None for *_, rule in self.rules.rows):
            raise ResearchBlocked('state_admission_contract', '状态交易规则缺少相应研究计划的买入准入合同。')
        self.bars = {}
        self.histories = {sid: [] for sid in self.securities}
        for source in raw.get("bars", []):
            row = self.normalize_bar(source)
            sid, day = row["security_id"], row["date"]
            if (day, sid) in self.bars:
                raise ResearchBlocked("bars", "行情身份未知、日期不在日历或存在重复行")
            self.bars[day, sid] = row
            if row.get("close") is not None:
                self.histories[sid].append(row)
        for sid in self.histories:
            self.histories[sid].sort(key=lambda r: r["date"])
        self.history_dates = {sid: [r["date"] for r in rows] for sid, rows in self.histories.items()}
        self.benchmark = {}
        for row in raw.get("benchmark", []):
            day = iso_date(row.get("date"))
            value = decimal(row.get("close"), "benchmark.close")
            if day in self.benchmark or value <= 0:
                raise ResearchBlocked("benchmark", "基准重复或价格不合法")
            self.benchmark[day] = value
        self.benchmark_kind = raw.get("benchmark_kind", "unspecified")
        self.benchmark_usable = self.evidence == "synthetic" or self.benchmark_kind in {"price_index", "total_return_index"}
        self.actions = deepcopy(raw.get("corporate_actions", []))
        if self.multiyear:
            validate_supporting_events(self.daily_research['plan'], self.actions)
            validate_conversion_plan(self.daily_research['plan'], self.actions, through_date=self.calendar[-1])
        if not _defer_conversion_references:
            references = MarketReferenceAudit(self.actions, self.calendar[-1])
            for row in self.bars.values():
                references.observe(row)
            references.finish()
        self._verified_fits = set()
        self.memory_statistics = {}

    def normalize_bar(self, source):
        row = dict(source)
        sid, day = row.get("security_id"), iso_date(row.get("date"))
        if not isinstance(sid, str) or sid not in self.securities or day not in self.index:
            raise ResearchBlocked("bars", "行情身份未知、日期不在日历或存在重复行")
        if not self.active(sid, day):
            raise ResearchBlocked("bars_outside_listing", "行情位于上市前或退市后，历史身份与行情冲突")
        if self.securities[sid].get('listing_intervals') is not None:
            interval = interval_at(self.listing_intervals[sid], day)
            if row.get('board', interval['board']) != interval['board']:
                raise ResearchBlocked('historical_board', '日线板块与该日实际上市区间冲突。')
            row['board'] = interval['board']
        row["date"], row["security_id"] = self.calendar[self.index[day]], self.securities[sid]["security_id"]
        if not isinstance(row.get("suspended"), bool):
            raise ResearchBlocked("suspension", "停牌状态必须显式提供，缺行不能解释成停牌")
        if self.evidence in {"verified", DAILY} and "state" not in row:
            raise ResearchBlocked("historical_state", "真实行情缺少当日证券状态")
        if self.multiyear:
            state = row.get('state')
            if type(state) is not str or state not in STATES or (state != 'normal' and self.state_admission is None):
                raise ResearchBlocked('state_admission_contract', '多年输入的非普通状态必须有显式历史状态和买入准入合同，未知状态不能降级运行。')
            opening_policy = row.get('opening_order_policy')
            if self.daily_research['plan'].get('market_rule_contract') == 'dated-state-price-limit-v1':
                if type(opening_policy) is not str or opening_policy not in {'standard_proxy', 'block_ipo_auction_unmodeled'}:
                    raise ResearchBlocked('opening_order_policy', '新状态价格规则必须逐日明确开盘代理是否适用，不能省略新股首日限制。')
            elif opening_policy is not None:
                raise ResearchBlocked('opening_order_policy', '新的开盘限制字段不能脱离相应版本的规则合同。')
            halt_policy = self.daily_research['plan'].get('intraday_halt_policy')
            if halt_policy == OPENING_POLICY:
                records = row.get('opening_state_records')
                if type(row.get('opening_blocked')) is not bool or type(records) is not list or any(type(r) is not dict for r in records):
                    raise ResearchBlocked('opening_halt_contract', '开盘停牌状态必须同时保留明确布尔值和原始停复牌记录。')
                checked = opening_state(records, day)
                if row['suspended'] != checked['full_day_suspended'] or row['opening_blocked'] != checked['opening_blocked']:
                    raise ResearchBlocked('opening_halt_contract', '开盘停牌或全天停牌状态与原始时段不一致。')
            elif 'opening_blocked' in row or 'opening_state_records' in row:
                raise ResearchBlocked('opening_halt_contract', '开盘停牌字段不能脱离对应研究计划合同降级执行。')
        if self.evidence == "verified":
            try:
                known_at = datetime.fromisoformat(row["known_at"].replace("Z", "+00:00"))
                if known_at.tzinfo is None:
                    raise ValueError()
            except (KeyError, AttributeError, TypeError, ValueError):
                raise ResearchBlocked("unknown_publication_time", "真实行情必须提供带时区的公开时间，不能以验收标签替代缺失时间") from None
            for field in ("opening_state_known_at", "price_limits_known_at"):
                try:
                    published = datetime.fromisoformat(row[field].replace("Z", "+00:00"))
                    if published.tzinfo is None:
                        raise ValueError
                except (KeyError, AttributeError, TypeError, ValueError):
                    raise ResearchBlocked("opening_evidence_missing", "开盘状态与价格限制必须各自提供带时区的公开时间。") from None
                if publication_us(row[field]) > publication_us(day + "T09:30:00+08:00"):
                    raise ResearchBlocked("opening_evidence_late", "开盘执行不能使用开盘后才获知的停牌、状态或价格限制。")
        row["_published_us"] = publication_us(row.get("known_at"))
        if self.evidence == DAILY:
            if row.get("model_available_at") != day + "T15:00:00+08:00":
                raise ResearchBlocked("daily_availability", "必须单独记录当日收盘后的模型可用时点。")
            row["_published_us"] = max(row["_published_us"], publication_us(row["model_available_at"]))
        for field in ("open", "high", "low", "close"):
            if row.get(field) is not None:
                row[field] = decimal(row[field], field)
                if row[field] <= 0:
                    raise ResearchBlocked("price", "行情价格必须为正；停牌不得制造零价")
            elif not row["suspended"]:
                raise ResearchBlocked("missing_price", f"非停牌日缺少 {field}")
        if row.get("volume") is not None:
            row["volume"] = decimal(row["volume"], "volume")
            if row["volume"] < 0:
                raise ResearchBlocked("volume", "成交量不得为负")
        elif not row["suspended"]:
            raise ResearchBlocked("volume", "非停牌日缺少成交量")
        for field in ("limit_up", "limit_down"):
            if row.get(field) is not None:
                row[field] = decimal(row[field], field)
                if row[field] <= 0:
                    raise ResearchBlocked("price_limits", "涨跌停价格必须为正")
        if row.get("price_limit_status") == "unrestricted" and any(row.get(key) is not None for key in ("limit_up", "limit_down")):
            raise ResearchBlocked("price_limits", "无涨跌幅限制状态不能同时带有数值涨跌停价。")
        warmup_only = self.multiyear and day < self.daily_research["plan"]["dates"]["evaluation_start"]
        if self.evidence in {"verified", DAILY} and not warmup_only and row.get("price_limit_status") != "unrestricted" and any(row.get(key) is None for key in ("limit_up", "limit_down")):
            raise ResearchBlocked("price_limits", "真实行情缺少涨跌停价格或明确的无价格限制状态")
        if not row["suspended"] and not (row["low"] <= min(row["open"], row["close"]) <= max(row["open"], row["close"]) <= row["high"]):
            raise ResearchBlocked("ohlc_order", "开高低收关系冲突。")
        return row

    def validate_rule_row(self, row):
        day, sid = row["date"], row["security_id"]
        rule = self.rules.at(day, row.get("board", self.securities[sid]["board"]), row.get("state", "normal"))
        if self.state_admission is not None:
            require_state_rule(row.get('state'), rule)
        if row.get("limit_down") and row.get("limit_up") and row["limit_down"] > row["limit_up"]:
            raise ResearchBlocked("price_limits", "跌停价大于涨停价")
        if not row["suspended"] and ((row.get("limit_up") and row["open"] > row["limit_up"]) or (row.get("limit_down") and row["open"] < row["limit_down"])):
            raise ResearchBlocked("open_outside_limits", "开盘价格超出已核定的价格限制")
        if self.evidence in {"verified", DAILY} and any(row.get(f) is not None and row[f] % rule.price_tick != 0 for f in ("open", "high", "low", "close")):
            raise ResearchBlocked("price_tick", "真实价格不符合当日最小价格单位")

    @contextmanager
    def scan(self, days, securities, window, decision_time):
        yield iter(days)

    def active(self, sid, day):
        return interval_at(self.listing_intervals[sid], day) is not None

    def rule(self, sid, day):
        row = self.bars.get((day, sid), {})
        interval = interval_at(self.listing_intervals[sid], day)
        if interval is None:
            raise ResearchBlocked('inactive_security_rule', '当前证券不在交易所有效上市区间，不能套用其他日期的规则。')
        return self.rules.at(day, row.get("board", interval['board']), row.get("state", "normal"))

    def validate_days(self, days):
        for day in days:
            for sid in self.securities:
                if self.active(sid, day):
                    if (day, sid) not in self.bars:
                        raise ResearchBlocked("missing_bar", f"{day} {sid} 缺行，不能视为停牌")
                    self.validate_rule_row(self.bars[day, sid])

    def history_at(self, sid, day, count, decision_time="21:30"):
        cutoff = cutoff_us(day, decision_time)
        rows = []
        available_end = bisect.bisect_right(self.history_dates[sid], day)
        for index in range(available_end - 1, -1, -1):
            row = self.histories[sid][index]
            if row["_published_us"] <= cutoff:
                rows.append(MappingProxyType({key: row[key] for key in ("date", "security_id", "open", "high", "low", "close", "volume") if key in row}))
                if count is not None and len(rows) >= count:
                    break
        return tuple(reversed(rows))

    def history_count(self, sid, day, count, decision_time="21:30"):
        return len(self.history_at(sid, day, count, decision_time))


def iter_market_contexts(view, days, strategy, *, decision_time="21:30"):
    """Past-only contexts for a frozen strategy; fitting never receives a view."""
    declared, window = strategy_universe(strategy), history_requirement(strategy)
    yield from iter_history_contexts(view, days, declared, window, decision_time=decision_time)


def iter_history_contexts(view, days, securities, window, *, decision_time="21:30"):
    from .factors import MarketContext
    decision_clock(decision_time)
    declared = set(securities)
    if declared - view.securities.keys():
        raise ResearchBlocked("unknown_security", "上下文请求了快照中不存在的证券。")
    with view.scan(days, declared, window, decision_time) as selected_days:
        for day in selected_days:
            eligible = tuple(sorted(sid for sid in declared if view.active(sid, day)))
            history = MappingProxyType({sid: view.history_at(sid, day, window, decision_time) for sid in eligible})
            yield MarketContext(day, eligible, decision_time, history)


def make_view(snapshot):
    if isinstance(snapshot, Snapshot):
        return snapshot
    if isinstance(snapshot, dict):
        return Snapshot(snapshot)
    if callable(getattr(snapshot, "iter_rows", None)) and callable(getattr(snapshot, "verify", None)):
        from .stream_snapshot import StreamingSnapshot
        return StreamingSnapshot(snapshot)
    raise ResearchBlocked("snapshot_contract", "账户需要完整快照或只读快照读取器。")


def _verify_fitted_strategy(config, view):
    """A self-signed JSON hash is not evidence that parameters were trained."""
    if not isinstance(config, dict):
        raise ResearchBlocked("strategy_contract", "策略规格必须是对象。")
    if config.get("kind") == "macro_overlay":
        for child in [config["base_strategy"], *config["policy"]["strategy_by_label"].values()]:
            _verify_fitted_strategy(child, view)
    if config.get("kind") == "scheduled_models":
        from .scheduled_models import segments
        for segment in segments(config):
            _verify_fitted_strategy(segment["strategy"], view)
    if config.get("kind") != "factor_rules" or "fitted_state" not in config:
        return
    from .factors import definition, fit_factor_rules, normalize_factor_strategy
    normalized = normalize_factor_strategy(config)
    fitted = normalized["fitted_state"]
    if fitted["sha256"] in view._verified_fits:
        return
    training = fitted["training"]
    if training["snapshot_sha256"] != view.input_hash:
        raise ResearchBlocked("factor_fit_snapshot", "冻结拟合产物来自另一快照；须通过原训练输入等价核验后才能移用，不能只信自填来源。")
    if strategy_universe(normalized) - view.securities.keys() or any(day not in view.index for day in training["retained_dates"]):
        raise ResearchBlocked("factor_fit_provenance", "训练股票池或日期不属于本次快照。")
    view.validate_days(training["retained_dates"])
    source = definition(normalized)
    contexts = iter_market_contexts(view, training["retained_dates"], source, decision_time=training["decision_time"])
    expected = fit_factor_rules(source, contexts, training=training)
    if expected["fitted_state"] != fitted:
        raise ResearchBlocked("factor_fit_recompute", "冻结参数或训练输入不能从指定训练日期复算，已阻断使用。")
    view._verified_fits.add(fitted["sha256"])


def _action_validate(action, view, start, end):
    sid = action.get("security_id")
    if sid not in view.securities:
        raise ResearchBlocked("corporate_identity", "公司行为缺少稳定证券身份")
    ex = iso_date(action.get("ex_date"), "ex_date")
    if not start <= ex <= end:
        return False
    kind = action.get("kind", action.get("type"))
    if kind not in {"cash_dividend", "bonus_shares", "split"}:
        raise ResearchBlocked("unsupported_corporate_action", "配股、换股或未知公司行为尚不能闭合账户")
    if view.evidence == "verified" and (action.get("verified") is not True or not action.get("known_at")):
        raise ResearchBlocked("unverified_corporate_action", "公司行为缺少已证实的时点证据")
    if not _known(action.get("known_at"), ex, 9, 30):
        raise ResearchBlocked("late_corporate_action", "开盘前尚无法核实公司行为")
    if ex not in view.index:
        raise ResearchBlocked("corporate_date", "除权除息日不在交易日历")
    if kind in {"cash_dividend", "bonus_shares"}:
        record = iso_date(action.get("record_date"), "record_date")
        if record >= ex or (record >= start and record not in view.index):
            raise ResearchBlocked("corporate_date", "权益登记日必须是除权除息前的已知交易日")
    field = "pay_date" if kind == "cash_dividend" else "tradable_date"
    if iso_date(action.get(field), field) < ex:
        raise ResearchBlocked("corporate_date", "到账或股份可交易日期不得早于权益确认")
    key = "amount_per_share" if kind == "cash_dividend" else "ratio"
    if decimal(action.get(key), key) <= 0:
        raise ResearchBlocked("corporate_value", "公司行为金额或比例必须为正")
    return True


def _plain(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _affordable_quantity(rule, maximum, budget, price, commission, minimum):
    """Monotone binary search over legal T-day quantities, independent of T+1 prices."""
    if maximum < rule.buy_min:
        return 0
    low, high, best = 0, (maximum - rule.buy_min) // rule.buy_step, 0
    while low <= high:
        middle = (low + high) // 2
        quantity = rule.buy_min + middle * rule.buy_step
        notional = money(price * quantity)
        cost = notional + sum(rule.costs("buy", notional, commission, minimum, quantity=quantity).values(), ZERO)
        if cost <= budget:
            best, low = quantity, middle + 1
        else:
            high = middle - 1
    return best


def _core(spec, view, days, *, detail_sink=None, metrics_only=False):
    config = spec.get("strategy", {})
    if not isinstance(config, dict):
        raise ResearchBlocked("strategy_contract", "策略规格必须是对象。")
    strategy = load_strategy(config)
    declared = strategy_universe(config)
    market_universe = set(declared or view.securities)
    # Exchange successors are required to value or liquidate inherited shares;
    # this does not expand the strategy's declared candidate universe.
    while True:
        before = len(market_universe)
        for event in view.actions:
            if event.get("schema_version") in {CORPORATE_VERSION, CORPORATE_RESEARCH_VERSION} and event.get("kind") == "share_exchange" and event.get("security_id") in market_universe:
                target = event.get("stages", {}).get("entitlement", {}).get("terms", {}).get("target_security_id")
                if isinstance(target, str):
                    market_universe.add(target)
        if len(market_universe) == before:
            break
    view.validate_days(days)
    journal = TradeJournal(disk=detail_sink is not None or metrics_only)
    try:
        with view.scan(days, market_universe, history_requirement(config), spec.get("decision_time", "21:30")) as selected_days:
            return _core_account(spec, view, days, selected_days, strategy, journal, detail_sink=detail_sink, metrics_only=metrics_only)
    finally:
        journal.close()


def _core_account(spec, view, days, selected_days, strategy, cycles, *, detail_sink=None, metrics_only=False):
    decision_time = spec.get("decision_time", "21:30")
    decision_hour, decision_minute = decision_clock(decision_time)
    cash = money(spec.get("initial_cash", "1000000"))
    if cash <= 0:
        raise ResearchBlocked("initial_cash", "初始资金必须大于零")
    initial = cash
    commission = decimal(spec.get("commission_rate", "0.0003"))
    minimum = money(spec.get("minimum_commission", "5"))
    slip = decimal(spec.get("slippage_bps", "10")) / 10000
    participation = decimal(spec.get("max_participation", "0.01"))
    after_close_cash = view.evidence == DAILY and spec.get("cash_payment_timing") == BASE_CASH
    if commission < 0 or commission > 1 or minimum < 0 or slip < 0 or slip >= 1 or not ZERO < participation <= 1:
        raise ResearchBlocked("execution_parameters", "佣金、滑点或成交规模参数不合法")
    strategy_config = spec.get("strategy", {})
    history_window = history_requirement(strategy_config)
    if strategy_config.get("kind") == "python":
        if history_window is not None and history_window < strategy_config["warmup"]:
            raise ResearchBlocked("history_window", "历史窗口不得小于声明的预热期")
    declared = strategy_universe(strategy_config)
    if declared - view.securities.keys():
        raise ResearchBlocked("unknown_security", "策略引用了快照没有的证券身份")
    positions, costs, last_prices = {}, {}, {}
    lots, receivables, active_cycles = {}, {}, {}
    keep = detail_sink is None and not metrics_only
    records = {name: Records(name, detail_sink, keep=keep) for name in ("orders", "fills", "ledger", "signals", "closed_trades", "open_trades")}
    orders, fills, ledger, signals = (records[name] for name in ("orders", "fills", "ledger", "signals"))
    curve, summary, order_sequence = [], ExecutionSummary(), 0
    realized = ZERO
    pending = []
    state_buys = StateBuyGuard(view.state_admission) if view.state_admission is not None else None
    total_cost = ZERO
    actions = []
    phased_sources = []
    for number, source in enumerate(view.actions):
        if view.evidence == DAILY and not view.multiyear and (source.get("schema_version") is not None or source.get("kind") != "cash_dividend"):
            raise ResearchBlocked("daily_corporate_scope", "本版日频研究仅支持已核对的简单现金分红合同；其他事件表示尚未验收。")
        if source.get("schema_version") == CORPORATE_VERSION or (view.multiyear and source.get("schema_version") == CORPORATE_RESEARCH_VERSION):
            phased_sources.append(source)
            continue
        if view.evidence == "verified":
            raise ResearchBlocked("corporate_stage_evidence", "真实公司行为须提供各阶段来源和公开时间，不能用一个事件级标记代替全部阶段。")
        if _action_validate(source, view, days[0], days[-1]):
            if view.evidence == DAILY and (source.get("kind") != "cash_dividend" or source.get("pay_date") not in view.index):
                raise ResearchBlocked("daily_corporate_scope", "本版研究只支持已核对且在交易日派付的现金分红。")
            action = dict(source)
            action["kind"] = action.get("kind", action.get("type"))
            action["id"] = action.get("id", f"action-{number}")
            action["record_quantity"] = 0
            action["cycle"] = None
            actions.append(action)
    corporate = CorporateBook(phased_sources, view, days, spec.get("corporate_action_policy"),
                              allow_research=view.multiyear, after_close_cash=after_close_cash)
    if len({a["id"] for a in actions + corporate.events}) != len(actions + corporate.events):
        raise ResearchBlocked("corporate_duplicate", "公司行为身份重复")
    share_event_keys = [(a["security_id"], a["ex_date"]) for a in actions if a["kind"] in {"bonus_shares", "split"}]
    share_event_keys += [(a["security_id"], a["stages"]["entitlement"]["date"]) for a in corporate.events]
    if len(share_event_keys) != len(set(share_event_keys)):
        raise ResearchBlocked("compound_share_actions", "同证券同日有多项股份变化，缺少联合权益单位合同，不能按输入顺序猜测")
    previous_equity = initial
    first_benchmark = view.benchmark.get(days[0])
    if view.multiyear:
        index = view.index[days[0]]
        if index <= 0 or view.calendar[index - 1] not in view.benchmark:
            raise ResearchBlocked("benchmark_base", "多年评价缺少上一交易日基准收盘，不能改用首日收盘冒充完整收益。")
        first_benchmark = view.benchmark[view.calendar[index - 1]]
    benchmark_complete = view.benchmark_usable and all(d in view.benchmark for d in days)

    def begin_cycle(sid, day):
        cycle = cycles.new(sid, day)
        active_cycles[sid] = cycle
        return cycle

    def event(day, kind, **extra):
        if not metrics_only:
            ledger.append({"date": day, "kind": kind, "cash": extra.pop("cash_after", cash),
                           "receivables": sum(receivables.values(), ZERO) + corporate.value, **extra})

    def finish_order(order):
        orders.append(order)
        summary.order(order)

    for day in selected_days:
        day_index = view.index[day]
        # All already unlocked lots have identical future sellability. Merging
        # them preserves T+N rules while preventing one lot per historical buy.
        for sid in lots:
            unlocked = sum(quantity for quantity, unlock in lots[sid] if unlock <= day_index)
            lots[sid] = [[quantity, unlock] for quantity, unlock in lots[sid] if unlock > day_index]
            if unlocked:
                lots[sid].insert(0, [unlocked, day_index])
        cash, realized, changed_share_units = corporate.open(day, cash, realized, positions, costs, lots, active_cycles,
            last_prices, receivables, begin_cycle, cycles, event)
        # No unresolved delisting can make a held position disappear from valuation.
        if any(not view.active(sid, day) for sid in positions):
            raise ResearchBlocked("delisting_settlement", "持仓已退市而缺少可核对的处置或估值合同")
        for action in actions:
            sid, aid, kind = action["security_id"], action["id"], action["kind"]
            if action["ex_date"] == day:
                if positions.get(sid) and view.bars[day, sid].get("close") is None:
                    if action.get("reference_price") is None:
                        raise ResearchBlocked("corporate_valuation", "公司行为当天停牌且缺少明确除权估值参考价")
                    reference = decimal(action["reference_price"])
                    if reference <= 0:
                        raise ResearchBlocked("corporate_valuation", "除权估值参考价必须为正")
                    last_prices[sid] = reference
                if kind == "cash_dividend":
                    amount = money(decimal(action["amount_per_share"]) * action["record_quantity"])
                    receivables[aid] = amount
                    realized += amount
                    if action["cycle"] is not None:
                        action_cycle = corporate.cycle(action["cycle"])
                        action_cycle["dividend_income"] += amount
                        if action_cycle["exit_date"]:
                            cycles.save(action_cycle)
                    event(day, "dividend_entitlement", security_id=sid, action_id=aid, amount=amount)
                elif kind == "bonus_shares":
                    quantity = decimal(action["ratio"]) * action["record_quantity"]
                    if quantity != quantity.to_integral_value():
                        raise ResearchBlocked("fractional_shares", "送股出现零碎股，缺少明确现金替代规则")
                    quantity = int(quantity)
                    if quantity:
                        if not positions.get(sid):
                            begin_cycle(sid, day)
                        positions[sid] = positions.get(sid, 0) + quantity
                        costs.setdefault(sid, ZERO)
                        lots.setdefault(sid, []).append([quantity, bisect.bisect_left(view.calendar, action["tradable_date"])])
                    changed_share_units.add(sid)
                    event(day, "bonus_shares", security_id=sid, action_id=aid, quantity=quantity)
                elif kind == "split":
                    ratio = decimal(action["ratio"])
                    for lot in lots.get(sid, []):
                        new_quantity = lot[0] * ratio
                        if new_quantity != new_quantity.to_integral_value():
                            raise ResearchBlocked("fractional_shares", "拆并股出现零碎股，不能自行取整")
                        lot[0] = int(new_quantity)
                        lot[1] = max(lot[1], bisect.bisect_left(view.calendar, action["tradable_date"]))
                    if sid in positions:
                        positions[sid] = sum(l[0] for l in lots[sid])
                    changed_share_units.add(sid)
                    event(day, "split", security_id=sid, action_id=aid, ratio=ratio)
            if not after_close_cash and kind == "cash_dividend" and aid in receivables and action["pay_date"] <= day:
                amount = receivables.pop(aid)
                cash += amount
                event(day, "dividend_payment", security_id=sid, action_id=aid, amount=amount)

        # This ceiling never increases when a sell order executes in this batch.
        opening_buy_cash = cash
        for order in pending:
            sid, side, quantity = order["security_id"], order["side"], order["quantity"]
            row = view.bars.get((day, sid))
            reason = None
            if not view.active(sid, day):
                reason = "not_listed"
            elif row is None:
                raise ResearchBlocked("missing_bar", "开盘执行所需行情缺失")
            elif sid in changed_share_units:
                reason = "share_unit_changed_replan"
            elif row["suspended"]:
                reason = "suspended"
            elif row.get('opening_blocked'):
                reason = 'opening_suspended'
            elif row.get('opening_order_policy') == 'block_ipo_auction_unmodeled':
                reason = 'ipo_opening_auction_not_modeled'
            rule = view.rule(sid, day) if row is not None else None
            if reason is None and state_buys is not None:
                reason = state_buys.reason(day, sid, side, quantity, row.get('state'), rule)
            if reason is None and rule.max_order_quantity is not None and quantity > rule.max_order_quantity:
                reason = "exchange_quantity_limit"
            if reason is None and not rule.valid_quantity(side, quantity, positions.get(sid, 0)):
                reason = "quantity_rule"
            if reason is None and quantity > order["max_quantity"]:
                reason = "prior_day_volume_cap"
            if reason is None and side == "sell" and quantity > sum(q for q, unlock in lots.get(sid, []) if unlock <= day_index):
                reason = "not_sellable"
            if reason is None:
                raw_price = row["open"]
                price = rule.price(raw_price * (ONE + slip if side == "buy" else ONE - slip))
                if price <= 0:
                    reason = "non_positive_execution_price"
                elif side == "buy" and row.get("limit_up") is not None and (raw_price >= row["limit_up"] or price > row["limit_up"]):
                    reason = "limit_up_no_queue_evidence"
                elif side == "sell" and row.get("limit_down") is not None and (raw_price <= row["limit_down"] or price < row["limit_down"]):
                    reason = "limit_down_no_queue_evidence"
            if reason is None:
                notional = money(price * quantity)
                fees = rule.costs(side, notional, commission, minimum, quantity=quantity)
                fee = sum(fees.values(), ZERO)
                debit = notional + fee
                if side == "buy" and debit > order["budget"]:
                    reason = "frozen_budget_insufficient"
                elif side == "buy" and debit > min(cash, opening_buy_cash):
                    reason = "opening_cash_insufficient"
                elif side == "sell" and cash + notional < fee:
                    reason = "fee_cash_insufficient"
            order["execution_date"] = day
            order["rule_id"] = rule.identity if rule else None
            if reason:
                order.update(status="rejected", reason=reason)
                finish_order(order)
                event(day, "order_rejected", order_id=order["id"], security_id=sid, reason=reason)
                continue
            order.update(status="filled", reason=None)
            if state_buys is not None:
                state_buys.record_fill(day, sid, side, quantity)
            finish_order(order)
            total_cost += fee
            slippage_cost = money((price - raw_price) * quantity * (1 if side == "buy" else -1))
            if side == "buy":
                cash -= debit
                opening_buy_cash -= debit
                if not positions.get(sid):
                    begin_cycle(sid, day)
                positions[sid] = positions.get(sid, 0) + quantity
                costs[sid] = costs.get(sid, ZERO) + debit
                lots.setdefault(sid, []).append([quantity, day_index + rule.t_plus])
                active_cycles[sid]["buy_cost"] += debit
            else:
                old_quantity = positions[sid]
                removed_cost = costs[sid] if quantity == old_quantity else money(costs[sid] * quantity / old_quantity)
                proceeds = notional - fee
                cash += proceeds
                realized += proceeds - removed_cost
                positions[sid] -= quantity
                costs[sid] -= removed_cost
                remaining = quantity
                for lot in lots[sid]:
                    if lot[1] <= day_index:
                        removed = min(remaining, lot[0])
                        lot[0] -= removed
                        remaining -= removed
                if remaining:
                    raise AssertionError("sellable lot accounting failed")
                lots[sid] = [lot for lot in lots[sid] if lot[0]]
                cycle = active_cycles[sid]
                cycle["sell_proceeds"] += proceeds
                if positions[sid] == 0:
                    cycle["exit_date"] = day
                    cycles.save(cycle)
                    del active_cycles[sid], positions[sid], costs[sid], lots[sid]
            fill = {"order_id": order["id"], "date": day, "security_id": sid, "side": side,
                    "quantity": quantity, "open_price": raw_price, "price": price, "notional": notional,
                    "fees": fees, "slippage_cost": slippage_cost, "rule_id": rule.identity}
            fills.append(fill)
            summary.fill(fill)
            event(day, "fill", **{k: v for k, v in fill.items() if k != "date"})
        pending = []

        if after_close_cash:
            for action in actions:
                aid = action["id"]
                if action["kind"] == "cash_dividend" and aid in receivables and action["pay_date"] <= day:
                    amount = receivables.pop(aid)
                    cash += amount
                    event(day, "dividend_payment", security_id=action["security_id"], action_id=aid,
                          amount=amount, phase="after_close_before_equity_and_signal", availability_is_model=True)

        cash = corporate.pay_after_close(day, cash, receivables, event)
        market_value = ZERO
        corporate.mark(day, event, decision_time=decision_time)
        for sid, quantity in positions.items():
            row = view.bars[day, sid]
            price = row.get("close")
            if price is None:
                if not row["suspended"] or sid not in last_prices:
                    raise ResearchBlocked("missing_valuation", "持仓缺少可核对的估值价格")
                price = last_prices[sid]
            last_prices[sid] = price
            market_value += money(price * quantity)
        equity = cash + market_value + sum(receivables.values(), ZERO) + corporate.value
        if equity <= 0 or cash < 0:
            raise ResearchBlocked("account_insolvent", "账户权益非正或现金透支")
        unrealized = market_value - sum(costs.values(), ZERO) + corporate.unrealized
        if equity != initial + realized + unrealized:
            raise AssertionError("cash, receivables, cost and P&L do not reconcile")
        daily_return = float(equity / previous_equity - ONE)
        nav = float(equity / initial)
        benchmark_nav = float(view.benchmark[day] / first_benchmark) if benchmark_complete and first_benchmark else None
        curve_row = {"date": day, "equity": equity, "cash": cash, "market_value": market_value,
                      "receivables": sum(receivables.values(), ZERO) + corporate.value, "return": daily_return, "nav": nav,
                      "benchmark_nav": benchmark_nav, "excess": nav / benchmark_nav - 1 if benchmark_nav else None,
                      "positions": dict(positions), "realized_pnl": realized, "unrealized_pnl": unrealized}
        if detail_sink is not None:
            detail_sink.append("equity_curve", _plain(curve_row))
        curve.append(curve_row if keep else {key: value for key, value in curve_row.items() if key != "positions"})
        event(day, "close", equity=equity, market_value=market_value, positions=dict(positions),
              sellable={sid: sum(q for q, unlock in lots[sid] if unlock <= day_index) for sid in positions})
        previous_equity = equity
        corporate.close(day, positions, active_cycles, decision_time)
        for action in actions:
            if action.get("record_date") == day:
                action["record_quantity"] = positions.get(action["security_id"], 0)
                action["cycle"] = active_cycles.get(action["security_id"])

        eligible = tuple(sorted(sid for sid in (declared or set(view.securities)) if view.active(sid, day)))
        history = {sid: view.history_at(sid, day, history_window, decision_time) for sid in eligible}
        context = Context(day, cash, equity, MappingProxyType(dict(positions)), eligible, MappingProxyType(history), decision_time)
        warmup = strategy_config.get("warmup", 0) if strategy_config.get("kind") == "python" else 0
        warmup_ready = all(len(history[sid]) >= warmup for sid in eligible)
        target = strategy.on_close(context) if warmup_ready else TargetPortfolio(rebalance=False)
        target = checked_target(target)
        if set(target.weights) - set(eligible):
            raise ResearchBlocked("not_listed_target", "策略不能给尚未上市或已退市证券下单")
        signal = {"date": day, "weights": dict(target.weights), "priority": list(target.priority), "rebalance": target.rebalance,
                  "reason": None if warmup_ready else "declared_warmup_incomplete"}
        if strategy_config.get("kind") == "macro_overlay":
            signal["macro"] = dict(strategy.last_decision)
        if strategy_config.get("kind") == "factor_rules":
            signal["factors"] = dict(strategy.last_diagnostics)
        if strategy_config.get("kind") == "scheduled_models":
            signal["scheduled_model"] = dict(strategy.last_decision)
        signals.append(signal)
        if not target.rebalance or (day == days[-1] and not view.multiyear):
            continue
        priority = list(target.priority) + sorted((set(target.weights) | set(positions)) - set(target.priority))
        frozen_remaining = cash
        for priority_index, sid in enumerate(priority):
            weight = target.weights.get(sid, ZERO)
            holding = positions.get(sid, 0)
            if not weight and not holding:
                continue
            available_rows = context.history(sid) if sid in eligible else view.history_at(sid, day, 1, decision_time)
            today = view.bars[day, sid]
            if not available_rows or (available_rows[-1]["date"] != day and not today["suspended"]):
                raise ResearchBlocked("decision_price_unavailable", f"{day} {sid} 决策价格尚未公开")
            close = decimal(available_rows[-1]["close"])
            rule = view.rule(sid, day)
            allocation = money(equity * weight)
            maximum = int((allocation / close).to_integral_value(rounding=ROUND_FLOOR))
            target_quantity = rule.buy_quantity(maximum) if maximum > holding else maximum
            delta = target_quantity - holding
            if delta > 0:
                increment_budget = max(ZERO, allocation - money(holding * close))
                estimated_price = rule.price(close * (ONE + slip))
                # Account for declared fees at T; never resize an order at T+1.
                quantity = _affordable_quantity(rule, delta, increment_budget, estimated_price, commission, minimum)
                budget = min(frozen_remaining, increment_budget)
                side = "buy"
            elif delta < 0:
                desired = -delta
                quantity = rule.sell_quantity(desired, holding)
                budget, side = ZERO, "sell"
            else:
                continue
            if quantity <= 0:
                event(day, "no_order", security_id=sid, reason="below_quantity_minimum_or_declared_cost_budget")
                continue
            # Only an actual frozen order reserves cash. A below-minimum order
            # must not consume the next security's shared opening budget.
            if side == "buy":
                frozen_remaining -= budget
            volume = today.get("volume") if today["_published_us"] <= cutoff_us(day, decision_time) else None
            if volume is None and today["suspended"]:
                volume = ZERO
            if volume is None:
                raise ResearchBlocked("decision_volume_unavailable", "缺少 T 日成交量，不能核定开盘规模")
            cap = int((decimal(volume) * participation).to_integral_value(rounding=ROUND_FLOOR))
            order_sequence += 1
            order = {"id": order_sequence, "decision_date": day, "execution_date": None,
                     "security_id": sid, "side": side, "quantity": quantity, "target_quantity": holding + (quantity if side == "buy" else -quantity),
                     "priority": priority_index, "budget": budget, "reference_close": close, "max_quantity": cap,
                     "status": "pending", "reason": None, "decision_rule_id": rule.identity}
            pending.append(order)
            if view.multiyear:
                event(day, "order_frozen", order=deepcopy(order))

    if view.multiyear:
        for order in pending:
            orders.append(deepcopy(order))
    for cycle in cycles.final_rows({**active_cycles, **corporate.unresolved_cycles()}):
        if cycle.get("merged_into") is not None:
            continue
        if cycle["exit_date"]:
            records["closed_trades"].append(cycle)
            summary.trade(cycle)
        else:
            records["open_trades"].append(cycle)
    result = {"status": "completed", "model": MODEL, "evidence": view.evidence, "accounting_validated": True,
              "snapshot_id": view.identity, "snapshot_hash": view.input_hash,
              **{name: record.rows for name, record in records.items()}, "equity_curve": curve,
              "coverage": {"start_date": days[0], "end_date": days[-1], "trading_days": len(days), "securities": len(view.securities)},
              "assumptions": {"initial_cash": initial, "commission_rate": commission, "minimum_commission": minimum,
                              "slippage_bps": slip * 10000, "max_participation": participation,
                              "rounding": "ROUND_HALF_UP; each monetary component to CNY 0.01; execution price to explicit tick",
                              "risk_free_rate": 0, "annualization_days": 252, "volatility_ddof": 1,
                              "dividend_tax": "before_dividend_tax", "benchmark_kind": view.benchmark_kind,
                              "history_window": history_window, "strategy_price_basis": "raw",
                              "strategy_required_fields": strategy_config.get("required_fields", ["close", "volume"]),
                              "strategy_availability": "after_publication",
                              "decision_time": decision_time, "decision_timezone": "Asia/Shanghai",
                              "strategy_warmup": strategy_config.get("warmup", history_window if strategy_config.get("kind") == "moving_average" else 1)},
              "warnings": ["合成数据仅验证软件逻辑，不构成真实市场证据"] if view.evidence == "synthetic" else []}
    result["warnings"].extend(["日线无法还原开盘排队、冲击成本或日内止损", "期末持仓按收盘或明确停牌估值，不强制卖出"])
    if view.evidence == DAILY:
        result["warnings"].extend(w for w in DAILY_WARNINGS if not w.startswith("派息日收盘后现金可用"))
        timing_label = "收盘后" if after_close_cash else "开盘前（预登记替代情景）"
        result["warnings"].append(f"本次派息日{timing_label}现金可用是研究假设；不是券商到账规律或收益上下界。")
        result["assumptions"].update(daily_research=view.daily_research,
            cash_payment_timing=spec["cash_payment_timing"], strategy_availability="model_after_close_and_any_known_publication")
    if phased_sources:
        result["assumptions"]["corporate_action_policy"] = corporate.policy
        if view.multiyear and view.daily_research['plan'].get('share_exchange_cash_elections'):
            result['assumptions']['share_exchange_cash_elections'] = deepcopy(view.daily_research['plan']['share_exchange_cash_elections'])
        result["assumptions"]["pending_share_valuation"] = "明示参考价；目标有当日收盘价时随收盘价估值；原成本延续"
        result["assumptions"]["corporate_trade_cycles"] = "换股延续原持仓周期；与已持有目标证券合并时汇总原周期现金流并记录合并编号"
        transitions = {item['id']: deepcopy(item['transition_claim']) for item in corporate.events if 'transition_claim' in item}
        if transitions:
            result['assumptions']['conversion_claims'] = transitions
            result['pending_conversion_claims'] = [{key: deepcopy(value) for key, value in claim.items() if key != 'cycle'}
                | {'action_id': aid, 'holding_type': 'nontradable_conversion_claim', 'sellable': 0}
                for aid, claim in corporate.claims.items() if 'transition_claim' in claim]
            result['warnings'].append('待换股请求权的记账日期不是实际登记日；实际登记日未知，收证日期仅作完成上界。待换股权益不可交易，过渡期按明示目标行情估值是研究假设。')
    if state_buys is not None:
        result['assumptions']['state_admission_policy'] = deepcopy(view.state_admission)
        result['assumptions']['daily_buy_limit_accounting'] = 'same_stable_identity_per_day_executed_buys_without_sell_offset'
        result['warnings'].append('风险警示和退市整理买入许可、经验资产条件及无账户外交易均为显式研究假设，不是个人真实交易资格证明。')
    result["metrics"] = calculate_metrics(curve, initial, execution_summary=summary)
    if view.multiyear:
        result["pending_orders"] = deepcopy(pending)
        result["assumptions"].update(benchmark_base_date=view.calendar[view.index[days[0]] - 1],
                                     benchmark_normalization="preceding_last_trading_close")
        scope = view.daily_research['plan']
        if scope.get('identity_scope_contract') is not None:
            result['assumptions']['identity_scope'] = {
                'contract': scope['identity_scope_contract'],
                **{key: deepcopy(scope['selection'][key]) for key in
                   ('strategy_security_ids', 'supporting_security_ids', 'supporting_holdings_policy')}}
    if detail_sink is not None or metrics_only:
        result["detail_counts"] = {name: record.count for name, record in records.items()} | {"equity_curve": len(curve)}
        for name in records:
            del result[name]
    return result


def calculate_metrics(curve, initial_equity, fills=(), orders=(), closed_trades=(), *, execution_summary=None):
    initial = decimal(initial_equity)
    if initial <= 0 or not curve:
        raise ResearchBlocked("metrics_input", "指标需非空净值和正初始权益")
    equities = [decimal(r["equity"]) for r in curve]
    if any(e <= 0 for e in equities):
        raise ResearchBlocked("metrics_input", "净值必须为正，不允许用非法输入制造统计结果")
    returns = [float(equities[i] / (equities[i - 1] if i else initial) - ONE) for i in range(len(equities))]
    peak, max_drawdown, duration, longest = initial, ZERO, 0, 0
    for equity in equities:
        if equity >= peak:
            peak, duration = equity, 0
        else:
            duration += 1
            longest = max(longest, duration)
            max_drawdown = max(max_drawdown, ONE - equity / peak)
    n = len(curve)
    unavailable = {}
    total_return = float(equities[-1] / initial - ONE)
    exponent = math.log(float(equities[-1] / initial)) * 252 / n
    annualized = math.expm1(exponent) if exponent < 709 else None
    if annualized is None:
        unavailable["annualized_return"] = "短样本年化数值溢出"
    volatility = sharpe = None
    if n < 2:
        unavailable.update(volatility="少于两个日收益样本", sharpe="少于两个日收益样本")
    else:
        std = statistics.stdev(returns)
        volatility = std * math.sqrt(252)
        if std == 0:
            unavailable["sharpe"] = "日收益零波动"
        else:
            sharpe = statistics.mean(returns) / std * math.sqrt(252)
    summary = execution_summary or ExecutionSummary()
    if execution_summary is None:
        for row in fills:
            summary.fill(row)
        for row in orders:
            summary.order(row)
        for row in closed_trades:
            summary.trade(row)
    win_rate = summary.wins / summary.closed if summary.closed else None
    if not summary.closed:
        unavailable["win_rate"] = "无建仓至归零的闭合交易"
    profit_loss_ratio = float((summary.win_sum / summary.wins) / (summary.loss_sum / summary.losses)) if summary.wins and summary.losses else None
    if profit_loss_ratio is None:
        unavailable["profit_loss_ratio"] = "缺少盈利或亏损的闭合交易"
    excess = None
    if all(r.get("benchmark_nav") is not None for r in curve):
        excess = (1 + total_return) / float(curve[-1]["benchmark_nav"]) - 1
    else:
        unavailable["excess_return"] = "基准缺失或真实指数口径未确认，不自动更换基准"
    rejection = summary.rejected / summary.executed if summary.executed else None
    if rejection is None:
        unavailable["rejection_ratio"] = "无已执行或拒绝订单"
    fee, slippage = summary.fees, summary.slippage
    turnover = float(summary.notional / (sum(equities) / n))
    exposure = statistics.mean(float(decimal(r.get("market_value", 0)) / equities[i]) for i, r in enumerate(curve))
    return {"total_return": total_return, "annualized_return": annualized, "excess_return": excess,
            "max_drawdown": float(max_drawdown), "drawdown_duration_days": longest, "volatility": volatility,
            "sharpe": sharpe, "win_rate": win_rate, "profit_loss_ratio": profit_loss_ratio,
            "turnover": turnover, "turnover_definition": "双边成交额合计 / 日均权益（非年化）", "average_exposure": exposure,
            "total_cost": format(fee + slippage, "f"), "fees": format(fee, "f"), "slippage_cost": format(slippage, "f"),
            "rejection_ratio": rejection, "closed_trade_count": summary.closed, "observations": n, "unavailable": unavailable}


def run_backtest(spec: dict, snapshot, *, detail_sink=None) -> dict:
    """Run a deterministic account; raises ResearchBlocked instead of fabricating results."""
    try:
        with localcontext() as ctx:
            ctx.prec = 40
            return _run(spec, snapshot, detail_sink=detail_sink)
    except BaseException:
        if detail_sink is not None:
            try:
                detail_sink.abort()
            except BaseException:
                # Cleanup cannot replace the actual account/cancellation error.
                # The worker also owns hard-kill staging cleanup.
                pass
        raise


def _run(spec, snapshot, *, detail_sink=None):
    supported = {"initial_cash", "commission_rate", "minimum_commission", "slippage_bps", "max_participation", "strategy", "start_date", "end_date", "decision_time", "corporate_action_policy", "cash_payment_timing"}
    if not isinstance(spec, dict) or set(spec) - supported:
        raise ResearchBlocked("unknown_execution_parameter", f"账户仅支持明确参数：{sorted(supported)}")
    spec = deepcopy(spec)
    decision_clock(spec.get("decision_time", "21:30"))
    spec_hash = _hash(spec)
    view = make_view(snapshot)
    daily_classification = check_spec(view.daily_research, spec, view) if view.daily_research is not None else None
    if view.evidence != DAILY and "cash_payment_timing" in spec:
        raise ResearchBlocked("cash_model_mode", "派息时序参数只适用于明确的日频研究模式。")
    try:
        require_spec(view.research_scope, spec)
    except ScopeError:
        raise ResearchBlocked("research_scope", "此快照只支持已冻结的策略、账户参数和评价区间；预热期不能作为评价期。") from None
    _verify_fitted_strategy(spec.get("strategy", {}), view)
    start = iso_date(spec.get("start_date") or view.calendar[0])
    end = iso_date(spec.get("end_date") or view.calendar[-1])
    if start > end or start < view.calendar[0] or end > view.calendar[-1]:
        raise ResearchBlocked("requested_coverage", "所请求日期超出已验证日历范围")
    days = [d for d in view.calendar if start <= d <= end]
    if not days:
        raise ResearchBlocked("no_trading_days", "区间无交易日")
    result = _core(spec, view, days, detail_sink=detail_sink)
    result["manifest"] = {"engine_version": "2.0.0", "spec_hash": spec_hash, "snapshot_hash": view.input_hash,
                          "spec": spec, "rounding_contract": "CNY cents HALF_UP, explicit price tick HALF_UP",
                          "execution_contract": "close_freeze_next_open_no_sale_cash_v1"}
    if view.daily_research is not None:
        result["manifest"].update(daily_research=view.daily_research, research_classification=daily_classification)
        selected_assumptions = deepcopy(view.daily_research["assumptions"])
        selected_assumptions.update(cash_payment=spec["cash_payment_timing"],
            cash_spend="next_session_earliest" if spec["cash_payment_timing"] == BASE_CASH else "payment_session_open_subject_to_prior_frozen_budget")
        result["manifest"]["selected_execution_assumptions"] = selected_assumptions
        result["cash_reference"] = {"initial_cash": spec["initial_cash"], "interest_rate": "0", "cumulative_return": "0"}
    if view.research_scope is not None:
        result["manifest"]["research_scope"] = view.research_scope
        result["warnings"].append("仅适用于已冻结证券、日期和策略的描述性个案；不支持统计显著性或全市场推广。")
        result["manifest"]["derived_runs"] = {"parent_plan_sha256": view.research_scope["plan_sha256"],
            "kinds": ["independent_period", "zero_slippage", "double_slippage"],
            "meaning": "现有引擎固定派生计算，不替换已冻结主结果，不作为新候选调参。"}
        result["cash_reference"] = {"initial_cash": spec["initial_cash"], "interest_rate": "0",
                                    "cumulative_return": "0", "meaning": "不交易、零利息现金参照；非收益回测任务。"}
    if detail_sink is not None:
        result["manifest"]["detail_mode"] = "artifact"
    def rows(table):
        return detail_sink.iter_rows(table) if detail_sink is not None else iter(result[table])
    if view.multiyear:
        result["derived_scenarios"] = []
        if detail_sink is None:
            result["derived_details"] = {}
    def derived_run(scenario_id, kind, derived_spec, derived_days):
        class ScenarioSink:
            def append(self, table, row):
                detail_sink.append("derived_" + table, {"scenario_id": scenario_id, "row": row})
            def iter_rows(self, table):
                return (record["row"] for record in detail_sink.iter_rows("derived_" + table) if record["scenario_id"] == scenario_id)
        sink = ScenarioSink() if detail_sink is not None else None
        comparison = _core(derived_spec, view, derived_days, detail_sink=sink)
        metadata = {"scenario_id": scenario_id, "kind": kind, "start_date": derived_days[0], "end_date": derived_days[-1],
                    "spec": deepcopy(derived_spec), "spec_hash": _hash(derived_spec), "snapshot_hash": view.input_hash,
                    "metrics": comparison["metrics"], "pending_orders": comparison["pending_orders"],
                    "detail_counts": comparison.get("detail_counts", {k: len(comparison[k]) for k in
                        ("orders", "fills", "ledger", "signals", "closed_trades", "open_trades", "equity_curve") if k in comparison})}
        result["derived_scenarios"].append(metadata)
        if detail_sink is None:
            result["derived_details"][scenario_id] = comparison
        return comparison, metadata
    continuous, independent = [], []
    periods = [("2012—2014", "2012-01-01", "2014-12-31"), ("2015—2017", "2015-01-01", "2017-12-31"),
               ("2018—2021", "2018-01-01", "2021-12-31"), ("2022年至今", "2022-01-01", "9999-12-31")]
    for label, pstart, pend in periods:
        selected = [i for i, r in enumerate(result["equity_curve"]) if pstart <= r["date"] <= pend]
        if not selected:
            continue
        a, b = selected[0], selected[-1]
        part = deepcopy(result["equity_curve"][a:b + 1])
        initial = result["equity_curve"][a - 1]["equity"] if a else decimal(spec.get("initial_cash", "1000000"))
        base_benchmark = result["equity_curve"][a - 1]["benchmark_nav"] if a else 1.0
        for row in part:
            if view.multiyear:
                base_day = view.calendar[view.index[part[0]["date"]] - 1]
                row["benchmark_nav"] = float(view.benchmark[row["date"]] / view.benchmark[base_day])
            elif row["benchmark_nav"] is not None and base_benchmark:
                row["benchmark_nav"] /= base_benchmark
        pfirst, plast = part[0]["date"], part[-1]["date"]
        pfills = (f for f in rows("fills") if pfirst <= f["date"] <= plast)
        porders = (o for o in rows("orders") if o["execution_date"] and pfirst <= o["execution_date"] <= plast)
        # Boundary-spanning trades are not mislabeled as interval-local round trips.
        ptrades = (t for t in rows("closed_trades") if pfirst <= t["entry_date"] and t["exit_date"] <= plast)
        continuous.append({"label": label, "start_date": pfirst, "end_date": plast, "mode": "continuous_account",
                           "metrics": calculate_metrics(part, initial, pfills, porders, ptrades),
                           "trade_scope": "仅本区间内开始并结束的交易；跨界持仓仍计入日收益"})
        if view.multiyear:
            continuous[-1].update(initial_equity=initial, benchmark_base_date=base_day,
                                  benchmark_return=float(view.benchmark[plast] / view.benchmark[base_day] - ONE))
            rerun, meta = derived_run("independent_" + pfirst.replace("-", "") + "_" + plast.replace("-", ""), "independent_reset",
                                     dict(spec, start_date=pfirst, end_date=plast), [r["date"] for r in part])
        else:
            rerun = _core(spec, view, [r["date"] for r in part], metrics_only=True)
        independent.append({"label": label, "start_date": pfirst, "end_date": plast, "mode": "independent_reset",
                            "metrics": rerun["metrics"], "initial_cash": rerun["assumptions"]["initial_cash"]})
        if view.multiyear:
            independent[-1]["scenario_id"] = meta["scenario_id"]
    result["periods"] = {"continuous": continuous, "independent": independent}
    if view.multiyear:
        annual = []
        for year in sorted({r["date"][:4] for r in result["equity_curve"]}):
            selected = [i for i, row in enumerate(result["equity_curve"]) if row["date"].startswith(year)]
            a, b = selected[0], selected[-1]
            part = deepcopy(result["equity_curve"][a:b + 1])
            first, last = part[0]["date"], part[-1]["date"]
            initial = result["equity_curve"][a - 1]["equity"] if a else decimal(spec["initial_cash"])
            base_day = view.calendar[view.index[first] - 1]
            for row in part:
                row["benchmark_nav"] = float(view.benchmark[row["date"]] / view.benchmark[base_day])
            metrics = calculate_metrics(part, initial,
                (f for f in rows("fills") if first <= f["date"] <= last),
                (o for o in rows("orders") if o["execution_date"] and first <= o["execution_date"] <= last),
                (t for t in rows("closed_trades") if first <= t["entry_date"] and t["exit_date"] <= last))
            annual.append({"year": int(year), "start_date": first, "end_date": last, "initial_equity": initial,
                           "benchmark_base_date": base_day, "benchmark_kind": view.benchmark_kind,
                           "benchmark_return": float(view.benchmark[last] / view.benchmark[base_day] - ONE),
                           "metrics": metrics, "mode": "continuous_same_account",
                           "trade_scope": "仅年度内开始并结束的交易；跨年现金、持仓和应收连续计入日收益"})
        result["annual_performance"] = annual
    base_slip = decimal(spec.get("slippage_bps", "10"))
    result["slippage_sensitivity"] = []
    for label, slip in (("zero", ZERO), ("double", base_slip * 2)):
        alternate = dict(spec, slippage_bps=str(slip))
        if slip >= 10000:
            result["slippage_sensitivity"].append({"label": label, "slippage_bps": slip, "status": "blocked", "reason": "单边滑点达到或超过100%，不定义该执行模型"})
            continue
        if view.multiyear:
            comparison, meta = derived_run("slippage_" + label, "slippage_sensitivity", alternate, days)
            counts = meta["detail_counts"]
        else:
            comparison = _core(alternate, view, days, metrics_only=True)
            counts = comparison["detail_counts"]
        result["slippage_sensitivity"].append({"label": label, "slippage_bps": slip, "metrics": comparison["metrics"],
                                               "status": "completed", "fill_count": counts["fills"], "order_count": counts["orders"]})
        if view.multiyear:
            result["slippage_sensitivity"][-1]["scenario_id"] = meta["scenario_id"]
    if detail_sink is not None:
        result["detail_refs"] = detail_sink.finish()
    return _plain(result)
