"""An uploaded rule original cannot confer availability on unrelated fields."""
from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw import v04_execution as execution
from test_v04_latest_observation import inputs, DAY, ACQUIRED


def manifest_with_rule_original():
    manifest, _ = inputs()
    identity = 'a' * 64
    uploaded = {'id': identity, 'role': 'market_field_original',
        'fields': ['execution_rule', 'next_session'], 'publication_time_status': 'unknown',
        'acquired_at': ACQUIRED, 'validated_at': ACQUIRED,
        'availability_evidence': {'kind': 'observed_original_upload',
            'available_no_later_than': ACQUIRED, 'source_ref': identity}}
    rule = {'id': identity, 'role': 'execution_rule', 'purpose': 'historical_reconstruction',
        'known_at': None, 'acquired_at': ACQUIRED, 'validated_at': ACQUIRED,
        'historical_availability': {'kind': 'official_rule_date_reconstruction',
            'announced_no_later_than_date': '2025-05-30', 'contemporaneous_capture': False}}
    manifest['sources'].extend([uploaded, rule])
    return manifest, uploaded, rule


def test_exact_rule_only_original_retains_actual_upload_time_without_duplicate_rejection():
    manifest, uploaded, rule = manifest_with_rule_original(); before = deepcopy(manifest)
    assert execution._input_contract(manifest, DAY, 'historical_replay') is True
    assert manifest == before
    assert uploaded['acquired_at'] == ACQUIRED and uploaded.get('published_at') is None
    assert rule['historical_availability']['contemporaneous_capture'] is False


@pytest.mark.parametrize('attack', ['mixed_close_field', 'no_fields', 'empty_fields', 'string_fields',
    'missing_companion', 'other_original_identity', 'future_actual_publication', 'unknown_origin',
    'market_bar_role', 'same_day_announcement', 'future_announcement', 'false_contemporaneous_claim'])
def test_rule_upload_exception_requires_exact_purpose_and_cannot_authorize_market_data(attack):
    manifest, uploaded, rule = manifest_with_rule_original()
    if attack == 'mixed_close_field': uploaded['fields'].append('close')
    elif attack == 'no_fields': uploaded.pop('fields')
    elif attack == 'empty_fields': uploaded['fields'] = []
    elif attack == 'string_fields': uploaded['fields'] = 'execution_rule'
    elif attack == 'missing_companion': manifest['sources'].remove(rule)
    elif attack == 'other_original_identity': rule['id'] = 'b' * 64
    elif attack == 'future_actual_publication': uploaded['published_at'] = '2025-06-03T08:00:00+08:00'
    elif attack == 'unknown_origin': uploaded['origin_status'] = 'missing_or_unverified_source'
    elif attack == 'market_bar_role': uploaded['role'] = 'market_bar'
    elif attack == 'same_day_announcement': rule['historical_availability']['announced_no_later_than_date'] = DAY
    elif attack == 'future_announcement': rule['historical_availability']['announced_no_later_than_date'] = '2025-06-03'
    elif attack == 'false_contemporaneous_claim': rule['historical_availability']['contemporaneous_capture'] = True
    with pytest.raises(ResearchBlocked): execution._input_contract(manifest, DAY, 'historical_replay')


def test_rule_original_does_not_bypass_live_recorded_input_contract():
    manifest, _, _ = manifest_with_rule_original()
    manifest['evidence_type'] = 'recorded'; manifest['evidence_kind'] = 'recorded'
    with pytest.raises(ResearchBlocked): execution._input_contract(manifest, DAY, 'live')


@pytest.mark.parametrize('identity', [[], {}, ['a' * 64], True, 23, None])
def test_malformed_rule_identity_is_blocked_before_building_hash_set(identity):
    manifest, _, rule = manifest_with_rule_original()
    rule['id'] = identity
    before = deepcopy(manifest)
    with pytest.raises(ResearchBlocked) as blocked:
        execution._input_contract(manifest, DAY, 'historical_replay')
    assert blocked.value.code == 'v04_identity'
    assert manifest == before
