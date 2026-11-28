"""Whole wire-byte synthetic state compiler fixture; no real-market claim."""
from copy import deepcopy
import json

from lqw.data import canonical
from lqw.multiyear_provider import digest
from tests.market_bundle_fixture import build, receipt, seal, put, SID, CODE, DAYS, LIMITS
from tests.test_state_admission import enabled_plan, execution_rule


def read(root, name):
    return json.loads((root / name).read_bytes())


def replace_rows(root, manifest, api, params, rows):
    old = next(x for x in manifest['primary'] if (lambda r: r['call']['api'] == api and r['call']['params'] == params)(read(root, x['path'])))
    value = read(root, old['path'])
    new = receipt(root, api, params, rows, limit=value['call']['limit'], market='row_selection' in old)
    assert old['path'] == new['path']


def raw_refs(root, manifest, api, predicate=lambda r: True):
    result = []
    for item in manifest['primary']:
        value = read(root, item['path'])
        if value['call']['api'] == api:
            result.extend({'receipt_id': value['id'], 'row_index_zero_based': i, 'record_sha256': digest(canonical(row))}
                          for i, row in enumerate(value['result']['rows']) if predicate(row))
    return result


def build_states(root, *, split_delisting=False, ipo_kind='ordinary_from_first_session'):
    build(root)
    manifest, plan, old_rules = read(root, 'manifest.json'), read(root, 'plan.json'), read(root, 'rules.json')
    enabled_plan(plan)
    put(root / 'plan.json', plan)
    names = [
        {'ts_code': CODE, 'name': '合成甲', 'start_date': '20200106', 'end_date': '20200107', 'ann_date': '20200106', 'change_reason': '合成'},
        {'ts_code': CODE, 'name': '*ST合成', 'start_date': '20200108', 'end_date': '20200108', 'ann_date': '20200107', 'change_reason': '*ST'},
        {'ts_code': CODE, 'name': '合成退', 'start_date': '20200109', 'end_date': None, 'ann_date': '20200108', 'change_reason': '退市整理期'}]
    replace_rows(root, manifest, 'namechange', {'ts_code': CODE}, names)
    replace_rows(root, manifest, 'stock_st', {'trade_date': '20200108'},
                 [{'ts_code': CODE, 'trade_date': '20200108', 'name': '*ST合成', 'type': 'ST', 'type_name': '风险警示板'}])
    for i in (2, 3, 4):
        up, down = [(10.5, 9.5), (999999.999, .01), (12, 8)][i - 2]
        replace_rows(root, manifest, 'stk_limit', {'trade_date': DAYS[i].replace('-', '')},
                     [{'ts_code': CODE, 'trade_date': DAYS[i].replace('-', ''), 'pre_close': 10, 'up_limit': up, 'down_limit': down}])
    spans = [('normal', DAYS[0], DAYS[2], '.1'), ('risk_warning', DAYS[2], DAYS[3], '.05'), ('delisting', DAYS[3], '2020-01-11', '.2')]
    if split_delisting:
        spans[-1:] = [('delisting', DAYS[3], DAYS[4], '.2'), ('delisting', DAYS[4], '2020-01-11', '.2')]
    proof, rules, intervals = manifest['proofs'][0], [], []
    proof.update(state_facts=[], price_rule_facts=[], initial_price_rule_facts=[], price_event_facts=[])
    for i, (state, first, end, rate) in enumerate(spans):
        base = deepcopy(old_rules[0])
        base.pop('normal_price_limit_rate'); base.pop('initial_unrestricted_sessions')
        if state != 'normal':
            base = execution_rule(base, state, cap=500000 if state == 'risk_warning' else None)
        base.update(id='synthetic-state-' + str(i), state=state, effective_from=first,
                    effective_to=DAYS[DAYS.index(end)-1] if end in DAYS else DAYS[-1],
                    price_limit_contract='dated-state-price-limit-v1')
        provision = {'board': 'SZ_MAIN', 'state': state, 'effective_from': first,
                     'effective_to_exclusive': end, 'rate': rate}
        proof['price_rule_facts'].append(provision)
        base['price_provision'] = {**provision, 'source_refs': ['synthetic_rule']}
        rules.append(base)
        proof['state_facts'].append({'security_id': SID, 'state': state, 'effective_from': first,
                                     'effective_to_exclusive': end, 'known_at': None})
        indices = 0 if state == 'normal' else 1 if state == 'risk_warning' else 2
        name_ref = raw_refs(root, manifest, 'namechange')[indices]
        intervals.append({'id': 'state-' + str(i), 'security_id': SID, 'state': state,
            'effective_from': first, 'effective_to_exclusive': end, 'rule_contract_id': base['id'],
            'raw_name_refs': [name_ref], 'raw_st_refs': raw_refs(root, manifest, 'stock_st') if state == 'risk_warning' else [],
            'official_refs': ['synthetic_rule'], 'known_at': None, 'model_available_at': first + 'T15:00:00+08:00'})
    events = []
    for kind, current, pkind, count in [('ipo', DAYS[0], ipo_kind, 1 if ipo_kind != 'ordinary_from_first_session' else 0),
                                         ('delisting_entry', DAYS[3], 'unrestricted_initial_sessions', 1)]:
        policy = {'kind': pkind, 'sessions': count, 'event_effective_from': '2019-01-01',
                  'event_effective_to_exclusive': None, 'source_refs': ['synthetic_rule']}
        event = {'id': 'synthetic-' + kind, 'security_id': SID, 'kind': kind, 'date': current,
                 'listing_interval_start': DAYS[0], 'session_policy': policy, 'official_refs': ['synthetic_rule'],
                 'known_at': None, 'model_available_at': current + 'T15:00:00+08:00'}
        fact = {'security_id': SID, 'kind': kind, 'date': current, 'known_at': None}
        if pkind == 'issue_price_first_session':
            policy.update(up_rate='.44', down_rate='.36', opening_up_rate='.2', opening_down_rate='.2')
            event['issue_price'] = fact['issue_price'] = '10'
            replace_rows(root, manifest, 'stk_limit', {'trade_date': '20200106'},
                [{'ts_code': CODE, 'trade_date': '20200106', 'pre_close': 10, 'up_limit': 14.4, 'down_limit': 6.4}])
        proof['initial_price_rule_facts'].append({'event_kind': kind, 'board': 'SZ_MAIN', **{k:v for k,v in policy.items() if k != 'source_refs'}})
        proof['price_event_facts'].append(fact)
        events.append(event)
    put(root / 'rules.json', rules)
    put(root / 'states.json', {'schema_version': 'explicit-state-intervals-v1', 'intervals': intervals})
    put(root / 'price-events.json', {'schema_version': 'dated-state-price-limit-v1', 'events': events})
    manifest.update(state_intervals_file='states.json', price_rule_events_file='price-events.json')
    seal(root, manifest)
    return root
