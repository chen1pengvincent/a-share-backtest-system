"""Explicit dated states, bound to wire rows and separately cited official facts.

Supplier name/ST agreement is useful evidence but does not manufacture an
official state-change notice or a historical publication timestamp.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import date, timedelta
import json

from .contracts import ResearchBlocked, iso_date
from .daily_research import _file
from .data import canonical
from .listing_intervals import checked_intervals, interval_at
from .multiyear_provider import digest
from .provider_addresses import requested_range, source_day

VERSION = 'explicit-state-intervals-v1'
PRICE_VERSION = 'dated-state-price-limit-v1'
STATES = frozenset({'normal', 'risk_warning', 'delisting'})


def fail(message, code='historical_state_contract'):
    raise ResearchBlocked(code, message)


def next_day(value):
    return (date.fromisoformat(value) + timedelta(days=1)).isoformat()


def checked_refs(refs, allowed, label, *, nonempty=True):
    if (not isinstance(refs, list) or (nonempty and not refs)
            or any(not isinstance(ref, str) or not ref for ref in refs)
            or len(refs) != len(set(refs)) or not set(refs) <= set(allowed)):
        fail(label + '必须引用已冻结且不重复的原件。')
    return refs


def state_from_name(row):
    name, reason = row.get('name'), row.get('change_reason')
    if not isinstance(name, str) or not name or name != name.strip():
        fail('历史名称缺失或含不明确的空白。', 'historical_state_name')
    # Keep the supplier's original name unchanged. The classification is a
    # separate observation, never a substitute for an official transition fact.
    warning = name.upper().startswith(('ST', '*ST', 'SST', 'S*ST'))
    delisting = name.endswith('退')
    if warning and delisting:
        fail('名称同时指向风险警示与退市整理，不能自动挑选状态。', 'historical_state_name')
    result = 'delisting' if delisting else 'risk_warning' if warning else 'normal'
    if reason in {'ST', '*ST', '退市整理期'}:
        declared = 'delisting' if reason == '退市整理期' else 'risk_warning'
        if result != declared:
            fail('历史名称与变更原因相互矛盾。', 'historical_state_name')
    return result


def normalized_name_interval(row):
    first = source_day(row.get('start_date'))
    raw_end = row.get('end_date')
    end = next_day(source_day(raw_end)) if raw_end not in (None, '') else None
    if end is not None and first >= end:
        fail('历史名称区间逆序。', 'historical_state_name')
    return {'effective_from': first, 'effective_to_exclusive': end,
            'state_observation': state_from_name(row), 'source_record': deepcopy(row),
            'source_end_semantics': 'inclusive_converted_to_next_day_exclusive'}


def corroborate_state_rows(names, st_rows, active_days):
    """Check supplier observations only; this grants no execution capability."""
    normalized = [normalized_name_interval(row) for row in names]
    by_day = defaultdict(list)
    for row in st_rows:
        current = source_day(row.get('trade_date'))
        by_day[current].append(row)
    if set(by_day) - set(active_days):
        fail('风险警示原行落在未登记的实际上市交易日之外。', 'historical_state_observation')
    observations = {}
    for current in active_days:
        matching = [r for r in normalized if r['effective_from'] <= current
                    and (r['effective_to_exclusive'] is None or current < r['effective_to_exclusive'])]
        if len(matching) != 1:
            fail(current + '历史名称未唯一覆盖当日。', 'historical_state_name')
        state, name = matching[0]['state_observation'], matching[0]['source_record']['name']
        status = by_day.get(current, [])
        if state == 'risk_warning':
            if (len(status) != 1 or status[0].get('name') != name
                    or status[0].get('type') not in {'ST', '*ST'}):
                fail(current + '风险警示名称与实际 ST 原行不一致或缺日。', 'historical_state_observation')
        elif status:
            fail(current + '普通/退市整理状态与 ST 原行冲突，不能降级或忽略。', 'historical_state_observation')
        observations[current] = state
    return {'state_by_day': observations, 'normalized_name_intervals': normalized,
            'risk_warning_days': sum(s == 'risk_warning' for s in observations.values()),
            'delisting_days': sum(s == 'delisting' for s in observations.values()),
            'evidence_kind': 'supplier_name_and_ST_rows_corroborated_not_official_transition_proof',
            'qualification_granted': False, 'historical_known_at': None}


def load_historical_states(root, manifest, plan, identities, rules, sources, raw, addresses=None):
    policy, filename = plan.get('historical_state_contract'), manifest.get('state_intervals_file')
    if policy is None and filename is None:
        return None
    if (policy != VERSION or not isinstance(filename, str) or not filename
            or plan.get('market_rule_contract') != PRICE_VERSION
            or filename not in {f['path'] for f in manifest['files']}):
        fail('显式状态须同时登记计划、冻结状态文件和按状态的价格规则合同。')
    # Account admission remains a separate research assumption checked by the
    # shared contract; initial cash cannot manufacture investor eligibility.
    from .state_admission import checked_policy
    if checked_policy(plan) is None:
        fail('显式状态缺少单独登记的研究准入假设。')
    document = json.loads(_file(root, filename).read_bytes())
    return HistoricalStates(root, document, plan, identities, rules,
                            manifest.get('proofs', []), sources, raw, addresses)


class HistoricalStates:
    def __init__(self, root, document, plan, identities, rules, proofs, sources, raw, addresses=None):
        if not isinstance(document, dict) or document.get('schema_version') != VERSION:
            fail('历史状态文件版本不受支持。')
        rows = document.get('intervals')
        if not isinstance(rows, list) or not rows:
            fail('必须明确登记非空的状态区间。')
        self.document, self.plan = deepcopy(document), plan
        self.addresses = addresses
        self.securities = {sec['security_id']: sec for sec in identities}
        if len(self.securities) != len(identities) or set(self.securities) != set(plan['selection']['security_ids']):
            fail('状态合同身份与完整计划不一致。')
        self.proofs = {p['id']: p for p in proofs}
        if len(self.proofs) != len(proofs):
            fail('官方原件标识重复。')
        self.rules = {r['id']: r for r in rules}
        if len(self.rules) != len(rules):
            fail('规则标识重复。')
        self.source_rows, self.by_source = self._read_source_rows(root, sources, raw, addresses)
        self.sources, self.intervals = sources, defaultdict(list)
        self._checks, self._active_days = {}, {}
        seen = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id'] or row['id'] in seen:
                fail('状态区间必须有唯一明确标识。')
            seen.add(row['id'])
            sid, state = row.get('security_id'), row.get('state')
            if sid not in self.securities or state not in STATES:
                fail('状态合同含未知身份或状态。')
            first = iso_date(row.get('effective_from'))
            if 'effective_to_exclusive' not in row:
                fail('状态区间必须明确右开结束日。')
            end = iso_date(row['effective_to_exclusive']) if row['effective_to_exclusive'] is not None else None
            if end is not None and end <= first:
                fail('状态区间逆序或为空。')
            if row.get('known_at', 'missing') is not None:
                fail('本合同未证明原始公开时刻，known_at 必须明确为 null。')
            if row.get('model_available_at') != first + 'T15:00:00+08:00':
                fail('状态资料须将研究收盘可用时点与原始公开时点分开登记。')
            rule = self.rules.get(row.get('rule_contract_id'))
            if (rule is None or rule.get('state') != state or rule.get('price_limit_contract') != PRICE_VERSION
                    or first < rule['effective_from']
                    or (rule.get('effective_to') is not None and
                        (end is None or end > next_day(rule['effective_to'])))):
                fail('状态区间没有匹配当期实际规则标识；税费变更须拆规则段。')
            official = checked_refs(row.get('official_refs'), self.proofs, '状态官方来源')
            self._check_official_state_consistency([self.proofs[ref] for ref in official], row)
            for field, api in [('raw_name_refs', 'namechange'), ('raw_st_refs', 'stock_st')]:
                refs = row.get(field)
                if not isinstance(refs, list) or (field == 'raw_name_refs' and not refs):
                    fail(field + '必须明确列出原行引用。')
                keys = [self._check_raw_ref(ref, sid, api) for ref in refs]
                if len(keys) != len(set(keys)):
                    fail('状态区间引用了重复的原行。')
            if state != 'normal' and not any(self._official_state_covers(self.proofs[ref], row) for ref in official):
                fail(sid + '/' + state + '缺少与状态生效区间绑定的官方变更事实；供应商名称/ST吻合不能冒充官方起点。',
                     'historical_state_official')
            previous = self.intervals[sid][-1] if self.intervals[sid] else None
            if previous and (previous['effective_to_exclusive'] is None or first < previous['effective_to_exclusive']):
                fail('状态区间重叠或未按日期排序。')
            listing = [r for r in checked_intervals(self.securities[sid])
                       if r['start'] <= first and (r['end'] is None or (end is not None and end <= r['end']))]
            if len(listing) != 1 or rule['board'] != listing[0]['board']:
                fail('状态规则段跨越上市空档、交易所或板块。')
            self.intervals[sid].append(deepcopy(row))
        if set(self.intervals) != set(self.securities):
            fail('状态合同未覆盖完整证券集合。')

    @staticmethod
    def _check_official_state_consistency(refs, row):
        # All facts in every cited original remain relevant. Finding one
        # supportive fact must never hide an overlapping contradictory fact.
        for proof in refs:
            facts = proof.get('state_facts', [])
            if not isinstance(facts, list):
                fail('所引官方状态事实必须明确列出。', 'historical_state_official')
            for fact in facts:
                if not isinstance(fact, dict) or fact.get('security_id') != row['security_id']:
                    continue
                if (fact.get('state') not in STATES or fact.get('known_at', 'missing') is not None
                        or 'effective_to_exclusive' not in fact):
                    fail('所引官方状态事实不完整或含未经证明的公开时间。', 'historical_state_official')
                first = iso_date(fact.get('effective_from'))
                end = iso_date(fact['effective_to_exclusive']) if fact['effective_to_exclusive'] is not None else None
                if end is not None and end <= first:
                    fail('所引官方状态事实区间无效。', 'historical_state_official')
                overlap = (row['effective_to_exclusive'] is None or first < row['effective_to_exclusive']) and (end is None or row['effective_from'] < end)
                if overlap and fact['state'] != row['state']:
                    fail('所引官方状态事实在同一身份和期间互相矛盾，不能选择有利的一条。', 'historical_state_official')

    @staticmethod
    def _official_state_covers(proof, row):
        # These typed facts must themselves be frozen next to the cited source;
        # this checker does not claim to understand a PDF or certify its reading.
        for fact in proof.get('state_facts', []):
            if not isinstance(fact, dict):
                continue
            if (fact.get('security_id') == row['security_id'] and fact.get('state') == row['state']
                    and fact.get('known_at', 'missing') is None
                    and isinstance(fact.get('effective_from'), str)
                    and iso_date(fact['effective_from']) <= row['effective_from']
                    and 'effective_to_exclusive' in fact):
                end = fact['effective_to_exclusive']
                if end is None or (row['effective_to_exclusive'] is not None
                                   and row['effective_to_exclusive'] <= iso_date(end)):
                    return True
        return False

    def _read_source_rows(self, root, sources, raw, addresses):
        rows, index = defaultdict(list), {}
        by_code = {sec['vendor_code']: sid for sid, sec in self.securities.items()}
        if len(by_code) != len(self.securities) and addresses is None:
            fail('没有地址合同时主代码必须唯一。')
        for api in ('namechange', 'stock_st'):
            recovered = []
            for source in sources.get(api, []):
                if not source.get('wire_bytes_retained') or not source.get('path'):
                    fail('新状态合同需要可逐行重放的名称/ST回执，不接受仅字段表。')
                value = json.loads(_file(root, source['path']).read_bytes())
                if (value.get('id') != source.get('id')
                        or value['id'] != digest(canonical({k: v for k, v in value.items() if k != 'id'}))
                        or canonical(value.get('call')) != canonical(source.get('request'))):
                    fail('名称/ST回执与冻结来源不一致。')
                requested_range(value['call'])
                for offset, record in enumerate(value['result']['rows']):
                    code = record.get('ts_code')
                    sid = addresses.addresses.get(('tushare', api, code)) if addresses else by_code.get(code)
                    if sid is None:
                        if source.get('complete_market_interval'):
                            continue
                        fail('名称/ST原件包含范围外或未登记查询地址。')
                    ref = {'receipt_id': value['id'], 'row_index_zero_based': offset,
                           'record_sha256': digest(canonical(record))}
                    key = (ref['receipt_id'], offset)
                    if key in index:
                        fail('名称/ST来源重复。')
                    entry = {'security_id': sid, 'api': api, 'record': record, 'ref': ref,
                             'receipt_path': source['path'], 'body_sha256': value['body_sha256']}
                    rows[sid, api].append(entry)
                    index[key] = entry
                    recovered.append(record)
            if Counter(canonical(r) for r in recovered) != Counter(canonical(r) for r in raw.get(api, [])):
                fail('所用名称/ST记录无法与全部原始回执逐行对应。')
        return rows, index

    def _check_raw_ref(self, ref, sid, api):
        if (not isinstance(ref, dict) or set(ref) != {'receipt_id', 'row_index_zero_based', 'record_sha256'}
                or type(ref.get('row_index_zero_based')) is not int or ref['row_index_zero_based'] < 0):
            fail('原行引用必须明确回执、零起始行号与字段指纹。')
        key = ref['receipt_id'], ref['row_index_zero_based']
        row = self.by_source.get(key)
        if (row is None or row['security_id'] != sid or row['api'] != api
                or canonical(row['ref']) != canonical(ref)):
            fail('状态原行引用的身份、接口、行号或指纹不一致。')
        return key

    def validate_security(self, sid, active_days, names, st_rows):
        checks = corroborate_state_rows(names, st_rows, active_days)
        used = set()
        for current, observed in checks['state_by_day'].items():
            row = self.at(sid, current)
            used.add(row['id'])
            if row['state'] != observed:
                fail(current + '显式状态与名称/ST原件矛盾。', 'historical_state_observation')
        if used != {r['id'] for r in self.intervals[sid]}:
            fail('存在未被登记实际上市交易日使用的状态规则段。')
        for row in self.intervals[sid]:
            covered = [d for d in active_days if row['effective_from'] <= d
                       and (row['effective_to_exclusive'] is None or d < row['effective_to_exclusive'])]
            expected_names, expected_st = set(), set()
            for entry in self.source_rows[sid, 'namechange']:
                normalized = normalized_name_interval(entry['record'])
                if any(normalized['effective_from'] <= d and (normalized['effective_to_exclusive'] is None
                       or d < normalized['effective_to_exclusive']) for d in covered):
                    expected_names.add((entry['ref']['receipt_id'], entry['ref']['row_index_zero_based']))
            for entry in self.source_rows[sid, 'stock_st']:
                if source_day(entry['record']['trade_date']) in covered:
                    expected_st.add((entry['ref']['receipt_id'], entry['ref']['row_index_zero_based']))
            for field, expected in [('raw_name_refs', expected_names), ('raw_st_refs', expected_st)]:
                if {(ref['receipt_id'], ref['row_index_zero_based']) for ref in row[field]} != expected:
                    fail('状态区间必须保留所用日期的全部名称/ST原行，不能选择或遗漏。')
        # A filtered empty ST response must not prove that a period is normal.
        if self.addresses:
            self.addresses.require_sparse_days('stock_st', sid, active_days)
        for current in ([] if self.addresses else active_days):
            covered = False
            for source in self.sources.get('stock_st', []):
                call = source['request']
                first, end = requested_range(call)
                code = call['params'].get('ts_code')
                if code is not None and code != self.securities[sid]['vendor_code']:
                    continue
                if code is None and not source.get('complete_market_interval'):
                    continue
                covered |= first is not None and first <= current < end
            if not covered:
                fail(current + '状态判定缺少完整实际 ST 查询，空表不能证明普通状态。',
                     'historical_state_request_coverage')
        self._checks[sid], self._active_days[sid] = checks, list(active_days)
        return checks

    def at(self, sid, current):
        matching = [r for r in self.intervals.get(sid, []) if r['effective_from'] <= current
                    and (r['effective_to_exclusive'] is None or current < r['effective_to_exclusive'])]
        if len(matching) != 1:
            fail(sid + current + '显式状态区间缺失或不唯一。')
        return matching[0]

    def state_origin(self, sid, current):
        """Use the original name transition, not a later tax/rule slice start."""
        state = self.at(sid, current)['state']
        entries = [normalized_name_interval(e['record']) for e in self.source_rows[sid, 'namechange']]
        entries = sorted({canonical(e): e for e in entries}.values(), key=lambda r: r['effective_from'])
        matches = [e for e in entries if e['effective_from'] <= current
                   and (e['effective_to_exclusive'] is None or current < e['effective_to_exclusive'])]
        if not matches or any(e['state_observation'] != state for e in matches):
            fail('状态起点不能由规则切片推定。')
        first = min(e['effective_from'] for e in matches)
        for entry in reversed(entries):
            if entry['state_observation'] == state and entry['effective_to_exclusive'] == first:
                first = entry['effective_from']
        return first

    def report(self):
        return {'schema_version': VERSION, 'intervals': deepcopy(self.document['intervals']),
                'supplier_observation_checks': deepcopy(self._checks), 'historical_known_at': None,
                'official_fact_interpretation': 'frozen_explicit_source_reading_not_automatic_PDF_semantic_certification'}
