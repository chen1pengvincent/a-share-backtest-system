"""A fast path must reproduce every daily byte, or decline qualification."""
from copy import deepcopy
from datetime import date,timedelta
import hashlib
import json
import os
import sqlite3

import pytest

from lqw import v04_partitioned as storage
from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from lqw.v04_inputs import Dataset, dataset_json_chunks, input_manifest
from lqw.v04_immutable import FrozenDict,FrozenList


def fixture(count=130,securities=3,origins=False):
    days=[(date(2023,1,1)+timedelta(days=i)).isoformat() for i in range(count)]
    value={'evidence_kind':'latest_series' if origins else 'synthetic','calendar':days,
        'securities':[{'security_id':f'S{i}','market':'SSE','membership_status':'known','list_date':'2000-01-01'} for i in range(securities)],'bars':[]}
    if origins:
        value.update(field_source_refs_contract='v04-latest-field-origins-1',source_manifest=[{'id':'a'*64,'body_sha256':'a'*64}])
    for n,day in enumerate(days):
        for i in range(securities):
            if i==1 and n%11==0:
                continue
            row={'date':day,'security_id':f'S{i}','open':'10','high':'12','low':'9','close':'11','adj_factor':'1',
                 'suspended':i==2 and n%5==0,'st':False,'delisting':False,'source_ref':'a'*64}
            if origins:
                row['field_source_refs']={key:['a'*64] for key in ('open','high','low','close','adj_factor','suspended','st','delisting')}
            row['next_session']={'execute_date':day,'known_at':'2022-01-01T00:00:00+00:00',
                'source_refs':['rule-original'],'dependency_sources':[{'id':'rule-original','known_at':'2022-01-01T00:00:00+00:00','source_refs':['rule-original']}]}
            value['bars'].append(row)
    return value


def saved(tmp_path,value,registered=True):
    memory=Dataset(value);path=tmp_path/'data.sqlite'
    manifest=storage.write_partitioned(path,value,memory.iter_bars())
    if registered:
        disk=storage.open_registered_partitioned(path,expected_sha256=manifest['file_sha256'],expected_identity=manifest['identity'],validation_proof=manifest['validation_proof'])
    else:
        disk=storage.open_partitioned(path)
    return memory,disk,manifest


def equal(memory,disk,day,window=80,ids=None):
    expected=memory.context(day,history_window=window,securities=ids)
    actual=disk.context(day,history_window=window,securities=ids,readonly_history=True)
    assert actual==expected
    assert b''.join(dataset_json_chunks(actual))==canonical(expected).encode()
    assert input_manifest(actual)==input_manifest(expected)
    return actual


@pytest.mark.parametrize('origins',[False,True])
def test_forward_jump_same_day_reverse_and_window_changes_keep_exact_context(tmp_path,origins):
    memory,disk,snapshot=saved(tmp_path,fixture(origins=origins))
    assert snapshot['static_window_contract']['eligible'] and disk._static_eligible
    retained=None
    for index,window,ids in [(90,80,None),(91,80,None),(91,80,None),(100,80,None),(95,80,None),
                             (96,21,None),(97,80,None),(98,80,['S2','S0']),(99,80,None)]:
        actual=equal(memory,disk,memory.calendar[index],window,ids)
        if index==90:
            retained=actual
        if index==91:
            first={r['date']:r for r in retained['history']['S0']}
            assert all(first[r['date']] is r for r in actual['history']['S0'] if r['date'] in first)
    assert disk.statistics['rolling_advances']>0 and disk.statistics['rolling_same_day_hits']>0
    default=disk.context(memory.calendar[99])
    assert type(default['history']['S0'][0]) is dict
    default['history']['S0'][0]['close']='999'
    equal(memory,disk,memory.calendar[100])
    disk.close()


def test_nested_rows_are_readonly_and_serialized_cache_cannot_be_changed(tmp_path):
    memory,disk,_=saved(tmp_path,fixture())
    row=equal(memory,disk,memory.calendar[90])['history']['S0'][0]
    assert isinstance(row,FrozenDict) and isinstance(row['next_session']['source_refs'],FrozenList)
    operations=[lambda:row.update(close='999'),lambda:row.setdefault('extra',1),lambda:row.pop('close'),
        lambda:row.clear(),lambda:row.__ior__({'close':'999'}),lambda:row.__init__({'close':'999'}),
        lambda:row['next_session'].update(execute_date='2099-01-01'),
        lambda:row['next_session']['source_refs'].append('forged'),
        lambda:row['next_session']['source_refs'].__iadd__(['forged']),
        lambda:row['next_session']['dependency_sources'][0].update(known_at='1990-01-01'),
        lambda:setattr(row,'_canonical',b'{}'),lambda:setattr(row,'_sealed',False)]
    for operation in operations:
        with pytest.raises(TypeError,match='只读'):
            operation()
    with pytest.raises(TypeError):
        dict.update(row,close='999')
    with pytest.raises(TypeError):
        list.append(row['next_session']['source_refs'],'forged')
    equal(memory,disk,memory.calendar[91]);disk.close()


LATE_CHANGES=[
    lambda row,at:row.update(published_at=at),
    lambda row,at:row.update(adj_known_at=at),
    lambda row,at:row.update(state_known_at=at),
    lambda row,at:row.update(circ_mv_known_at=at),
    lambda row,at:row.update(rule_known_at=at),
    lambda row,at:row.update(limits_known_at=at),
    lambda row,at:row.update(field_times={'close':{'published_at':at}}),
    lambda row,at:row.update(rule={'identity':'late-rule'},rule_evidence={'known_at':at,'source_refs':['rule']}),
    lambda row,at:row.update(rule={'identity':'late-rule'},rule_evidence={'purpose':'historical_reconstruction','source_refs':['rule'],
        'historical_availability':{'kind':'official_rule_date_reconstruction','announced_no_later_than_date':at[:10],'contemporaneous_capture':False}}),
    lambda row,at:row['next_session'].update(known_at=at),
    lambda row,at:row['next_session']['dependency_sources'][0].update(known_at=at),
    lambda row,at:row['next_session']['dependency_sources'][0].update(purpose='historical_reconstruction',
        historical_availability={'kind':'official_rule_date_reconstruction','announced_no_later_than_date':at[:10],'contemporaneous_capture':False}),
]


@pytest.mark.parametrize('change',LATE_CHANGES)
def test_late_visible_fields_and_dependencies_decline_the_entire_fast_path(tmp_path,change):
    value=fixture(count=8,securities=1)
    value['evidence_kind']='latest_series'
    change(value['bars'][0],value['calendar'][4]+'T08:00:00+08:00')
    memory,disk,manifest=saved(tmp_path,value)
    assert not manifest['static_window_contract']['eligible'] and not disk._static_eligible
    for day in memory.calendar:
        equal(memory,disk,day,window=3)
    assert not disk.statistics.get('rolling_rebuilds',0)
    disk.close()


def test_multiple_revisions_and_recorded_evidence_do_not_use_static_windows(tmp_path):
    value=fixture(count=8,securities=1)
    revision=deepcopy(value['bars'][0]);revision.update(revision='late',published_at=value['calendar'][3]+'T08:00:00+08:00',close='12')
    value['bars'].append(revision)
    memory,disk,manifest=saved(tmp_path,value)
    assert not manifest['static_window_contract']['eligible']
    for day in memory.calendar:
        equal(memory,disk,day,window=3)
    disk.close()


def test_self_signed_false_static_claim_is_rejected_by_full_readback(tmp_path):
    value=fixture(count=8,securities=1);value['bars'][0]['adj_known_at']=value['calendar'][4]+'T08:00:00+08:00'
    _,disk,_=saved(tmp_path,value);path=disk.path;disk.close();path.chmod(0o600)
    with sqlite3.connect(path) as db:
        header=json.loads(db.execute('SELECT payload FROM header').fetchone()[0]);header['static_window_contract']['eligible']=True
        header['validation_roots']['static_window_contract_sha256']=hashlib.sha256(canonical(header['static_window_contract']).encode()).hexdigest()
        db.execute('UPDATE header SET payload=?',(canonical(header).encode(),))
    with pytest.raises(ResearchBlocked,match='展示变化'):
        storage.open_partitioned(path)


def test_memory_eviction_reviews_and_force_validation_preserve_every_row(tmp_path,monkeypatch):
    memory,disk,_=saved(tmp_path,fixture())
    monkeypatch.setattr(storage,'ROLLING_CACHE_BYTES',14000)
    for n in (90,91,95):
        equal(memory,disk,memory.calendar[n])
        assert disk._rolling_bytes<=14000
    view=disk.with_reviews([{'scope':{'security_ids':['S0'],'dates':[memory.calendar[90]],'fields':['close']}}])
    for n in (90,91):
        expected=view.context(memory.calendar[n])
        actual=view.context(memory.calendar[n],readonly_history=True)
        assert expected==actual
    view.verify(force=True)
    assert not view._rolling
    view.close();disk.close()


def test_context_final_guard_rejects_a_file_change_during_rolling_construction(tmp_path,monkeypatch):
    memory,disk,_=saved(tmp_path,fixture())
    original=disk._freeze_projection;changed=False
    def touched(row):
        nonlocal changed
        result=original(row)
        if not changed:
            os.utime(disk.path,None);changed=True
        return result
    monkeypatch.setattr(disk,'_freeze_projection',touched)
    with pytest.raises(ResearchBlocked,match='读取期间'):
        disk.context(memory.calendar[90],readonly_history=True)
    disk.close()


@pytest.mark.parametrize('evidence',['recorded','reconstructed'])
def test_other_evidence_modes_remain_on_the_full_visibility_path(tmp_path,evidence):
    value=fixture(count=8,securities=1);value['evidence_kind']=evidence
    for row in value['bars']:
        row.update(published_at=row['date']+'T16:00:00+08:00',acquired_at=row['date']+'T16:01:00+08:00',validated_at=row['date']+'T16:02:00+08:00')
    memory,disk,manifest=saved(tmp_path,value)
    assert not manifest['static_window_contract']['eligible'] and not disk._static_eligible
    equal(memory,disk,memory.calendar[-1],window=3)
    assert not disk.statistics.get('rolling_rebuilds',0)
    disk.close()


def test_changed_display_algorithm_declines_registered_writer_fast_path(tmp_path,monkeypatch):
    memory,disk,manifest=saved(tmp_path,fixture(count=8,securities=1));path=disk.path;disk.close()
    monkeypatch.setattr(storage,'projection_algorithm_identity',lambda:'f'*64)
    loaded=storage.open_registered_partitioned(path,expected_sha256=manifest['file_sha256'],expected_identity=manifest['identity'],validation_proof=manifest['validation_proof'])
    assert not loaded._static_eligible
    equal(memory,loaded,memory.calendar[-1],window=3)
    assert not loaded.statistics.get('rolling_rebuilds',0)
    loaded.close()
    wrong=deepcopy(manifest['validation_proof']);wrong['static_window_contract_sha256']='0'*64
    with pytest.raises(ResearchBlocked,match='摘要'):
        storage.open_registered_partitioned(path,expected_sha256=manifest['file_sha256'],expected_identity=manifest['identity'],validation_proof=wrong)


def test_origin_pool_and_live_origin_references_have_independent_byte_limits(tmp_path,monkeypatch):
    memory,disk,_=saved(tmp_path,fixture(origins=True))
    monkeypatch.setattr(storage,'ORIGIN_POOL_BYTES',1000)
    monkeypatch.setattr(storage,'ROLLING_CACHE_BYTES',30000)
    for n in (90,91,100):
        equal(memory,disk,memory.calendar[n])
        assert disk._origin_pool_bytes<=1000 and disk._rolling_bytes<=30000
        assert not disk._origin_pool  # one complete reference mapping exceeds this tiny pool
    disk.verify(force=True)
    assert not disk._origin_usage and not disk._origin_pool and disk._rolling_bytes==0
    disk.close()


def test_larger_or_unbounded_windows_keep_the_original_complete_path(tmp_path):
    memory,disk,_=saved(tmp_path,fixture())
    equal(memory,disk,memory.calendar[-1],window=300)
    equal(memory,disk,memory.calendar[-1],window=0)
    assert not disk.statistics.get('rolling_rebuilds',0)
    disk.close()
