"""An issuer identity mapping never substitutes for the market observations it maps."""
from copy import deepcopy
import gzip
import hashlib
import json

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from lqw.v04_inputs import Dataset, input_manifest, projection_algorithm_identity
from lqw.v04_scope import bind_archived_membership, full_membership_evidence, identity_mapping_origin_proof
from lqw import v04_execution as execution
from test_v04_membership_origin_adversarial_independent import inputs as membership_inputs, ACQUIRED


def inputs(root):
    raw, registered, original = membership_inputs(root, claim=True)
    owner = raw['source_evidence_id']; folder = original.parent
    source = raw['source_manifest'][0]; ref = source['id']
    source.update(role='historical_qualification_original', url='https://issuer.example/code-change.pdf')
    security = next(row for row in raw['securities'] if row['security_id'] == 'A')
    addresses = [{'code':'000022.SZ','start':'1993-05-05','end':'2026-01-03','source_refs':[ref]},
        {'code':'001872.SZ','start':'2026-01-03','end':None,'source_refs':[ref]}]
    security.update(code='001872.SZ', provider_addresses=addresses)
    support = raw['conversion_support_manifest'][0]
    qualification = json.loads((root/support['path']).read_bytes())
    reviewed = next(row for row in qualification['securities'] if row['security_id'] == 'A')
    reviewed.update(provider_addresses=deepcopy(addresses), historical_provider_code=security['code'])
    def preserve(role, payload, suffix='.json'):
        body = payload if isinstance(payload,bytes) else canonical(payload).encode()
        sha = hashlib.sha256(body).hexdigest(); path = folder/(sha+suffix); path.write_bytes(body)
        relative = path.relative_to(root).as_posix()
        registered[relative] = {'owner_id':owner, 'size':len(body), 'sha256':sha}
        value = {'role':role, 'path':relative, 'sha256':sha}
        raw['conversion_support_manifest'] = [v for v in raw['conversion_support_manifest'] if v['role'] != role]+[value]
        return value
    q = preserve('qualification',qualification)
    raw['full_shsz_membership_evidence'] = full_membership_evidence(qualification,raw['securities'],raw['source_manifest'],q['sha256'])
    details = {'security_id':'A','date':raw['calendar'][2], 'historical_exchange_address':'001872.SZ',
        'current_display_code':'001872.SZ','verified_aliases':['000022.SZ','001872.SZ'],'official_alias_source_refs':[ref]}
    detail = preserve('alias_target_review',gzip.compress((canonical(details)+'\n').encode()),'.jsonl.gz')
    review = {'schema':'v04-official-alias-source-reuse-review-1', 'qualification':{'sha256':q['sha256']},
        'details':{'sha256':detail['sha256'],'rows':1}, 'target_security_dates':1, 'multi_address_security_count':1,
        'official_identity_sources':[{'id':ref,'sha256':ref,'bytes':original.stat().st_size,'url':source['url'],
            'actual_acquired_at':ACQUIRED,'historical_known_at':None}]}
    report = preserve('alias_review',review)
    raw['provider_alias_reuse'] = {'review_sha256':report['sha256'], 'securities':{
        'A':{'codes':['000022.SZ','001872.SZ'],'source_refs':[ref]}},
        'scope':'same dated stock observations only; no financial-business, restructuring entitlement or factor-boundary certification',
        'response_codes_preserved_in_originals':True,'historical_exchange_addresses_preserved_in_qualification':True}
    for row in raw['bars']:
        if row['security_id'] == 'A':
            for field in ('open','high','low','close','volume','amount','adj_factor','circ_mv','st','suspended','limit_up','limit_down'):
                if field in row['field_source_refs']:
                    row['field_source_refs'][field].append(ref)
    return raw, registered, original


def prepared(root, *, partitioned=False, observed=False):
    raw, registered, original = inputs(root)
    if observed:
        raw['source_manifest'][0]['availability_evidence']['kind'] = 'observed_provider_response'
    if partitioned:
        from lqw.v04_partitioned import write_partitioned, open_partitioned
        path = root/'input.sqlite'
        saved = write_partitioned(path,{k:v for k,v in raw.items() if k!='bars'},iter(raw['bars']))
        data = open_partitioned(path,expected_sha256=saved['file_sha256'],expected_identity=saved['identity'])
    else:
        data = Dataset(raw)
    assert bind_archived_membership(data,root,registered)
    assert identity_mapping_origin_proof(data,data.calendar[2]) is not None
    return data, raw, registered, original


@pytest.mark.parametrize('partitioned',[False,True])
@pytest.mark.parametrize('observed',[False,True])
def test_verified_alias_keeps_prices_and_records_separate_identity_purpose(tmp_path,partitioned,observed):
    data,raw,_,_=prepared(tmp_path,partitioned=partitioned,observed=observed)
    try:
        before=canonical(raw);day=data.calendar[2]
        context=data.context(day,history_window=3,readonly_history=True)
        manifest=input_manifest(context)
        source=next(s for s in manifest['sources'] if s['id']==raw['source_manifest'][0]['id'])
        assert source['fields']==['historical_identity_mapping','historical_membership']
        proof=source['identity_mapping_reconstruction']
        assert proof['source_ref']==source['id'] and proof['contemporaneous_capture'] is False
        assert proof['mappings'][0]['security_id']=='A'
        assert proof['mappings'][0]['codes']==['000022.SZ','001872.SZ']
        assert {x['historical_exchange_address'] for x in proof['mappings'][0]['uses']}=={'000022.SZ','001872.SZ'}
        assert all('close' in x['fields'] for x in proof['mappings'][0]['uses'])
        provider=next(s for s in manifest['sources'] if s['id']=='f'*64 and s.get('role')=='market_field_original')
        assert 'close' in provider['fields']
        assert source['acquired_at']==ACQUIRED and source.get('published_at') is None
        assert execution._input_contract(manifest,day,'historical_replay') is True
        assert execution._input_contract(json.loads(canonical(manifest)),day,'historical_replay') is True
        assert context['securities']==sorted(s['security_id'] for s in raw['securities']) and canonical(raw)==before
    finally:
        if hasattr(data,'close'):data.close()


@pytest.mark.parametrize('attack',['unbound','wrong_owner','missing_original','changed_original','changed_review',
    'changed_details','metadata_codes','metadata_refs','post_bind_codes','post_bind_addresses','only_pdf','cross_security',
    'late_publication','mixed_price_purpose','forged_runtime_label','missing_mapping_proof','live'])
def test_mapping_does_not_bypass_original_or_usage_boundaries(tmp_path,attack):
    raw,registered,original=inputs(tmp_path);ref=raw['source_manifest'][0]['id'];day=raw['calendar'][2]
    if attack=='wrong_owner':registered[original.relative_to(tmp_path).as_posix()]['owner_id']='wrong'
    if attack=='missing_original':original.unlink()
    if attack=='changed_original':original.write_bytes(b'not the reviewed original')
    if attack in {'changed_review','changed_details'}:
        role='alias_review' if attack=='changed_review' else 'alias_target_review'
        item=next(x for x in raw['conversion_support_manifest'] if x['role']==role)
        (tmp_path/item['path']).write_bytes(b'changed')
    if attack=='metadata_codes':raw['provider_alias_reuse']['securities']['A']['codes']=['000022.SZ','600000.SH']
    if attack=='metadata_refs':raw['provider_alias_reuse']['securities']['A']['source_refs']=['f'*64]
    if attack=='only_pdf':
        for row in raw['bars']:row['field_source_refs']['close']=[ref]
    if attack=='cross_security':
        row=deepcopy(raw['bars'][0]);row['security_id']='scope-other';row['field_source_refs']['close']=[ref,'f'*64];raw['bars'].append(row)
    if attack=='late_publication':raw['source_manifest'][0]['published_at']=ACQUIRED
    if attack=='forged_runtime_label':
        raw['_verified_identity_mappings']={'proof':{'kind':'archived_identity_mapping_reconstruction'}}
        raw['source_manifest'][0]['identity_mapping_reconstruction']={'kind':'archived_identity_mapping_reconstruction'}
    data=Dataset(raw)
    if attack not in {'unbound','forged_runtime_label'}:bind_archived_membership(data,tmp_path,registered)
    if attack=='post_bind_codes':data.data['provider_alias_reuse']['securities']['A']['codes'][0]='600000.SH'
    if attack=='post_bind_addresses':data.securities['A']['provider_addresses'][0]['code']='600000.SH'
    manifest=input_manifest(data.context(day))
    source=next(s for s in manifest['sources'] if s['id']==ref)
    if attack=='mixed_price_purpose':source['fields'].append('close')
    if attack=='missing_mapping_proof':source.pop('identity_mapping_reconstruction')
    if attack=='live':manifest['evidence_type']='recorded'
    with pytest.raises(ResearchBlocked):execution._input_contract(manifest,day,'live' if attack=='live' else 'historical_replay')


def test_no_alias_dataset_preserves_identity_under_research_field_projection(tmp_path):
    raw,registered,_=membership_inputs(tmp_path,claim=True);data=Dataset(raw)
    assert bind_archived_membership(data,tmp_path,registered)
    assert identity_mapping_origin_proof(data,data.calendar[2]) is None
    manifest=input_manifest(data.context(data.calendar[2]))
    assert execution._input_contract(manifest,data.calendar[2],'historical_replay') is True
    # The nullable research fields are now part of the visible-input contract;
    # financial PB/equity fields are explicitly included; alias-free identity
    # proof and execution acceptance remain unchanged.
    assert projection_algorithm_identity()=='6e2dc1ff97ab12599f6919f1a1a5af32cb44ac7a2c191fbf6fc2f9e9c3d0aa23'


@pytest.mark.parametrize('attack',[None,'only_pdf','cross_security','mixed_price'])
def test_earlier_publication_never_authorizes_a_wrong_identity_purpose(tmp_path,attack):
    raw,registered,_=inputs(tmp_path);ref=raw['source_manifest'][0]['id'];day=raw['calendar'][2]
    raw['source_manifest'][0]['published_at']='2025-01-01T09:00:00+08:00'
    if attack=='only_pdf':
        for row in raw['bars']:row['field_source_refs']['close']=[ref]
    if attack=='cross_security':
        row=deepcopy(raw['bars'][0]);row['security_id']='scope-other';raw['bars'].append(row)
    data=Dataset(raw);assert bind_archived_membership(data,tmp_path,registered)
    manifest=input_manifest(data.context(day))
    if attack=='mixed_price':
        next(s for s in manifest['sources'] if s['id']==ref)['fields'].append('close')
    if attack is None:
        assert execution._input_contract(manifest,day,'historical_replay') is True
    else:
        with pytest.raises(ResearchBlocked):execution._input_contract(manifest,day,'historical_replay')
