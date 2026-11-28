"""Real retained state/price components, not an executable qualified account.

Only the state and price modules are exercised. Other execution fields are
scaffolding for RuleBook construction; this does not close the historical
order-rule inventory, 2022 factor exception, or post-delisting settlement.
"""
from collections import defaultdict
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from lqw.data import canonical
from lqw.multiyear_provider import digest
from tests.test_historical_states_real_components import BASE, materials
from tests.market_bundle_fixture import build, put, seal
from tests.test_state_admission import enabled_plan


def components():
    fixture, candidate, raw, sources, calendar = materials()
    sid = candidate['security_id']
    sec = {'security_id': sid, 'vendor_code': '300799.SZ', 'list_date': '2019-10-29',
           'delist_date': '2024-07-29', 'board': 'CHINEXT', 'exchange': 'SZSE'}
    review = BASE / 'evidence/multiyear-research-20261011/review'
    issuer = review / 'issuer-terms-followup-v1'
    chinext = review / 'chinext-rule-followup-v1'
    proofs = {}

    def captured(root, name, expected):
        receipt = json.loads((root / name / 'receipt.json').read_bytes())
        body = root / name / 'body.bin'
        assert receipt['http_code'] == '200'
        assert receipt['body_sha256'] == digest(body.read_bytes()) == expected
        assert receipt['historical_original_publication_time'] is None
        proofs[name] = {'id': name, 'path': body.relative_to(BASE).as_posix(), 'sha256': expected,
                        'url': receipt['requested_url'], 'meaning': 'Reviewed state/price component; no complete account qualification'}
        return name

    ipo_price = captured(issuer, 'szse-zuojiang-ipo-result-20191023', '3293ee6c4ec14602ca2310190625f01cfb535f72c6b5ed4204ac4b71d2ff5ca3')
    ipo_date = captured(issuer, 'cninfo-zuojiang-listing-notice-20191028', '42f4a1f04602d031235571ee8a59c04120005be01b462a7948ea8f0a9a3ece0d')
    warning = captured(issuer, 'szse-zuojiang-risk-warning-20230428', 'e4e3f051b09ae9f68e6f7ae299db48185031a8d7492ae25802faa50781558011')
    general2020 = captured(issuer, 'szse-2020-general-rules-archived', '348218aab3164083e52057f7313d7d9d7e29f3701b464bc3cc030b600fc23215')
    amendment2019 = captured(issuer, 'szse-2019-general-rule-amendment', '25c007cf4f83b881e947474b7f834fca26db4195b83e81f89eef6c79c3090bd9')
    initial = captured(chinext, 'cninfo-szse-2014-first-day-notice', '1aa8288b8e75b64cbb3ccc4ef0c7e472bda01a32cf9f36bed419e54c58b0c956')
    rule2020 = captured(chinext, 'szse-2020-chinext-rules', 'c4ea293e2f1e86c5083fa7b606ceb5cf621885ff539e05bf089a7efd5fa7c20f')
    qa2020 = captured(chinext, 'szse-2020-chinext-launch-qa', 'cba74610a5c582e2ac94f3bb21a04f2e5fa1fa175131b0cd287f9bbfc311b1ae')
    bundle = BASE / 'evidence/multiyear-research-20261011/frozen-inputs-pingan-v2'
    manifest = json.loads((bundle / 'manifest.json').read_bytes())
    for name in ['szse-2013-11-rules.pdf', 'szse-2023-rules.pdf', 'sse-20150701.html', 'hkex-20220428.pdf',
                 'mof-20080919.html', 'sta-20230827.html']:
        proof = deepcopy(next(p for p in manifest['proofs'] if p['id'] == name))
        body = bundle / proof['path']
        assert digest(body.read_bytes()) == proof['sha256']
        proof['path'] = body.relative_to(BASE).as_posix()
        proofs[name] = proof
    old, rule2023 = 'szse-2013-11-rules.pdf', 'szse-2023-rules.pdf'
    ending = 'szse-zuojiang-delisting'
    body = BASE / 'evidence/round2/boundary-public-sources/szse-zuojiang-delisting.pdf'
    assert digest(body.read_bytes()) == 'c98c0306a93ba805bbdc72b480a1dff2afd44bab2aad05462e8e491eb0d00366'
    proofs[ending] = {'id': ending, 'path': body.relative_to(BASE).as_posix(), 'sha256': digest(body.read_bytes()),
                     'meaning': 'Issuer confirms 2024-07-08 entry, 15 sessions, 07-26 final, 07-29 delisting'}
    ending_metadata = json.loads(body.with_suffix('.json').read_bytes())
    proofs[ending]['url'] = ending_metadata.get('url') or ending_metadata.get('requested_url')
    proofs[warning]['state_facts'] = [{'security_id': sid, 'state': 'risk_warning',
        'effective_from': '2023-05-04', 'effective_to_exclusive': None, 'known_at': None}]
    proofs[ending]['state_facts'] = [{'security_id': sid, 'state': 'delisting',
        'effective_from': '2024-07-08', 'effective_to_exclusive': '2024-07-29', 'known_at': None}]
    # These are explicit readings of the cited old clause plus the official
    # 2020 10-to-20 transition, scoped narrowly to the retained issuer history.
    provisions = [
        {'board': 'CHINEXT', 'state': 'normal', 'effective_from': '2019-10-29',
         'effective_to_exclusive': '2020-03-13', 'rate': '.1', 'source_refs': [old, amendment2019, general2020, qa2020]},
        {'board': 'CHINEXT', 'state': 'normal', 'effective_from': '2020-03-13',
         'effective_to_exclusive': '2020-08-24', 'rate': '.1', 'source_refs': [general2020, qa2020]},
        {'board': 'CHINEXT', 'state': 'normal', 'effective_from': '2020-08-24',
         'effective_to_exclusive': '2023-04-10', 'rate': '.2', 'source_refs': [rule2020, qa2020]},
        {'board': 'CHINEXT', 'state': 'normal', 'effective_from': '2023-04-10',
         'effective_to_exclusive': '2024-07-29', 'rate': '.2', 'source_refs': [rule2023]},
        {'board': 'CHINEXT', 'state': 'risk_warning', 'effective_from': '2023-05-04',
         'effective_to_exclusive': '2024-07-08', 'rate': '.2', 'source_refs': [rule2023, warning]},
        {'board': 'CHINEXT', 'state': 'delisting', 'effective_from': '2024-07-08',
         'effective_to_exclusive': '2024-07-29', 'rate': '.2', 'source_refs': [rule2023, ending]}]
    for p in provisions:
        proofs[p['source_refs'][0]].setdefault('price_rule_facts', []).append({k: v for k, v in p.items() if k != 'source_refs'})
    cuts = ['2019-10-29', '2020-03-13', '2020-08-24', '2022-04-29', '2023-04-10', '2023-05-04',
            '2023-08-28', '2024-07-08', '2024-07-29']
    rules, intervals = [], []
    for first, end in zip(cuts, cuts[1:]):
        state = 'normal' if first < '2023-05-04' else 'risk_warning' if first < '2024-07-08' else 'delisting'
        p = next(p for p in provisions if p['state'] == state and p['effective_from'] <= first < p['effective_to_exclusive'])
        rid = 'real-component-' + first
        rule = {'id': rid, 'board': 'CHINEXT', 'state': state, 'effective_from': first,
                'effective_to': (date.fromisoformat(end) - timedelta(days=1)).isoformat(),
                'buy_min': 100, 'buy_step': 100, 'sell_step': 100, 'sell_odd_lot': True, 't_plus': 1,
                'price_tick': '.01', 'stamp_tax_sell': '.001' if first < '2023-08-28' else '.0005',
                'transfer_fee': '.00002' if first < '2022-04-29' else '.00001',
                'source': 'Real state/price component only; fee/quantity scaffolding not an account grant',
                'source_refs': list(dict.fromkeys([*p['source_refs'], 'mof-20080919.html', 'sse-20150701.html',
                    *(['hkex-20220428.pdf'] if first >= '2022-04-29' else []),
                    *(['sta-20230827.html'] if first >= '2023-08-28' else [])])), 'price_limit_contract': 'dated-state-price-limit-v1',
                'price_provision': p, 'known_at': None}
        if first >= '2020-08-24':
            rule['source_refs'] = list(dict.fromkeys([*rule['source_refs'], rule2020]))
            rule.update(max_order_quantity=150000,
                        quantity_limit_basis='conservative_market_order_cap_only_not_actual_order_type',
                        quantity_limit_source_refs=[rule2020])
        else:
            rule['max_order_quantity'] = 1000000
        if state != 'normal':
            rule.update(state_execution_contract='dated-state-admission-v1', buy_admission=state,
                        daily_buy_limit=500000 if state == 'risk_warning' else None,
                        daily_buy_limit_source_refs=[rule2023] if state == 'risk_warning' else [])
        rules.append(rule)
        refs = defaultdict(list)
        for api in ('namechange', 'stock_st'):
            for i, r in enumerate(raw[api]):
                if api == 'namechange':
                    start = r['start_date'][:4] + '-' + r['start_date'][4:6] + '-' + r['start_date'][6:]
                    stop = r['end_date']
                    stop = (date.fromisoformat(stop[:4] + '-' + stop[4:6] + '-' + stop[6:]) + timedelta(days=1)).isoformat() if stop else None
                    used = start < end and (stop is None or first < stop)
                else:
                    current = r['trade_date'][:4] + '-' + r['trade_date'][4:6] + '-' + r['trade_date'][6:]
                    used = first <= current < end
                if used:
                    refs[api].append({'receipt_id': sources[api][0]['id'], 'row_index_zero_based': i,
                                      'record_sha256': digest(canonical(r))})
        intervals.append({'id': 'state-' + first, 'security_id': sid, 'state': state, 'effective_from': first,
            'effective_to_exclusive': end, 'rule_contract_id': rid, 'raw_name_refs': refs['namechange'],
            'raw_st_refs': refs['stock_st'], 'official_refs': [ipo_date] if state == 'normal' else [warning] if state == 'risk_warning' else [ending],
            'known_at': None, 'model_available_at': first + 'T15:00:00+08:00'})
    ipo_policy = {'kind': 'issue_price_first_session', 'sessions': 1, 'event_effective_from': '2014-06-13',
                  'event_effective_to_exclusive': '2020-08-24', 'source_refs': [initial],
                  'up_rate': '.44', 'down_rate': '.36', 'opening_up_rate': '.2', 'opening_down_rate': '.2'}
    delist_policy = {'kind': 'unrestricted_initial_sessions', 'sessions': 1, 'event_effective_from': '2023-04-10',
                     'event_effective_to_exclusive': None, 'source_refs': [rule2023]}
    events = []
    for kind, current, policy, refs in [('ipo', '2019-10-29', ipo_policy, [ipo_date, ipo_price]),
                                       ('delisting_entry', '2024-07-08', delist_policy, [ending])]:
        fact = {'security_id': sid, 'kind': kind, 'date': current, 'known_at': None}
        proofs[refs[0]]['price_event_facts'] = [fact]
        if kind == 'ipo':
            proofs[ipo_price]['price_event_facts'] = [{'security_id': sid, 'kind': kind, 'issue_price': '21.48', 'known_at': None}]
        proofs[policy['source_refs'][0]]['initial_price_rule_facts'] = [
            {'event_kind': kind, 'board': 'CHINEXT', **{k: v for k, v in policy.items() if k != 'source_refs'}}]
        events.append({'id': 'real-' + kind, 'security_id': sid, 'kind': kind, 'date': current,
                       'listing_interval_start': sec['list_date'], 'session_policy': policy, 'official_refs': refs,
                       'known_at': None, 'model_available_at': current + 'T15:00:00+08:00',
                       **({'issue_price': '21.48'} if kind == 'ipo' else {})})
    return {'security': sec, 'rules': rules, 'states': {'schema_version': 'explicit-state-intervals-v1', 'intervals': intervals},
            'events': {'schema_version': 'dated-state-price-limit-v1', 'events': events}, 'proofs': list(proofs.values()),
            'raw': raw, 'sources': sources, 'calendar': calendar,
            'active_days': [d for d in calendar if sec['list_date'] <= d < sec['delist_date']],
            'qualification_granted': False, 'account_runs': 0}


def build_real_candidate(root):
    """Assemble real retained records without inventing a master HTTP receipt."""
    from lqw.intraday_halts import POLICY
    c = components()
    root.mkdir(parents=True, exist_ok=False)
    sid = c['security']['security_id']
    with TemporaryDirectory(prefix='state-plan-template-') as temporary:
        template = build(Path(temporary) / 'template')
        plan = json.loads((template / 'plan.json').read_bytes())
    plan.pop('market_partition_policy')
    enabled_plan(plan)
    plan.update(id='real-zuojiang-state-price-candidate-v1', intraday_halt_policy=POLICY)
    plan['dates'].update(raw_start='2019-10-28', raw_end='2024-07-26',
                         evaluation_start='2019-10-29', evaluation_end='2024-07-26')
    plan['selection'].update(security_ids=[sid], vendor_codes=['300799.SZ'], scope_kind='real_frozen_state_price_candidate_not_qualified')
    plan['strategy'].update(weights={sid: '.95'}, priority=[sid])
    plan['benchmarks'][0]['base_date'] = '2019-10-28'
    plan['execution_assumptions'] = {'scope': 'real_source_candidate_compilation_only_no_account_run_no_qualification',
        'original_publication_time': 'not_proven', 'unresolved': ['2022_factor_exception', 'post_delisting_settlement',
        'full_historical_order_rule_inventory_not_exhausted']}
    sec = {**c['security'], 'interval_status': 'reviewed', 'name': '左江科技',
           'source_refs': ['cninfo-zuojiang-listing-notice-20191028', 'szse-zuojiang-delisting']}
    for name, value in [('plan.json', plan), ('identities.json', [sec]), ('rules.json', c['rules']),
                        ('states.json', c['states']), ('price-events.json', c['events'])]:
        put(root / name, value)
    manifest = {'schema_version': 'lqw-multiyear-inputs-v1', 'plan_file': 'plan.json', 'identities_file': 'identities.json',
                'rules_file': 'rules.json', 'state_intervals_file': 'states.json', 'price_rule_events_file': 'price-events.json',
                'primary': [], 'secondary': [], 'proofs': [], 'legacy_primary': []}
    # Current provider master exists only in a frozen, validated old collection.
    # Copy it intact, retaining its narrower evidence type; never synthesize new
    # HTTP bytes or pretend the old field table is an original network response.
    collection_id = '72ceb00fcf2ee00835583a4bd8552874337e90b6876cbdab09715e6cebe28df5'
    collection = BASE / 'workspaces/round2-real-data/collections' / collection_id
    target = root / 'legacy-master/collections' / collection_id
    shutil.copytree(collection, target)
    manifest['legacy_primary'].append({'workspace': 'legacy-master', 'collection_id': collection_id, 'tables': ['stock_basic']})
    primary_files = {item['path'] for values in c['sources'].values() for item in values}
    market_root = BASE / 'evidence/multiyear-research-20261011'
    primary_files.update((p.relative_to(BASE).as_posix() for p in (
        market_root / 'primary/e82d5bc960a964fb495a2eca6c42b88fd6fe787be7bfda78ffecc5e0f62d51ad.json',
        market_root / 'primary/fb273345edcfea87553ec3e4e7e82fda2ca36e6f71808f82928fca9e58a1e5aa.json')))
    for filename in sorted(primary_files):
        source = BASE / filename
        receipt = json.loads(source.read_bytes())
        destination = root / 'primary' / source.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        body = source.parent / receipt['body_path']
        body_destination = root / 'primary' / receipt['body_path']
        body_destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(body, body_destination)
        manifest['primary'].append({'path': destination.relative_to(root).as_posix(), 'body_root': 'primary'})
    for proof in c['proofs']:
        original = BASE / proof['path']
        filename = 'proofs/' + proof['id'] + '.bin'
        destination = root / filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, destination)
        manifest['proofs'].append({**proof, 'path': filename})
    manifest['files'] = [{'path': p.relative_to(root).as_posix(), 'bytes': p.stat().st_size,
                           'sha256': digest(p.read_bytes())} for p in sorted(root.rglob('*')) if p.is_file()]
    manifest['id'] = digest(canonical(manifest))
    put(root / 'manifest.json', manifest)
    return root
