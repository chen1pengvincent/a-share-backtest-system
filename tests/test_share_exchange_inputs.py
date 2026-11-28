"""Source-binding and scope fixtures are synthetic, never issuer qualification."""
from copy import deepcopy
import json

import pytest

from lqw.contracts import ResearchBlocked
from lqw.corporate_actions import RESEARCH_VERSION, terms_hash
from lqw.identity_scope import strategy_identities, validate_supporting_events, VERSION as SCOPE_VERSION
from lqw.share_exchange_inputs import compile_share_exchanges, sha, VERSION
from tests.market_bundle_fixture import build, seal, SID, DAYS

TARGET = 'SYNTHETIC_SUCCESSOR_B'


def stage(phase, day, terms=None):
    terms = terms or {}
    return {'date': day, 'known_at': None, 'publication_date_evidence': DAYS[0],
            'model_available_at': day + ('T15:00:00+08:00' if phase == 'registration' else 'T09:30:00+08:00'),
            'source_refs': ['synthetic_rule'], 'terms': terms, 'terms_sha256': terms_hash(terms)}


def binding(value):
    return {'value': value, 'source_refs': ['synthetic_rule'],
            'locator': 'Synthetic test mapping only; not real issuer document evidence'}


def entry():
    event = {'schema_version': RESEARCH_VERSION, 'id': 'synthetic-share-exchange', 'kind': 'share_exchange',
             'security_id': SID, 'conversion_election': 'mandatory_conversion_without_cash_option', 'stages': {
                 'registration': stage('registration', DAYS[1]),
                 'entitlement': stage('entitlement', DAYS[2], {'target_security_id': TARGET,
                     'shares_per_old_share': '2', 'cash_per_old_share': '0', 'reference_price': '5'}),
                 'share_listing': stage('share_listing', DAYS[3])}}
    return mapped(event)


def mapped(event):
    evidence = {'security_id': binding(event['security_id']), 'conversion_election': binding(event['conversion_election'])}
    for phase, part in event['stages'].items():
        evidence[phase] = {'date': binding(part['date']), **{'terms.' + k: binding(v) for k, v in part['terms'].items()}}
        for key in ('known_at', 'publication_date_evidence'):
            if part[key] is not None: evidence[phase][key] = binding(part[key])
    return {'event': event, 'fractional_allocation_policy': 'integral_or_block', 'field_evidence': evidence}


def inputs(tmp_path):
    root = build(tmp_path / 'input')
    manifest = json.loads((root / 'manifest.json').read_bytes())
    plan = json.loads((root / 'plan.json').read_bytes())
    plan.update(identity_scope_contract=SCOPE_VERSION, share_exchange_contract=VERSION)
    plan['selection'].update(security_ids=[SID, TARGET], strategy_security_ids=[SID], supporting_security_ids=[TARGET],
                            supporting_holdings_policy='existing_strategy_rebalance_may_liquidate_no_new_buy')
    identities = json.loads((root / 'identities.json').read_bytes())
    identities.append({**identities[0], 'security_id': TARGET, 'vendor_code': '000002.SZ'})
    manifest['reviewed_share_exchanges'] = [entry()]
    plan['share_exchange_events_sha256'] = sha(manifest['reviewed_share_exchanges'])
    plan['share_exchange_event_sha256'] = {item['event']['id']: sha(item['event']) for item in manifest['reviewed_share_exchanges']}
    plan['share_exchange_cash_elections'] = {item['event']['id']: item['event']['conversion_election'] for item in manifest['reviewed_share_exchanges']}
    return root, manifest, plan, identities, DAYS


def refresh(args):
    args[2]['share_exchange_events_sha256'] = sha(args[1]['reviewed_share_exchanges'])
    args[2]['share_exchange_event_sha256'] = {item['event']['id']: sha(item['event']) for item in args[1]['reviewed_share_exchanges']}
    args[2]['share_exchange_cash_elections'] = {item['event']['id']: item['event']['conversion_election'] for item in args[1]['reviewed_share_exchanges']}


def test_all_dates_and_terms_bound_and_target_not_strategy_member(tmp_path):
    args = inputs(tmp_path)
    before = deepcopy(args[1:4])
    events, checks = compile_share_exchanges(*args)
    assert events[0] == args[1]['reviewed_share_exchanges'][0]['event']
    assert strategy_identities(args[2]) == {SID}
    assert events[0]['stages']['entitlement']['terms']['target_security_id'] == TARGET
    assert all(part['known_at'] is None for part in events[0]['stages'].values())
    assert checks[0]['status'].endswith('not_semantic_certification')
    assert args[1:4] == before


@pytest.mark.parametrize('field', ['reference_price', 'cash_per_old_share', 'shares_per_old_share', 'target_security_id'])
def test_ratio_or_identity_alone_is_not_a_complete_conversion(tmp_path, field):
    args = inputs(tmp_path)
    part = args[1]['reviewed_share_exchanges'][0]['event']['stages']['entitlement']
    part['terms'].pop(field); part['terms_sha256'] = terms_hash(part['terms'])
    refresh(args)
    with pytest.raises(ResearchBlocked): compile_share_exchanges(*args)


@pytest.mark.parametrize('mutation', [
    lambda e: e['field_evidence']['entitlement'].pop('terms.cash_per_old_share'),
    lambda e: e['field_evidence']['entitlement']['terms.reference_price'].update(value='6'),
    lambda e: e['field_evidence']['entitlement']['terms.reference_price'].update(source_refs=['unknown']),
    lambda e: e['field_evidence']['entitlement']['terms.reference_price'].update(locator=''),
    lambda e: e.update(fractional_allocation_policy='floor_all_fractional_shares'),
    lambda e: e['field_evidence'].pop('share_listing'),
])
def test_missing_or_changed_field_evidence_blocks(tmp_path, mutation):
    args = inputs(tmp_path); mutation(args[1]['reviewed_share_exchanges'][0]); refresh(args)
    with pytest.raises(ResearchBlocked): compile_share_exchanges(*args)


def test_boolean_and_numeric_field_binding_are_never_equal(tmp_path):
    args = inputs(tmp_path)
    e = args[1]['reviewed_share_exchanges'][0]
    e['event']['stages']['entitlement']['terms']['cash_per_old_share'] = 0
    e['event']['stages']['entitlement']['terms_sha256'] = terms_hash(e['event']['stages']['entitlement']['terms'])
    e['field_evidence']['entitlement']['terms.cash_per_old_share']['value'] = False
    refresh(args)
    with pytest.raises(ResearchBlocked): compile_share_exchanges(*args)


def test_same_identity_alias_is_not_share_exchange(tmp_path):
    args = inputs(tmp_path)
    part = args[1]['reviewed_share_exchanges'][0]['event']['stages']['entitlement']
    part['terms']['target_security_id'] = SID; part['terms_sha256'] = terms_hash(part['terms'])
    refresh(args)
    with pytest.raises(ResearchBlocked): compile_share_exchanges(*args)


def test_source_original_mutation_and_plan_hash_mismatch_block(tmp_path):
    args = inputs(tmp_path)
    args[2]['share_exchange_events_sha256'] = '0' * 64
    with pytest.raises(ResearchBlocked): compile_share_exchanges(*args)
    refresh(args)
    (args[0] / 'proof.txt').write_text('Changed original')
    with pytest.raises(ResearchBlocked): compile_share_exchanges(*args)


@pytest.mark.parametrize('mutation', [
    lambda p: p.pop('identity_scope_contract'),
    lambda p: p['selection'].update(supporting_security_ids=[TARGET, TARGET]),
    lambda p: p['selection'].update(strategy_security_ids=[SID, TARGET]),
    lambda p: p['selection'].update(security_ids=[SID]),
    lambda p: p['selection'].update(supporting_holdings_policy='silently_add_to_strategy'),
])
def test_supporting_identity_cannot_silently_enter_strategy_or_disappear(tmp_path, mutation):
    args = inputs(tmp_path); mutation(args[2])
    with pytest.raises(ResearchBlocked): strategy_identities(args[2])


def test_orphan_cycle_and_double_conversion_are_rejected(tmp_path):
    args = inputs(tmp_path)
    event = args[1]['reviewed_share_exchanges'][0]['event']
    with pytest.raises(ResearchBlocked): validate_supporting_events(args[2], [])
    with pytest.raises(ResearchBlocked): validate_supporting_events(args[2], [event, deepcopy(event)])
    back = deepcopy(event); back['security_id'] = TARGET
    back['stages']['entitlement']['terms']['target_security_id'] = SID
    with pytest.raises(ResearchBlocked): validate_supporting_events(args[2], [event, back])


def test_future_target_listing_must_match_its_own_identity_interval(tmp_path):
    args = inputs(tmp_path)
    args[3][1]['list_date'] = DAYS[-1]
    with pytest.raises(ResearchBlocked): compile_share_exchanges(*args)


def test_unregistered_legacy_mode_returns_no_actions(tmp_path):
    args = inputs(tmp_path)
    args[1].pop('reviewed_share_exchanges')
    args[2].pop('identity_scope_contract'); args[2].pop('share_exchange_contract')
    args[2].pop('share_exchange_events_sha256')
    args[2].pop('share_exchange_event_sha256'); args[2].pop('share_exchange_cash_elections')
    for key in ('strategy_security_ids', 'supporting_security_ids', 'supporting_holdings_policy'):
        args[2]['selection'].pop(key)
    assert compile_share_exchanges(*args) == ([], [])
