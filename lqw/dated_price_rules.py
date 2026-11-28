"""Source-bound price provisions and original event anchors, never tax slices.

Typed facts are a frozen, reviewable reading of cited documents, not an
automatic semantic certification of PDF contents or original publication time.
"""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
import json

from .contracts import ResearchBlocked, decimal, iso_date
from .daily_research import _file
from .data import canonical
from .historical_states import PRICE_VERSION, checked_refs
from .listing_intervals import checked_intervals, interval_at
from .rules import RuleBook

VERSION = PRICE_VERSION
IPO_KINDS = {'ordinary_from_first_session', 'unrestricted_initial_sessions', 'issue_price_first_session'}


def fail(message, code='dated_state_price_rule'):
    raise ResearchBlocked(code, message)


def load_dated_state_prices(root, manifest, plan, identities, rules, states):
    version, filename = plan.get('market_rule_contract'), manifest.get('price_rule_events_file')
    if version != VERSION and filename is None:
        return None
    if (version != VERSION or states is None or not isinstance(filename, str) or not filename
            or filename not in {f['path'] for f in manifest['files']}):
        fail('按状态的价格规则必须绑定显式状态合同及冻结的原始事件文件。')
    document = json.loads(_file(root, filename).read_bytes())
    return DatedStatePrices(document, identities, rules, states, manifest.get('proofs', []))


class DatedStatePrices:
    def __init__(self, document, identities, rules, states, proofs):
        if not isinstance(document, dict) or document.get('schema_version') != VERSION:
            fail('价格事件文件版本不受支持。')
        events = document.get('events')
        if not isinstance(events, list) or not events:
            fail('必须登记原始上市及退市整理事件，不能用规则切片日期代替。')
        self.document, self.states = deepcopy(document), states
        self.securities = {s['security_id']: s for s in identities}
        self.proofs = {p['id']: p for p in proofs}
        self.rules = {r['id']: r for r in rules}
        if len(self.rules) != len(rules) or len(self.proofs) != len(proofs):
            fail('价格规则或来源标识重复。')
        self.rulebook = RuleBook(rules, 'research_model')
        self.events, self._used_events = {}, set()
        for rule in rules:
            if rule.get('price_limit_contract') != VERSION:
                fail('显式状态合同不能混用其他版本价格规则。')
            if decimal(rule.get('price_tick')) != Decimal('.01'):
                fail('本版价格条款按人民币0.01元计算，不能同时登记不同成交价格单位。')
            if rule.get('known_at') is not None:
                fail('本版未证明规则原始公开时刻，不能填写推测的 known_at。')
            provision = rule.get('price_provision')
            if not isinstance(provision, dict) or set(provision) != {
                    'board', 'state', 'effective_from', 'effective_to_exclusive', 'rate', 'source_refs'}:
                fail('规则必须独立登记价格条款、适用日期、状态和来源。')
            refs = checked_refs(provision['source_refs'], self.proofs, '价格条款来源')
            if not set(refs) <= set(rule['source_refs']):
                fail('价格条款来源必须同时绑定所用规则。')
            first = iso_date(provision['effective_from'])
            end = iso_date(provision['effective_to_exclusive']) if provision['effective_to_exclusive'] else None
            rate = decimal(provision['rate'])
            if (provision['board'] != rule['board'] or provision['state'] != rule['state']
                    or not 0 < rate < 1 or first > rule['effective_from']
                    or (end is not None and (end <= first or rule.get('effective_to') is None or rule['effective_to'] >= end))):
                fail('规则超出价格条款的板块、状态、生效期或幅度范围。')
            fact = {k: v for k, v in provision.items() if k != 'source_refs'}
            for ref in refs:
                facts = self.proofs[ref].get('price_rule_facts', [])
                if not isinstance(facts, list):
                    fail('所引价格条款事实必须明确列出。')
                for other in facts:
                    if not isinstance(other, dict) or (other.get('board'), other.get('state')) != (rule['board'], rule['state']):
                        continue
                    if set(other) != set(fact):
                        fail('所引同板块状态的价格条款含未知或缺失字段。')
                    other_first = iso_date(other['effective_from'])
                    other_end = iso_date(other['effective_to_exclusive']) if other['effective_to_exclusive'] is not None else None
                    other_rate = decimal(other['rate'])
                    if (other_end is not None and other_end <= other_first) or not 0 < other_rate < 1:
                        fail('所引价格条款的期间或比例无效。')
                    overlap = (end is None or other_first < end) and (other_end is None or first < other_end)
                    if overlap and rate != other_rate:
                        fail('所引价格条款在同板块状态的重叠期间互相矛盾，不能选择有利的一条。')
            if not any(any(canonical(f) == canonical(fact) for f in self.proofs[ref].get('price_rule_facts', [])) for ref in refs):
                fail('价格条款没有绑定对应生效期的官方原件事实，不能把新规则倒用到旧日。')
        seen = set()
        for event in events:
            if not isinstance(event, dict):
                fail('价格事件必须是明确记录。')
            sid, kind = event.get('security_id'), event.get('kind')
            current = iso_date(event.get('date'))
            key = sid, kind, current
            if (sid not in self.securities or kind not in {'ipo', 'delisting_entry'}
                    or not isinstance(event.get('id'), str) or not event['id']
                    or event['id'] in seen or key in self.events):
                fail('原始价格事件身份、种类或标识无效或重复。')
            seen.add(event['id'])
            if event.get('known_at', 'missing') is not None:
                fail('事件原始公开时间未证明，known_at 必须明确为 null。')
            if event.get('model_available_at') != current + 'T15:00:00+08:00':
                fail('事件必须将研究收盘可用时间与历史公开时间分开。')
            refs = checked_refs(event.get('official_refs'), self.proofs, '价格事件来源')
            sec = self.securities[sid]
            listing = interval_at(checked_intervals(sec), current)
            if listing is None or event.get('listing_interval_start') != listing['start']:
                fail('价格事件没有绑定实际上市区间。')
            if kind == 'ipo' and (current != sec['list_date'] or current != checked_intervals(sec)[0]['start']):
                fail('首次上市事件必须锚定原始上市日，转板或后来的规则切片不得重置。')
            policy = event.get('session_policy')
            if not isinstance(policy, dict):
                fail('价格事件缺少明确的初期交易日处理。')
            policy_refs = checked_refs(policy.get('source_refs'), self.proofs, '初期交易规则来源')
            pkind, sessions = policy.get('kind'), policy.get('sessions')
            valid_kinds = IPO_KINDS if kind == 'ipo' else {'unrestricted_initial_sessions', 'ordinary_from_first_session'}
            if pkind not in valid_kinds or type(sessions) is not int:
                fail('原始事件初期规则或交易日数量无效。')
            if ((pkind == 'ordinary_from_first_session' and sessions != 0)
                    or (pkind == 'issue_price_first_session' and sessions != 1)
                    or (pkind == 'unrestricted_initial_sessions' and not 1 <= sessions <= (5 if kind == 'ipo' else 1))):
                fail('初期交易日数量与事件规则不一致。')
            policy_fact = {k: v for k, v in policy.items() if k != 'source_refs'}
            expected_policy_fact = {'event_kind': kind, 'board': listing['board'], **policy_fact}
            for ref in policy_refs:
                facts = self.proofs[ref].get('initial_price_rule_facts', [])
                if not isinstance(facts, list):
                    fail('所引初期价格规则必须明确列出。')
                for other in facts:
                    if not isinstance(other, dict) or (other.get('event_kind'), other.get('board')) != (kind, listing['board']):
                        continue
                    if 'event_effective_to_exclusive' not in other:
                        fail('所引初期价格规则缺少适用终点。')
                    other_first = iso_date(other.get('event_effective_from'))
                    other_end = iso_date(other['event_effective_to_exclusive']) if other['event_effective_to_exclusive'] is not None else None
                    if other_end is not None and other_end <= other_first:
                        fail('所引初期价格规则期间无效。')
                    if other_first <= current and (other_end is None or current < other_end):
                        semantic = {k: v for k, v in other.items() if k not in {'event_effective_from', 'event_effective_to_exclusive'}}
                        selected_semantic = {k: v for k, v in expected_policy_fact.items() if k not in {'event_effective_from', 'event_effective_to_exclusive'}}
                        if canonical(semantic) != canonical(selected_semantic):
                            fail('所引初期价格规则在同板块事件的适用日期互相矛盾，不能选择有利的一条。')
            if not any(any(canonical(f) == canonical(expected_policy_fact) for f in self.proofs[ref].get('initial_price_rule_facts', [])) for ref in policy_refs):
                fail('初期交易规则缺少所引原件中的对应条款事实。')
            first, last = iso_date(policy.get('event_effective_from')), policy.get('event_effective_to_exclusive')
            last = iso_date(last) if last is not None else None
            if first > current or (last is not None and not current < last):
                fail('初期规则不能倒用于规则生效前的上市或退市整理事件。')
            event_fact = {'security_id': sid, 'kind': kind, 'date': current, 'known_at': None}
            if pkind == 'issue_price_first_session':
                price = decimal(event.get('issue_price'))
                if price <= 0:
                    fail('首日限制需要独立发行文件证明的发行价。', 'dated_state_issue_price')
                event_fact['issue_price'] = event['issue_price']
                if (set(policy) != {'kind', 'sessions', 'event_effective_from', 'event_effective_to_exclusive',
                        'source_refs', 'up_rate', 'down_rate', 'opening_up_rate', 'opening_down_rate'}
                        or [decimal(policy.get(k)) for k in ('up_rate', 'down_rate', 'opening_up_rate', 'opening_down_rate')]
                           != [Decimal('.44'), Decimal('.36'), Decimal('.2'), Decimal('.2')]):
                    fail('2014 首日规则必须明确全天与开盘的各自边界。')
            elif set(policy) != {'kind', 'sessions', 'event_effective_from', 'event_effective_to_exclusive', 'source_refs'}:
                fail('初期规则含未定义的额外字段。')
            supported_fields = set()
            for ref in refs:
                for fact in self.proofs[ref].get('price_event_facts', []):
                    if not isinstance(fact, dict) or fact.get('security_id') != sid or fact.get('kind') != kind:
                        continue
                    if (not set(fact) <= set(event_fact) or fact.get('known_at', 'missing') is not None
                            or any(canonical(value) != canonical(event_fact[field]) for field, value in fact.items())):
                        fail('价格事件引用的官方事实互相冲突或含未定义字段。', 'dated_state_event_source')
                    supported_fields.update(fact)
            if supported_fields != set(event_fact):
                fail('上市事件或发行价缺少独立官方事实，供应商昨收不能冒充发行价。', 'dated_state_issue_price' if pkind == 'issue_price_first_session' else 'dated_state_event_source')
            self.events[key] = deepcopy(event)
        for sid in self.securities:
            if sum(k[0] == sid and k[1] == 'ipo' for k in self.events) != 1:
                fail('每个证券必须且只能登记一个原始上市事件。')

    def at(self, sid, current, calendar):
        state_row = self.states.at(sid, current)
        rule = self.rules[state_row['rule_contract_id']]
        selected = self.rulebook.at(current, rule['board'], state_row['state'])
        if selected.identity != rule['id']:
            fail('状态指定规则与实际执行规则不一致。')
        rate = decimal(rule['price_provision']['rate'])
        result = {'rate': rate, 'up_rate': rate, 'down_rate': rate, 'unrestricted': False,
                  'rule_id': rule['id'], 'source_refs': rule['price_provision']['source_refs'],
                  'reference_basis': 'previous_close', 'opening_order_policy': 'standard_proxy',
                  'state': state_row['state'], 'historical_known_at': None}
        sec = self.securities[sid]
        event = self.events[sid, 'ipo', sec['list_date']]
        # The original IPO event is used on every day to demonstrate that a
        # later transfer or amended trading provision cannot restart IPO days.
        ipo_days = self._sessions(event, calendar)
        self._used_events.add(event['id'])
        result['original_ipo_event_id'], result['initial_sessions'] = event['id'], ipo_days
        if current in ipo_days:
            if state_row['state'] != 'normal':
                fail('上市初期与非普通状态冲突。')
            result.update(self._event_rule(event))
        if state_row['state'] == 'delisting':
            origin = self.states.state_origin(sid, current)
            event = self.events.get((sid, 'delisting_entry', origin))
            if event is None:
                fail('退市整理首日缺少原始状态起点事件，不能从税费切片推定。')
            self._used_events.add(event['id'])
            initial = self._sessions(event, calendar)
            result['delisting_initial_sessions'] = initial
            result['delisting_entry_event_id'] = event['id']
            if current in initial:
                result.update(self._event_rule(event))
        return result

    @staticmethod
    def _sessions(event, calendar):
        count, first = event['session_policy']['sessions'], event['date']
        if not calendar or (calendar[0] <= first <= calendar[-1] and first not in calendar):
            fail('原始价格事件并非该所已验证的实际交易日。', 'dated_state_event_calendar')
        if not count:
            return []
        if first not in calendar:
            fail('原始事件日缺少实际交易所日历，不能用行情行数或后来规则日期推算。', 'dated_state_event_calendar')
        sessions = [d for d in calendar if d >= first][:count]
        if len(sessions) != count:
            fail('原始事件的初期实际交易日历尚不完整。', 'dated_state_event_calendar')
        return sessions

    @staticmethod
    def _event_rule(event):
        policy = event['session_policy']
        result = {'unrestricted': policy['kind'] == 'unrestricted_initial_sessions',
                  'anchor_event_id': event['id'], 'anchor_event_date': event['date'],
                  'event_source_refs': event['official_refs'], 'initial_rule_source_refs': policy['source_refs']}
        if policy['kind'] == 'issue_price_first_session':
            result.update(rate=None, up_rate=decimal(policy['up_rate']), down_rate=decimal(policy['down_rate']),
                          opening_up_rate=decimal(policy['opening_up_rate']), opening_down_rate=decimal(policy['opening_down_rate']),
                          issue_price=decimal(event['issue_price']), reference_basis='independent_official_issue_price',
                          opening_order_policy='block_ipo_auction_unmodeled')
        return result

    def report(self):
        if self._used_events != {event['id'] for event in self.events.values()}:
            fail('存在未实际使用的价格事件，不能保留失效豁免。')
        return {'schema_version': VERSION, 'events': deepcopy(self.document['events']),
                'historical_known_at': None, 'event_anchor_basis': 'original_listing_or_continuous_state_not_rule_slice',
                'source_reading_boundary': 'frozen_explicit_facts_not_automatic_PDF_semantic_certification'}


def expected_limits(price_rule, previous):
    if price_rule['unrestricted']:
        return None, None
    base = price_rule['issue_price'] if price_rule['reference_basis'] == 'independent_official_issue_price' else previous
    if price_rule['reference_basis'] == 'independent_official_issue_price' and previous != base:
        fail('上市首日供应商参考价与独立发行价不一致，不能忽略原始冲突。', 'dated_state_issue_price')
    return ((base * (1 + price_rule['up_rate'])).quantize(Decimal('.01'), rounding=ROUND_HALF_UP),
            (base * (1 - price_rule['down_rate'])).quantize(Decimal('.01'), rounding=ROUND_HALF_UP))


def check_opening_bounds(price_rule, row):
    if row is None or price_rule['reference_basis'] != 'independent_official_issue_price':
        return
    base = price_rule['issue_price']
    up = (base * (1 + price_rule['opening_up_rate'])).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    down = (base * (1 - price_rule['opening_down_rate'])).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    if not down <= decimal(row['open']) <= up:
        fail('首次上市原始开盘价超出独立发行价推导的开盘边界。', 'dated_state_opening_bounds')


def report_rule(price_rule):
    return {k: str(v) if isinstance(v, Decimal) else v for k, v in price_rule.items()}
