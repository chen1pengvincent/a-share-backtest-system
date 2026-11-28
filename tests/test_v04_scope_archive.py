from copy import deepcopy
import hashlib
import json

import pytest

from lqw import v04_service as service
from lqw.store import Store, canonical
from lqw.v04_inputs import Dataset
from lqw.v04_scope import full_membership_evidence, bind_archived_membership, membership_bound
from test_v04_adversarial import service_fixture


def fixture(root):
    data = service_fixture(count=6)
    data['evidence_kind'] = 'latest_series'
    original = b'independently reviewed official fixture original'
    sha = hashlib.sha256(original).hexdigest()
    owner = 'v04-independent-evidence-scope-fixture'
    folder = root / 'v04-originals' / owner
    folder.mkdir(parents=True)
    original_path = folder / (sha+'.bin'); original_path.write_bytes(original)
    rows = deepcopy(data['securities'])
    rows.append({**deepcopy(rows[0]), 'security_id':'scope-other'})
    for row in rows:
        row['membership_intervals'] = [{'start':'2026-01-01','end_exclusive':'2027-01-01', 'status':'known', 'source_refs':[sha]}]
    review = {'schema':'lqw-independent-official-daily-membership-review-v3', 'scope_closed_for_window':True,
        'historical_signal_visibility_granted':False, 'unknown_membership_intervals':0,
        'retained_candidate_count':len(rows),'securities':rows,'sources':[{'id':sha,'sha256':sha}],
        'reviewed_window':{'start':'2026-01-01','end_exclusive':'2027-01-01'}}
    raw = canonical(review).encode(); qsha = hashlib.sha256(raw).hexdigest()
    qpath = folder / (qsha+'.json'); qpath.write_bytes(raw)
    source = {'id':sha,'body_sha256':sha,'body_path':original_path.relative_to(root).as_posix(),'api':'official_support_original'}
    data.update(securities=rows, source_manifest=[source],source_evidence_id=owner,
        conversion_support_manifest=[{'role':'qualification','path':qpath.relative_to(root).as_posix(),'sha256':qsha}])
    data['full_shsz_membership_evidence'] = full_membership_evidence(review, rows,[source],qsha)
    registered = {path.relative_to(root).as_posix():{'owner_id':owner,'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'size':path.stat().st_size} for path in (qpath,original_path)}
    return data, registered, original_path


def test_only_actual_archived_review_can_grant_full_scope(tmp_path):
    raw, files, original = fixture(tmp_path)
    data = Dataset(raw)
    assert not membership_bound(data)
    assert bind_archived_membership(data,tmp_path,files)
    assert membership_bound(data)
    data.securities[next(iter(data.securities))]['membership_intervals'][0]['status']='excluded'
    assert not membership_bound(data)


@pytest.mark.parametrize('attack',['original_bytes','unregistered','wrong_owner','wrong_review','deleted_member','no_body_binding','symlink'])
def test_archive_changes_cannot_keep_membership_grant(tmp_path,attack):
    raw, files, original = fixture(tmp_path)
    if attack=='original_bytes':original.write_bytes(b'changed')
    if attack=='unregistered':files.pop(original.relative_to(tmp_path).as_posix())
    if attack=='wrong_owner':files[original.relative_to(tmp_path).as_posix()]['owner_id']='another'
    if attack=='wrong_review':raw['full_shsz_membership_evidence']['qualification_sha256']='0'*64
    if attack=='deleted_member':raw['securities'].pop();raw['bars']=[row for row in raw['bars'] if row['security_id'] in {s['security_id'] for s in raw['securities']}]
    if attack=='no_body_binding':raw['source_manifest'][0]['body_sha256']='1'*64
    if attack=='symlink':
        other=original.with_suffix('.other');original.rename(other);original.symlink_to(other)
    assert not bind_archived_membership(Dataset(raw),tmp_path,files)


@pytest.mark.parametrize('partitioned',[False,True])
def test_service_load_verifies_and_migration_preserves_binding(tmp_path,partitioned):
    from lqw.migration import export_workspace, import_workspace, seal_v04_files
    store=Store(tmp_path/'source');raw, files, _ = fixture(store.root)
    owner=raw['source_evidence_id'];store.add_document('v04_independent_evidence',{'fixture':True},owner)
    store.register_files(owner, store.root/'v04-originals'/owner);seal_v04_files(store,owner)
    saved=service.save_partitioned_dataset(store,{k:v for k,v in raw.items() if k!='bars'},iter(raw['bars'])) if partitioned else service.save_dataset(store,raw)
    data=service.load_dataset(store,saved['id']);assert membership_bound(data)
    if hasattr(data,'close'):data.close()
    restored=Store(import_workspace(export_workspace(store)['path'],tmp_path/'restored')['path'])
    data=service.load_dataset(restored,saved['id']);assert membership_bound(data)
    if hasattr(data,'close'):data.close()
