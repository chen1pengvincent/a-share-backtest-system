"""Opt-in query-address lineage, separate from dated market-code aliases.

Every address/API request is bound to a frozen receipt, including empty results.
Logical observations may join identical payloads but always retain every wire row.
This contract supplies no calendar, trading rule, or historical publication proof.
"""
from collections import defaultdict
from copy import deepcopy
from datetime import date, datetime, timedelta
import json

from .contracts import ResearchBlocked, iso_date
from .daily_research import _file
from .data import canonical
from .listing_intervals import checked_intervals

VERSION = 'provider-address-lineage-v1'
APIS = frozenset({'daily', 'adj_factor', 'stk_limit', 'stock_st', 'suspend_d',
                  'stock_basic', 'namechange', 'dividend'})
DATED_APIS = APIS - {'stock_basic', 'namechange', 'dividend'}


def fail(message, code='provider_address_contract'):
    raise ResearchBlocked(code, message)


def source_day(value):
    if isinstance(value, str) and len(value) == 8 and value.isascii() and value.isdigit():
        value = value[:4] + '-' + value[4:6] + '-' + value[6:]
    return iso_date(value)


def requested_range(call):
    """Return the *actual* half-open request range, never infer it from rows."""
    api, params = call.get('api'), call.get('params')
    if api not in APIS or not isinstance(params, dict):
        fail('请求接口或参数对象未知。')
    if 'ts_code' in params and (not isinstance(params['ts_code'], str) or not params['ts_code']):
        fail('按证券请求必须提供明确非空查询地址。')
    if api in DATED_APIS:
        # Additional filters (for example suspend_type='R', offset or type)
        # can turn an empty response into a false assertion of no events.
        allowed_shapes = [ {'ts_code', 'start_date', 'end_date'},
                           {'ts_code', 'trade_date'}, {'trade_date'} ]
        if api == 'suspend_d':
            allowed_shapes.append({'start_date', 'end_date'})
    else:
        # The supported identity/event requests are complete address histories.
        allowed_shapes = [{'ts_code'}]
    if set(params) not in allowed_shapes:
        fail(api + '实际参数含筛选/分页或未支持的查询形状，不能证明完整覆盖。',
             'provider_address_request_coverage')
    if params.get('trade_date'):
        if params.get('start_date') or params.get('end_date'):
            fail('查询同时含逐日和区间日期，无法解释覆盖范围。')
        first = source_day(params['trade_date'])
        return first, (date.fromisoformat(first) + timedelta(days=1)).isoformat()
    if params.get('start_date') and params.get('end_date'):
        first, last = source_day(params['start_date']), source_day(params['end_date'])
        if first > last:
            fail('查询日期逆序。')
        return first, (date.fromisoformat(last) + timedelta(days=1)).isoformat()
    if params.get('start_date') or params.get('end_date') or call['api'] in DATED_APIS:
        fail('查询没有完整的实际日期范围。')
    # Date-free identity/event history must really request the whole address.
    if set(params) != {'ts_code'}:
        fail('无日期历史查询必须明确且仅按证券地址请求。')
    return None, None


def load_provider_addresses(root, manifest, plan, identities):
    policy, filename = plan.get('identity_address_contract'), manifest.get('provider_addresses_file')
    if policy is None and filename is None:
        return None
    if policy != VERSION or not isinstance(filename, str) or not filename:
        fail('多地址合同必须由计划及冻结清单同时明确启用。')
    if filename not in {r['path'] for r in manifest['files']}:
        fail('地址合同未进入冻结文件清单。')
    return ProviderAddresses(json.loads(_file(root, filename).read_bytes()), plan, identities,
                             {p['id'] for p in manifest.get('proofs', [])})


class ProviderAddresses:
    """Validated identity mappings; mutable state tracks only replayed requests."""

    def __init__(self, document, plan, identities, proof_ids):
        if not isinstance(document, dict) or document.get('schema_version') != VERSION:
            fail('地址合同版本不受支持。')
        rows = document.get('identities')
        if not isinstance(rows, list) or not rows:
            fail('地址合同身份列表为空。')
        securities = {r['security_id']: r for r in identities}
        if len(securities) != len(identities):
            fail('同一稳定身份重复登记。')
        self.document = deepcopy(document)
        self.aliases, self.addresses, self.requests = [], {}, {}
        self._seen = set()
        self._proof_ids = proof_ids
        seen_ids = set()
        for identity in rows:
            if not isinstance(identity, dict):
                fail('地址合同身份必须是对象。')
            sid = identity.get('security_id')
            if sid not in securities or sid in seen_ids:
                fail('地址合同含未知或重复的稳定身份。')
            seen_ids.add(sid)
            aliases = identity.get('historical_market_code_intervals')
            addresses = identity.get('addresses')
            if not isinstance(aliases, list) or not aliases or not isinstance(addresses, list) or not addresses:
                fail('每个身份必须分别登记市场代码区间和查询地址。')
            previous = None
            local_aliases = []
            for alias in aliases:
                if not isinstance(alias, dict) or not isinstance(alias.get('code'), str) or not alias['code']:
                    fail('市场代码缺失。')
                start = iso_date(alias.get('effective_from'))
                end = iso_date(alias['effective_to']) if alias.get('effective_to') is not None else None
                if (end is not None and start >= end) or (previous and
                        (previous['effective_to'] is None or start < previous['effective_to'])):
                    fail('历史市场代码区间重叠、逆序或为空。')
                self._evidence(alias)
                value = {'security_id': sid, 'code': alias['code'], 'effective_from': start,
                         'effective_to': end, 'source': VERSION + ':' + ','.join(alias['source_refs']),
                         'source_refs': deepcopy(alias['source_refs']),
                         'historical_known_at': alias['historical_known_at']}
                previous = value
                local_aliases.append(value)
            # The exact listing periods, including transfer gaps, must be covered.
            collapsed = []
            for alias in local_aliases:
                if collapsed and collapsed[-1]['end'] == alias['effective_from']:
                    collapsed[-1]['end'] = alias['effective_to']
                else:
                    collapsed.append({'start': alias['effective_from'], 'end': alias['effective_to']})
            listing = []
            for interval in checked_intervals(securities[sid]):
                if listing and listing[-1]['end'] == interval['start']:
                    listing[-1]['end'] = interval['end']
                else:
                    listing.append({'start': interval['start'], 'end': interval['end']})
            if collapsed != listing:
                fail('市场代码区间未精确覆盖身份上市区间或填平了退市转板空档。')
            self.aliases.extend(local_aliases)
            local_codes = set()
            for address in addresses:
                if not isinstance(address, dict):
                    fail('查询地址必须是对象。')
                provider, code = address.get('provider'), address.get('query_code')
                scope, requests = address.get('api_scope'), address.get('requested_intervals')
                if provider != 'tushare' or not isinstance(code, str) or not code or code in local_codes:
                    fail('查询地址未知或重复。')
                if (not isinstance(scope, list) or not scope or any(not isinstance(a, str) for a in scope)
                        or len(scope) != len(set(scope)) or not set(scope) <= APIS
                        or not isinstance(requests, list) or not requests):
                    fail('查询地址必须明确登记接口和实际请求。')
                self._evidence(address)
                local_codes.add(code)
                for api in scope:
                    key = provider, api, code
                    if key in self.addresses:
                        fail('同一供应商地址及接口被分配给两个稳定身份。')
                    self.addresses[key] = sid
                request_apis = set()
                for request in requests:
                    if not isinstance(request, dict) or request.get('api') not in scope:
                        fail('请求接口未在该地址登记。')
                    api, receipt_id = request['api'], request.get('receipt_id')
                    if not isinstance(receipt_id, str) or len(receipt_id) != 64 or any(c not in '0123456789abcdef' for c in receipt_id):
                        fail('实际请求必须绑定完整回执指纹。')
                    if 'start' not in request or 'end_exclusive' not in request:
                        fail('请求必须明确日期区间；无日期历史请求两端显式为 null。')
                    first, end = request['start'], request['end_exclusive']
                    if first is None and end is None:
                        if api in DATED_APIS:
                            fail('逐日资料或稀疏状态请求不能用无日期范围。')
                    elif first is None or end is None or iso_date(first) >= iso_date(end):
                        fail('查询区间为空、逆序或不完整。')
                    key = receipt_id, api, code
                    if key in self.requests:
                        fail('地址合同重复登记同一请求。')
                    self.requests[key] = (first, end)
                    request_apis.add(api)
                if set(scope) != request_apis:
                    fail('登记接口没有对应实际请求。')
            if securities[sid]['vendor_code'] not in local_codes or any(a['code'] not in local_codes for a in local_aliases):
                fail('登记主代码或历史市场代码没有对应查询地址。')
        if seen_ids != set(securities) or seen_ids != set(plan['selection']['security_ids']):
            fail('地址合同、输入与计划必须是同一完整稳定身份集合。')
        codes = plan['selection'].get('vendor_codes')
        if (not isinstance(codes, list) or any(not isinstance(c, str) for c in codes)
                or len(codes) != len(set(codes)) or set(codes) != self.registered_codes):
            fail('计划查询地址必须等于地址合同完整并集。')
        for index, alias in enumerate(self.aliases):
            for other in self.aliases[index + 1:]:
                if (alias['code'] == other['code'] and alias['security_id'] != other['security_id']
                        and alias['effective_from'] < (other['effective_to'] or '9999-12-31')
                        and other['effective_from'] < (alias['effective_to'] or '9999-12-31')):
                    fail('同一时段市场代码对应多个稳定身份。')

    def _evidence(self, value):
        refs = value.get('source_refs')
        if (not isinstance(refs, list) or not refs or any(not isinstance(r, str) for r in refs)
                or len(refs) != len(set(refs)) or not set(refs) <= self._proof_ids
                or 'historical_known_at' not in value):
            fail('身份映射缺少冻结原件引用或明确的历史公开时点边界。')
        timestamp = value['historical_known_at']
        if timestamp is not None:
            try:
                parsed = datetime.fromisoformat(timestamp)
                if parsed.tzinfo is None:
                    raise ValueError()
            except (TypeError, ValueError):
                fail('历史公开时点必须未知为 null 或包含时区的完整时刻。')

    @property
    def registered_codes(self):
        return {code for _, _, code in self.addresses}

    def market_code(self, sid, current):
        matches = [a for a in self.aliases if a['security_id'] == sid
                   and a['effective_from'] <= current and (a['effective_to'] is None or current < a['effective_to'])]
        if len(matches) != 1:
            fail(current + '市场代码未覆盖或存在歧义。')
        return matches[0]['code']

    def _bind_request(self, call, rid, market_selected):
        api = call['api']
        if api not in APIS:
            return None
        if call.get('provider') != 'tushare':
            fail('未支持的供应商地址。')
        requested_code = call['params'].get('ts_code')
        keys = [key for key in self.requests if key[:2] == (rid, api)]
        if not keys or (not market_selected and (not requested_code or len(keys) != 1 or keys[0][2] != requested_code)):
            fail(api + '请求未知、未登记或地址与冻结回执不一致。')
        actual = requested_range(call)
        for key in keys:
            if key in self._seen or self.requests[key] != actual:
                fail('请求重复，或登记区间与原回执实际请求不一致。')
            self._seen.add(key)
        return {key[2] for key in keys}, actual

    def bind_checked_sources(self, sources):
        """Rebuild request coverage from sources already checked by check_bundle."""
        for api in APIS:
            for source in sources.get(api, []):
                if not source.get('wire_bytes_retained') or 'request' not in source:
                    fail('新地址合同只接受可重放的主回执。')
                self._bind_request(source['request'], source['id'], bool(source.get('complete_market_interval')))
        self.finish_requests()
        for sid, code in {(r['security_id'], r['code']) for r in self.aliases}:
            for api in ('namechange', 'dividend'):
                if not any(key[1:] == (api, code) and bounds == (None, None)
                           and key in self._seen for key, bounds in self.requests.items()):
                    fail(sid + '/' + code + '/' + api + '缺少该历史地址的完整实际历史查询。',
                         'provider_address_request_coverage')

    def bind_receipt(self, receipt, selected, *, market_selected=False):
        """Bind replayed request plus zero-based original wire row indexes."""
        api, rid = receipt['call']['api'], receipt['id']
        if api not in APIS:
            return None
        allowed, actual = self._bind_request(receipt['call'], rid, market_selected)
        selected_ids = {id(row) for row in selected}
        refs = []
        for index, row in enumerate(receipt['result']['rows']):
            if id(row) not in selected_ids:
                continue
            code = row.get('ts_code')
            if code not in allowed or ('tushare', api, code) not in self.addresses:
                fail(api + '返回未登记地址或超出本次请求的地址。')
            if api in DATED_APIS:
                current = source_day(row.get('trade_date'))
                if not actual[0] <= current < actual[1]:
                    fail('原件行超出实际请求日期。')
            refs.append({'provider': 'tushare', 'query_code': code, 'receipt_id': rid,
                         'body_sha256': receipt['body_sha256'], 'row_index_zero_based': index})
        if len(refs) != len(selected):
            fail('选中行无法逐一绑定原始正文位置。')
        return refs

    def finish_requests(self):
        if self._seen != set(self.requests):
            fail('登记的地址请求未全部重放；未请求的空表不能证明没有事件。', 'provider_address_request_coverage')

    def require_sparse_days(self, api, sid, expected):
        """Each historical address needs its own actual sparse-query coverage.

        A new alias's empty backfill cannot certify the old address's period.
        """
        for current in expected:
            code = self.market_code(sid, current)
            if not any(rid_api_code[1:] == (api, code) and bounds[0] is not None
                       and bounds[0] <= current < bounds[1] and rid_api_code in self._seen
                       for rid_api_code, bounds in self.requests.items()):
                fail(sid + current + api + '历史市场地址未实际完整请求，不能把另一地址空表视作无事件。',
                     'provider_address_request_coverage')

    def logical_rows(self, raw, sources):
        """Return identity-indexed observations; exact payload conflicts block."""
        result = defaultdict(list, {api: rows for api, rows in raw.items() if api not in APIS})
        groups = {}
        for api in sorted(APIS):
            references = [ref for source in sources.get(api, [])
                          for ref in source.get('provider_address_row_refs', [])]
            if len(references) != len(raw.get(api, [])):
                fail('每条主原件行都必须绑定可重放回执；旧版仅字段表不支持新地址合同。')
            for row, reference in zip(raw.get(api, []), references):
                sid = self.addresses.get(('tushare', api, row.get('ts_code')))
                if sid is None or reference['query_code'] != row.get('ts_code'):
                    fail('原件行查询地址未登记或来源错位。')
                payload = {k: v for k, v in row.items() if k != 'ts_code'}
                if api == 'stock_basic':
                    if row.get('symbol') != row['ts_code'].split('.')[0]:
                        fail('主表 symbol 与原查询地址矛盾。')
                    payload.pop('symbol', None)
                    key = sid, api
                elif api in DATED_APIS:
                    key = sid, api, source_day(row['trade_date'])
                    if api == 'suspend_d':
                        key += (row.get('suspend_type'),)
                elif api == 'namechange':
                    key = sid, api, source_day(row.get('start_date'))
                elif row.get('div_proc') == '实施' and row.get('ex_date'):
                    # Announcement fields are values to compare, never dedup keys.
                    key = sid, api, 'implemented', source_day(row['ex_date'])
                else:
                    # Distinct progress reports remain distinct observations.
                    key = sid, api, canonical(payload)
                ref = {**deepcopy(reference), 'record': deepcopy(row)}
                if key in groups:
                    previous_payload, observation = groups[key]
                    if canonical(previous_payload) != canonical(payload):
                        fields = sorted(k for k in set(previous_payload) | set(payload)
                                        if (k in previous_payload) != (k in payload)
                                        or canonical(previous_payload.get(k)) != canonical(payload.get(k)))
                        error = ResearchBlocked('provider_address_conflict',
                            sid + '/' + api + '同一逻辑观察的字段冲突：' + ', '.join(fields) + '；保留全部原行，未选择版本。')
                        error.address_conflicts = {'security_id': sid, 'api': api, 'differing_fields': fields,
                            'all_source_rows': deepcopy(observation['provider_address_lineage']) + [ref]}
                        raise error
                    if any(r['receipt_id'] == ref['receipt_id'] and r['query_code'] == ref['query_code']
                           for r in observation['provider_address_lineage']):
                        fail('同一原回执包含重复逻辑观察，不能用多地址合并掩盖。')
                    observation['provider_address_lineage'].append(ref)
                else:
                    observation = {**deepcopy(row), 'security_id': sid, 'provider_address_lineage': [ref]}
                    if api in DATED_APIS:
                        observation['market_code'] = self.market_code(sid, source_day(row['trade_date']))
                    groups[key] = payload, observation
                    result[api].append(observation)
        return result
