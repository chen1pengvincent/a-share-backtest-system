"""Independent archive binding and complete rule identity counterexamples."""
from copy import deepcopy
from pathlib import Path
import hashlib
import json

import pytest

from lqw import v04_service as service
from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw.v04_scope import bind_archived_membership, membership_bound
from lqw.v04_research import scope_membership_proven
from test_v04_scope_archive import fixture


@pytest.mark.parametrize('attack', ['same_size_original_change', 'same_size_review_change',
    'review_unregistered', 'review_unknown_role', 'review_duplicate_role', 'original_unknown_api',
    'duplicate_original_identity', 'original_unregistered_alias', 'review_parent_escape',
    'review_absolute_path', 'review_dot_alias', 'original_size', 'synthetic'])
def test_complete_archive_chain_is_required(tmp_path, attack):
    raw, registered, original = fixture(tmp_path)
    support = raw['conversion_support_manifest'][0]
    review = tmp_path / support['path']
    if attack == 'same_size_original_change':
        value = bytearray(original.read_bytes()); value[0] ^= 1; original.write_bytes(value)
    elif attack == 'same_size_review_change':
        value = review.read_bytes(); assert b'scope-other' in value
        review.write_bytes(value.replace(b'scope-other', b'scope-otHer'))
    elif attack == 'review_unregistered': registered.pop(support['path'])
    elif attack == 'review_unknown_role': support['role'] = 'unknown_qualification'
    elif attack == 'review_duplicate_role': raw['conversion_support_manifest'].append(deepcopy(support))
    elif attack == 'original_unknown_api': raw['source_manifest'][0]['api'] = 'unverified_original'
    elif attack == 'duplicate_original_identity': raw['source_manifest'].append(deepcopy(raw['source_manifest'][0]))
    elif attack == 'original_unregistered_alias':
        copied = original.with_suffix('.copy'); copied.write_bytes(original.read_bytes())
        raw['source_manifest'][0]['body_path'] = copied.relative_to(tmp_path).as_posix()
    elif attack == 'review_parent_escape': support['path'] = '../' + support['path']
    elif attack == 'review_absolute_path': support['path'] = str(review)
    elif attack == 'review_dot_alias': support['path'] = './' + support['path']
    elif attack == 'original_size': registered[original.relative_to(tmp_path).as_posix()]['size'] += 1
    elif attack == 'synthetic': raw['evidence_kind'] = 'synthetic'
    data = Dataset(raw)
    assert not bind_archived_membership(data, tmp_path, registered)
    assert not membership_bound(data)


def test_binding_cannot_be_serialized_reused_after_mutation_or_extend_reviewed_dates(tmp_path):
    raw, registered, _ = fixture(tmp_path)
    data = Dataset(raw)
    assert bind_archived_membership(data, tmp_path, registered)
    study = {'scope': 'declared_full_shsz'}
    assert scope_membership_proven(data, study, ['2026-01-02'])
    assert not scope_membership_proven(data, study, ['2027-01-01'])
    copied = deepcopy(raw)
    copied['_verified_membership_scope'] = deepcopy(data._verified_membership_scope)
    assert not membership_bound(Dataset(copied))
    data.data['full_shsz_membership_evidence']['historical_signal_visibility_granted'] = True
    assert not membership_bound(data)


@pytest.mark.parametrize('kind', ['v04_dataset', 'v04_strategy', 'arbitrary_document'])
def test_files_registered_to_wrong_document_kind_do_not_grant_scope(tmp_path, kind):
    store = Store(tmp_path)
    raw, _, _ = fixture(store.root)
    owner = raw['source_evidence_id']
    store.add_document(kind, {'fixture': True}, owner)
    store.register_files(owner, store.root / 'v04-originals' / owner)
    with pytest.raises(ResearchBlocked): service.save_dataset(store, raw)
    loaded = Dataset(raw)
    service._bind_dataset_membership(store, loaded)
    assert not membership_bound(loaded)


def test_real_reviewed_catalog_identity_contains_every_nonempty_rule_family():
    from lqw.v04_historical_rules import load_reviewed_catalog, catalog_identity_input
    archive = Path(__file__).resolve().parents[1] / "evidence/v04-readiness/official-rule-review"
    if not archive.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/official-rule-review")
    catalog = load_reviewed_catalog()
    proof = {'entries': catalog['entries'],
        'source_hashes': {key: source['sha256'] for key, source in sorted(catalog['sources'].items())}}
    families = ('special_listing_rules', 'risk_rules', 'delisting_rules')
    assert all(catalog[key] for key in families)
    for key in families: proof[key] = catalog[key]
    def identity(value):
        return 'v04-rule-catalog-' + hashlib.sha256(json.dumps(value, ensure_ascii=False,
            sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    assert catalog_identity_input(catalog) == proof
    assert catalog['id'] == identity(proof)
    for key in families:
        shortened = deepcopy(proof); shortened.pop(key)
        assert identity(shortened) != catalog['id']
