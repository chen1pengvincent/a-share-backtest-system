"""Implementer adversarial self-audit using a separate reachable-object oracle.

This is not a cross-implementer acceptance certificate.
"""
from collections import Counter
import gc
import hashlib
import sys

from lqw import v04_partitioned as storage
from lqw.v04_immutable import SharedJSONPool, thaw_json
from lqw.v04_inputs import dataset_json_chunks
from test_v04_rolling_context import fixture, saved, equal


def graph_bytes(*roots):
    """Walk actual GC referents, including proxy backing maps; ignore classes."""
    seen=set()
    def walk(value):
        if isinstance(value,type) or id(value) in seen:return 0
        seen.add(id(value));cost=sys.getsizeof(value)
        if isinstance(value,dict):children=[*value.keys(),*value.values()]
        elif isinstance(value,(str,bytes,int,float,bool)) or value is None:children=[]
        else:children=gc.get_referents(value)
        return cost+sum(walk(child) for child in children)
    return sum(walk(root) for root in roots)


def assert_window_charge(reader):
    if reader._rolling:
        assert reader._rolling_bytes>=graph_bytes(reader._rolling,reader._origin_usage)
    else:
        assert not reader._origin_usage and reader._rolling_bytes==0
    expected=Counter()
    for item in reader._rolling.values():
        pairs=list(item['selected'])
        current=item['current']
        if current is not None and (not pairs or current[0] is not pairs[-1][0]):pairs.append(current)
        for row,origins in pairs:
            if origins:
                expected[id(origins)]+=1
                expected.update(id(shared) for shared in origins._shared)
            expected.update(id(shared) for shared in row._shared)
    assert expected==Counter({key:value[0] for key,value in reader._origin_usage.items()})


def test_empty_windows_include_container_and_lookup_bytes(tmp_path):
    value=fixture(count=8,securities=2);value['bars']=[]
    memory,reader,_=saved(tmp_path,value)
    equal(memory,reader,memory.calendar[-1],window=3)
    assert_window_charge(reader)
    reader.close()


def test_small_budget_includes_actual_container_growth_after_insertion(tmp_path,monkeypatch):
    value=fixture(count=8,securities=80);value['bars']=[]
    memory,reader,_=saved(tmp_path,value)
    monkeypatch.setattr(storage,'ROLLING_CACHE_BYTES',4500)
    for day in memory.calendar[-3:]:
        equal(memory,reader,day,window=3)
        assert reader._rolling_bytes<=4500
        assert_window_charge(reader)
    assert 0<len(reader._rolling)<80 and reader.statistics['rolling_evictions']>0
    monkeypatch.setattr(storage,'ROLLING_CACHE_BYTES',1)
    equal(memory,reader,memory.calendar[-1],window=3)
    assert not reader._rolling and reader._rolling_bytes==0
    assert reader._origin_usage_bytes==0 and reader._rolling_overhead_bytes==0
    reader.close()


def test_outer_growth_origin_removal_and_pool_eviction_close_the_account(tmp_path,monkeypatch):
    value=fixture(count=35,securities=18,origins=True)
    for row in value['bars']:
        row['next_session'].update(low_price_policy={'kind':'minimum_tick_change','minimum_price':'0.01'},
            planning_basis='decision_time_rule_projection',corporate_action_revisions=[],
            rule={'identity':'planned','price_tick':'0.01'})
        row['revision']='retained-original'
    memory,reader,_=saved(tmp_path,value)
    reader._shared_json_pool=SharedJSONPool(maximum_bytes=2200,maximum_items=4)
    monkeypatch.setattr(storage,'ROLLING_CACHE_BYTES',150000)
    retained=None;retained_sha=None
    for day,window in ((12,5),(13,5),(21,5),(21,5),(18,5),(28,9),(29,9),(30,2)):
        context=equal(memory,reader,memory.calendar[day],window=window)
        if retained is None:
            retained=context
            retained_sha=hashlib.sha256(b''.join(dataset_json_chunks(retained))).hexdigest()
        assert_window_charge(reader)
        assert reader._rolling_bytes<=150000
        assert reader._shared_json_pool.size<=2200 and len(reader._shared_json_pool.entries)<=4
    assert reader.statistics.get('rolling_evictions',0)>0
    assert hashlib.sha256(b''.join(dataset_json_chunks(retained))).hexdigest()==retained_sha
    mutable=thaw_json(retained)
    first=next(rows for rows in mutable['history'].values() if rows)[0]
    first['next_session']['rule']['price_tick']='changed'
    first['next_session']['corporate_action_revisions'].append('changed')
    assert hashlib.sha256(b''.join(dataset_json_chunks(retained))).hexdigest()==retained_sha
    reader._clear_rolling()
    assert_window_charge(reader)
    assert not reader._shared_json_pool.entries and not reader._origin_pool
    reader.close()


def test_close_releases_reader_owned_shared_references(tmp_path):
    memory,reader,_=saved(tmp_path,fixture(count=8,securities=2,origins=True))
    context=equal(memory,reader,memory.calendar[-1],window=3)
    before=hashlib.sha256(b''.join(dataset_json_chunks(context))).hexdigest()
    assert reader._rolling and reader._origin_usage and reader._shared_json_pool.entries
    reader.close()
    assert not reader._rolling and not reader._origin_usage
    assert not reader._origin_pool and not reader._shared_json_pool.entries
    assert reader._rolling_bytes==0
    assert hashlib.sha256(b''.join(dataset_json_chunks(context))).hexdigest()==before
