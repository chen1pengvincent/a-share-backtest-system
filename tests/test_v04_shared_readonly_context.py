"""Proof sharing must change storage only, never bytes or mutation isolation."""
from copy import deepcopy
import gc
import hashlib
import json
import sys

import pytest

from lqw import v04_partitioned as storage
from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from lqw.v04_immutable import (FrozenDict, SharedJSONPool, cached_row_json_metrics,
    canonical_row_chunks, frozen_row, frozen_origins, thaw_json)
from lqw.v04_inputs import Dataset, dataset_json_chunks, input_manifest
from test_v04_rolling_context import fixture, saved, equal


def proof_fixture():
    value=fixture(count=105,securities=4)
    for row in value['bars']:
        row['rule']={'identity':'official-rule','source_refs':['x'*64],'description':'rule '*80}
        row['rule_evidence']={'source_refs':['x'*64],'known_at':'2022-01-01T00:00:00+00:00','basis':'proof '*100}
        row['next_session']['rule']=deepcopy(row['rule'])
    return value


def test_shared_values_and_canonical_segments_keep_full_bytes_and_mutation_isolation(tmp_path):
    memory,disk,_=saved(tmp_path,proof_fixture())
    current=equal(memory,disk,memory.calendar[90])
    left=current['history']['S0'][-1];right=current['history']['S1'][-1]
    assert left['rule'] is right['rule']
    assert left['rule_evidence'] is right['rule_evidence']
    assert left['rule'] is left['next_session']['rule']
    assert any(a is b for a in canonical_row_chunks(left) for b in canonical_row_chunks(right) if len(a)>300)
    with pytest.raises(TypeError):left['rule']['source_refs'].append('forged')
    with pytest.raises(TypeError):left['rule'].update(identity='forged')
    copied=thaw_json(current)
    copied['history']['S0'][-1]['rule']['source_refs'].append('only-this-row')
    assert 'only-this-row' not in copied['history']['S1'][-1]['rule']['source_refs']
    assert 'only-this-row' not in copied['history']['S0'][-1]['next_session']['rule']['source_refs']
    before=hashlib.sha256(b''.join(dataset_json_chunks(current))).hexdigest()
    equal(memory,disk,memory.calendar[91])
    assert hashlib.sha256(b''.join(dataset_json_chunks(current))).hexdigest()==before
    disk.close()


def test_factory_json_metrics_match_uncached_encoding_and_do_not_certify_manual_mapping():
    value={'rule':{'label':'中\n'*80,'values':[True,None,1.25]},'a':{'b':[2**1100]},'z':[]}
    row=frozen_row(value,pool=SharedJSONPool())
    expected=canonical(value).encode();assert b''.join(canonical_row_chunks(row))==expected
    def walk(item,depth=0):
        values=list(item.values()) if isinstance(item,dict) else item if isinstance(item,list) else []
        children=[walk(child,depth+1) for child in values]
        return 1+sum(x[0] for x in children),max([depth,*[x[1] for x in children]])
    count,depth=walk(value)
    assert cached_row_json_metrics(row)==(count,depth,len(expected),1101)
    assert cached_row_json_metrics(FrozenDict(value)) is None
    for invalid in ({'rule':{1:'x'*100}}, {'rule':{'bad':float('nan')}}, {'rule':{'bad':object()}}):
        with pytest.raises((TypeError,ValueError)):
            frozen_row(invalid,pool=SharedJSONPool())


def test_evicted_shared_values_still_count_against_the_window_budget(tmp_path,monkeypatch):
    monkeypatch.setattr(storage,'SHARED_JSON_POOL_BYTES',1)
    monkeypatch.setattr(storage,'ROLLING_CACHE_BYTES',45000)
    memory,disk,_=saved(tmp_path,proof_fixture())
    retained=equal(memory,disk,memory.calendar[90])
    old=hashlib.sha256(b''.join(dataset_json_chunks(retained))).hexdigest()
    for day in memory.calendar[91:94]:
        equal(memory,disk,day)
        assert disk._shared_json_pool.size==0
        assert disk._rolling_bytes<=45000
        own=sum(item['cost'] for item in disk._rolling.values())
        shared=sum(value[1]._cache_cost for value in disk._origin_usage.values())
        assert own+shared+disk._rolling_overhead_bytes+disk._origin_usage_bytes==disk._rolling_bytes
    assert hashlib.sha256(b''.join(dataset_json_chunks(retained))).hexdigest()==old
    disk.verify(force=True)
    assert not disk._shared_json_pool.entries and not disk._origin_usage and disk._rolling_bytes==0
    disk.close()


def test_source_ref_free_rows_keep_the_same_manifest_hash_with_fragmented_encoding(tmp_path):
    value=proof_fixture()
    for row in value['bars']:row.pop('source_ref',None)
    memory,disk,_=saved(tmp_path,value)
    expected=memory.context(memory.calendar[90]);actual=disk.context(memory.calendar[90],readonly_history=True)
    assert input_manifest(expected)==input_manifest(actual)
    disk.close()


def test_compact_origins_share_field_entries_and_remain_readonly_after_pool_eviction():
    # Enough for three payloads plus their now-explicit lookup allocation;
    # eviction behavior itself is exercised separately with tiny byte limits.
    pool=SharedJSONPool(maximum_bytes=8000)
    first=frozen_origins([('close',['a'*64]),('corporate_action_check',['b'*64])],pool)
    second=frozen_origins([('close',['a'*64]),('corporate_action_check',['c'*64])],pool)
    assert first._shared[0] is second._shared[0]
    assert dict(first.items())=={'close':['a'*64],'corporate_action_check':['b'*64]}
    pool.clear()
    assert dict(first.items())=={'close':['a'*64],'corporate_action_check':['b'*64]}
    with pytest.raises(TypeError):first['close'].append('x')
    with pytest.raises(TypeError):first.update(close=['x'])


def test_compact_rows_share_only_the_readonly_directory_and_keep_values_separate():
    pool=SharedJSONPool()
    value={'security_id':'A','date':'2023-01-03','close':'10','open':'9','high':'11','low':'8',
           'nested':[{'note':'plain'}]}
    left=frozen_row(value,pool=pool);right=frozen_row(dict(value,security_id='B',close='20'),pool=pool)
    assert left._values.shape is right._values.shape
    assert left._values._items is not right._values._items
    assert left['close']=='10' and right['close']=='20'
    assert dict(left.items())==value
    assert b''.join(canonical_row_chunks(left))==canonical(value).encode()
    assert left.get('absent','default')=='default'
    for operation in (lambda:setattr(left._values,'_items',()),lambda:setattr(left._values.shape,'keys',()),
                      lambda:dict.update(left._values,close='forged'),lambda:left._values.shape.index.__setitem__('close',0)):
        with pytest.raises((TypeError,AttributeError)):operation()
    pool.clear()
    assert left['close']=='10' and right['close']=='20'
    # An independent graph walk includes the hidden proxy backing dictionaries.
    # Shared nodes are visited once; factory accounting may conservatively
    # charge an incidental scalar to more than one owning row.
    seen=set()
    def physical(item):
        if isinstance(item,type) or id(item) in seen:return 0
        seen.add(id(item));size=sys.getsizeof(item)
        if isinstance(item,dict):children=[*item.keys(),*item.values()]
        elif isinstance(item,(str,bytes,int,float,bool)) or item is None:children=[]
        else:children=gc.get_referents(item)
        return size+sum(physical(child) for child in children)
    measured=physical(left)+physical(right)
    shared={id(item):item for row in (left,right) for item in row._shared}
    charged=left._cache_cost+right._cache_cost+sum(item._cache_cost for item in shared.values())
    assert charged>=measured


def test_manifest_keeps_last_source_payload_across_immutable_and_mutable_rows():
    memory=Dataset(fixture(count=8,securities=1));context=memory.context(memory.calendar[-1])
    original=deepcopy(context['history']['S0'][0]);original['known_at']='2022-01-01T00:00:00+00:00'
    changed=deepcopy(original);changed['known_at']='2022-02-01T00:00:00+00:00'
    frozen=frozen_row(original)
    context['history']['S0']=[frozen,changed,frozen]
    expected=thaw_json(context)
    assert input_manifest(context)==input_manifest(expected)
    context['history']['S0']=[frozen,frozen_row(changed,pool=SharedJSONPool())]
    assert input_manifest(context)==input_manifest(thaw_json(context))


def test_scalar_pool_reuses_values_without_sharing_mutable_children():
    import gc
    import sys
    pool=SharedJSONPool()
    # JSON decode deliberately creates independent string objects first.
    plain={'date':'2023-12-28','source_ref':'a'*64,'revision':'preserved-originals-1',
           'corporate_action_check':{'date':'2023-12-28','effect_revisions':[],
               'unresolved_issue_ids':[],'unresolved':False,'coverage_complete':True},
           'next_session':{'planning_basis':'decision_time_rule_projection',
               'low_price_policy':{'kind':'minimum_tick_change','minimum_price':'0.01'}},
           'optional':None,'close':'12.34'}
    left=frozen_row(json.loads(json.dumps(plain)),pool=pool)
    right=frozen_row(json.loads(json.dumps(plain)),pool=pool)
    assert left['date'] is right['date']
    assert left['source_ref'] is right['source_ref']
    assert left['corporate_action_check'] is not right['corporate_action_check']
    assert left['corporate_action_check']['effect_revisions'] is right['corporate_action_check']['unresolved_issue_ids']
    assert left['next_session']['low_price_policy'] is right['next_session']['low_price_policy']
    assert left['next_session']['planning_basis'] is right['next_session']['planning_basis']
    assert b''.join(canonical_row_chunks(left))==b''.join(dataset_json_chunks(plain))
    editable=thaw_json(left)
    editable['corporate_action_check']['effect_revisions'].append('new-event')
    editable['next_session']['low_price_policy']['minimum_price']='99'
    assert right['corporate_action_check']['effect_revisions']==[]
    assert right['next_session']['low_price_policy']['minimum_price']=='0.01'
    # The active objects outlive the lookup pool, and are still fully charged.
    pool.clear()
    seen=set()
    def physical(item):
        if isinstance(item,type) or id(item) in seen:return 0
        seen.add(id(item));size=sys.getsizeof(item)
        if isinstance(item,dict):children=[*item.keys(),*item.values()]
        elif isinstance(item,(str,bytes,int,float,bool)) or item is None:children=[]
        else:children=gc.get_referents(item)
        return size+sum(physical(child) for child in children)
    shared={id(item):item for row in (left,right) for item in row._shared}
    assert left._cache_cost+right._cache_cost+sum(item._cache_cost for item in shared.values())>=physical(left)+physical(right)
    assert right['source_ref']=='a'*64
    with pytest.raises(TypeError):pool.atom([])


def test_scalar_pool_respects_byte_and_entry_limits_after_eviction():
    pool=SharedJSONPool(maximum_bytes=2000,maximum_items=2)
    retained=[]
    for i in range(30):
        row=frozen_row({'date':f'2023-01-{i+1:02d}','source_ref':str(i)*64,'optional':None},pool=pool)
        retained.append(row)
        assert pool.size<=2000 and len(pool.entries)<=2
    assert retained[0]['date']=='2023-01-01'
    pool.clear()
    assert retained[-1]['date']=='2023-01-30' and pool.size==0


def test_market_check_is_validated_and_retained_in_readonly_and_plain_views(tmp_path):
    value=fixture(count=8,securities=1)
    for row in value['bars']:
        row['corporate_action_check']={'schema_version':'v04-corporate-market-check-1','date':row['date'],
            'effect_revisions':['event-revision'],'unresolved':False,'coverage_complete':True,'unresolved_issue_ids':[],
            'source_refs':['retained-announcement']}
    memory,disk,_=saved(tmp_path,value)
    current=equal(memory,disk,memory.calendar[-1],window=3)
    assert current['current']['S0']['corporate_action_check']==value['bars'][-1]['corporate_action_check']
    for patch in ({'date':'2000-01-01'},{'unresolved':0},{'effect_revisions':['x','x']},{'source_refs':[]}):
        invalid=deepcopy(value);invalid['bars'][0]['corporate_action_check'].update(patch)
        with pytest.raises(ResearchBlocked):Dataset(invalid)
    disk.close()
