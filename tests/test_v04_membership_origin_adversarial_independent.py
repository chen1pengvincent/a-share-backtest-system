"""Only runtime archive validation may attach retrospective membership purpose."""
from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.v04_inputs import Dataset, input_manifest
from lqw.v04_scope import bind_archived_membership, membership_bound, membership_origin_proof
from lqw import v04_execution as execution
from test_v04_scope_archive import fixture

ACQUIRED = '2026-10-24T08:00:00+08:00'


def inputs(root, *, claim=False):
    raw, registered, original = fixture(root)
    if not claim: raw.pop('full_shsz_membership_evidence')
    official = raw['source_manifest'][0]; identity = official['id']
    official.update(acquired_at=ACQUIRED, validated_at=ACQUIRED, publication_time_status='unknown',
        availability_evidence={'kind': 'observed_original_upload', 'source_ref': identity,
            'available_no_later_than': ACQUIRED})
    provider = {'id': 'f' * 64, 'body_sha256': 'f' * 64, 'acquired_at': ACQUIRED,
        'validated_at': ACQUIRED, 'publication_time_status': 'unknown',
        'availability_evidence': {'kind': 'observed_provider_response', 'source_ref': 'f' * 64,
            'available_no_later_than': ACQUIRED}}
    raw['source_manifest'].append(provider)
    raw['field_source_refs_contract'] = 'v04-latest-field-origins-1'
    for row in raw['bars']:
        row.pop('rule_evidence', None)
        row['source_ref'] = provider['id']
        row['field_source_refs'] = {field: [provider['id']] for field in ('open', 'high', 'low', 'close',
            'volume', 'amount', 'adj_factor', 'circ_mv', 'st', 'suspended', 'delisting', 'limit_up', 'limit_down')
            if row.get(field) is not None}
    return raw, registered, original


def official_source(manifest):
    return next(source for source in manifest['sources'] if source.get('fields') == ['historical_membership'])


@pytest.mark.parametrize('claim', [False, True])
def test_valid_archived_membership_supports_only_explicit_scope_and_preserves_actual_time(tmp_path, claim):
    raw, registered, _ = inputs(tmp_path, claim=claim); data = Dataset(raw); day = data.calendar[2]
    assert bind_archived_membership(data, tmp_path, registered) is claim
    assert membership_bound(data) is claim
    proof = membership_origin_proof(data, day); assert proof and proof['contemporaneous_capture'] is False
    manifest = input_manifest(data.context(day)); source = official_source(manifest)
    assert source['membership_reconstruction']['qualification_sha256'] == raw['conversion_support_manifest'][0]['sha256']
    assert source['membership_reconstruction']['source_ref'] == source['id']
    assert source['acquired_at'] == ACQUIRED and source.get('published_at') is None
    assert execution._input_contract(manifest, day, 'historical_replay') is True


@pytest.mark.parametrize('attack', ['unbound_json_label', 'changed_original', 'unregistered_review', 'changed_membership'])
def test_labels_or_broken_archive_cannot_attach_membership_availability(tmp_path, attack):
    raw, registered, original = inputs(tmp_path)
    fake = {'kind': 'archived_membership_reconstruction', 'qualification_sha256': '0' * 64,
        'source_ref': raw['source_manifest'][0]['id'], 'start_date': '2026-01-01', 'end_date': '2026-12-31',
        'contemporaneous_capture': False}
    raw['source_manifest'][0]['membership_reconstruction'] = fake
    raw['_verified_membership_origins'] = {'proof': fake}
    data = Dataset(raw); day = data.calendar[2]
    if attack == 'changed_original': original.write_bytes(b'changed independent original')
    if attack == 'unregistered_review': registered.pop(raw['conversion_support_manifest'][0]['path'])
    if attack != 'unbound_json_label': bind_archived_membership(data, tmp_path, registered)
    if attack == 'changed_membership': data.securities['A']['membership_intervals'][0]['status'] = 'excluded'
    assert membership_origin_proof(data, day) is None
    manifest = input_manifest(data.context(day)); source = official_source(manifest)
    assert 'membership_reconstruction' not in source
    with pytest.raises(ResearchBlocked): execution._input_contract(manifest, day, 'historical_replay')


def test_membership_proof_never_extends_past_inclusive_review_end(tmp_path):
    raw, registered, _ = inputs(tmp_path); data = Dataset(raw)
    bind_archived_membership(data, tmp_path, registered)
    assert membership_origin_proof(data, '2026-12-31') is not None
    assert membership_origin_proof(data, '2027-01-01') is None
    manifest = input_manifest(data.context(data.calendar[2]))
    source = official_source(manifest)
    assert execution._historical_original_purposes(source, '2027-01-01', set()) is False
    # After actual acquisition, normal availability can legitimately pass even
    # though retrospective membership purpose has expired. A date before both
    # the review and acquisition has neither route and must remain rejected.
    with pytest.raises(ResearchBlocked): execution._input_contract(manifest, '2025-12-31', 'historical_replay')


@pytest.mark.parametrize('attack', ['mixed_close', 'mixed_rule_missing_rule_proof', 'mixed_membership_missing_member_proof'])
def test_each_mixed_original_purpose_needs_its_own_bound_proof(tmp_path, attack):
    raw, registered, _ = inputs(tmp_path); data = Dataset(raw); day = data.calendar[2]
    bind_archived_membership(data, tmp_path, registered)
    manifest = input_manifest(data.context(day)); source = official_source(manifest)
    if attack == 'mixed_close': source['fields'].append('close')
    else:
        source['fields'].append('execution_rule')
        if attack == 'mixed_membership_missing_member_proof':
            source.pop('membership_reconstruction')
            manifest['sources'].append({'id': source['id'], 'role': 'execution_rule',
                'purpose': 'historical_reconstruction', 'acquired_at': ACQUIRED, 'validated_at': ACQUIRED,
                'historical_availability': {'kind': 'official_rule_date_reconstruction',
                    'announced_no_later_than_date': '2025-12-31', 'contemporaneous_capture': False}})
    with pytest.raises(ResearchBlocked): execution._input_contract(manifest, day, 'historical_replay')


def test_combined_original_with_both_purposes_preserves_both_proofs(tmp_path):
    raw, registered, _ = inputs(tmp_path); data = Dataset(raw); day = data.calendar[2]
    bind_archived_membership(data, tmp_path, registered)
    manifest = input_manifest(data.context(day)); source = official_source(manifest)
    source['fields'] += ['execution_rule', 'next_session']
    manifest['sources'].append({'id': source['id'], 'role': 'execution_rule',
        'purpose': 'historical_reconstruction', 'acquired_at': ACQUIRED, 'validated_at': ACQUIRED,
        'historical_availability': {'kind': 'official_rule_date_reconstruction',
            'announced_no_later_than_date': '2025-12-31', 'contemporaneous_capture': False}})
    original = deepcopy(manifest)
    assert execution._input_contract(manifest, day, 'historical_replay') is True
    assert manifest == original and not membership_bound(data)
