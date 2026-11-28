"""Entirely synthetic source bundle for conversion compiler/account boundaries."""
from copy import deepcopy
import json
from lqw.conversion_claim import VERSION as CLAIM_VERSION, ROLE, VALUATION
from lqw.share_exchange_inputs import VERSION, sha
from lqw.identity_scope import VERSION as SCOPE_VERSION
from tests.market_bundle_fixture import build, receipt, seal, put, SID, CODE, OTHER, DAYS
from tests.test_share_exchange_inputs import TARGET, stage, mapped, binding
from lqw.corporate_actions import RESEARCH_VERSION

TARGET_CODE = '000002.SZ'


def bundle(root, *, claim=True):
    build(root)
    manifest = json.loads((root / 'manifest.json').read_bytes())
    plan = json.loads((root / 'plan.json').read_bytes())
    identities = json.loads((root / 'identities.json').read_bytes())
    identities[0]['delist_date'] = DAYS[3]
    identities.append({**identities[0], 'security_id': TARGET, 'vendor_code': TARGET_CODE,
                       'name': '合成乙', 'delist_date': None})
    plan.update(identity_scope_contract=SCOPE_VERSION, share_exchange_contract=VERSION)
    plan['selection'].update(security_ids=[SID, TARGET], vendor_codes=[CODE, TARGET_CODE],
        strategy_security_ids=[SID], supporting_security_ids=[TARGET],
        supporting_holdings_policy='existing_strategy_rebalance_may_liquidate_no_new_buy')
    plan['account'].update(initial_cash='10000', max_participation='1')
    plan['initial_state']['cash'] = '10000'
    event = {'schema_version': RESEARCH_VERSION, 'id': 'synthetic-conversion', 'kind': 'share_exchange',
        'security_id': SID, 'conversion_election': 'decline_cash_option_share_conversion_only', 'stages': {'registration': stage('registration', DAYS[2]),
            'entitlement': stage('entitlement', DAYS[3], {'target_security_id': TARGET,
                'shares_per_old_share': '1', 'cash_per_old_share': '0', 'reference_price': '10'}),
            'share_listing': stage('share_listing', DAYS[4])}}
    entry = mapped(event)
    if claim:
        metadata = {'schema_version': CLAIM_VERSION, 'date_role': ROLE, 'recognition_date': DAYS[3],
            'actual_registration_date': None, 'registration_completed_by': DAYS[3],
            'completion_date_role': 'confirmation_received_upper_bound', 'completion_publication_date': DAYS[3],
            'valuation': {'method': VALUATION, 'initial_price_date': DAYS[2], 'initial_price': '10'}}
        event['transition_claim'] = metadata
        entry['field_evidence']['entitlement'].pop('terms.reference_price')
        entry['field_evidence']['transition_claim'] = {key: binding(metadata[key])
            for key in ('registration_completed_by', 'completion_publication_date')}
        plan.update(share_exchange_claim_contract=CLAIM_VERSION,
            share_exchange_transition_claims={event['id']: deepcopy(metadata)})
    manifest['reviewed_share_exchanges'] = [entry]
    plan['share_exchange_events_sha256'] = sha([entry])
    plan['share_exchange_event_sha256'] = {event['id']: sha(event)}
    plan['share_exchange_cash_elections'] = {event['id']: event['conversion_election']}
    original = manifest['primary']; manifest['primary'] = []
    for item in original:
        doc = json.loads((root / item['path']).read_bytes())
        api, params = doc['call']['api'], doc['call']['params']
        rows = deepcopy(doc['result']['rows'])
        for row in rows:
            if row.get('ts_code') == OTHER: row['ts_code'] = TARGET_CODE
        if api in ('daily', 'adj_factor', 'stk_limit'):
            rows = [r for r in rows if r['ts_code'] != CODE or r['trade_date'] < DAYS[3].replace('-', '')]
        if api == 'stock_basic':
            rows[0].update(list_status='D', delist_date=DAYS[3].replace('-', ''))
        manifest['primary'].append(receipt(root, api, params, rows,
            limit=doc['call']['limit'], market=item.get('row_selection') is not None))
        if api in ('stock_basic', 'namechange', 'dividend'):
            target_rows = deepcopy(rows)
            for row in target_rows:
                row['ts_code'] = TARGET_CODE
                if api == 'stock_basic': row.update(symbol=TARGET_CODE[:6], name='合成乙', list_status='L', delist_date=None)
                if api == 'namechange': row['name'] = '合成乙'
            manifest['primary'].append(receipt(root, api, {'ts_code': TARGET_CODE}, target_rows,
                limit=doc['call']['limit']))
    put(root / 'plan.json', plan); put(root / 'identities.json', identities)
    seal(root, manifest)
    return root
