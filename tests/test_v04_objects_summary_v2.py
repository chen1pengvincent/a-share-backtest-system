"""Bounded summaries must retain complete-object identity and v1 readability."""
from copy import deepcopy
import hashlib
import json

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store, canonical
from lqw import v04_objects as objects


def legacy_summary(value):
    # Independent reproduction of the already-persisted v1 schema.
    result={key:deepcopy(item) for key,item in value.items() if key!='evaluation'}
    evaluation=value.get('evaluation',{})
    result['evaluation']={key:deepcopy(evaluation[key]) for key in ('status','state','strategy_version','date') if key in evaluation}
    result['evaluation']['row_counts']={key:len(item) for key,item in evaluation.items() if isinstance(item,list)}
    result['details_external']=True
    return result


def record(size=8):
    market={f'S{i}':{'close':str(i+1),'evidence':'MARKET_DETAIL_'*20} for i in range(size)}
    manifest={'id':'manifest','dataset_id':'dataset','business_date':'2023-01-03','input_sha256':'b'*64,
        'row_count':size*80,'securities':list(market),'sources':[{'id':str(i),'proof':'SOURCE_DETAIL_'*20} for i in range(size)],
        'source_resolution_complete':True}
    return {'date':'2023-01-03','execution_date':'2023-01-04','access_scope':list(market),
        'input_manifest':deepcopy(manifest),
        'evaluation':{'status':'partial','strategy_version':'strategy','date':'2023-01-03',
            'state':{'history':[{'secret':'STATE_DETAIL_'*20} for _ in range(size)]},
            'candidates':[{'security_id':'S0'}],'universe_results':[{'security_id':sid} for sid in market]},
        'draft':{'account_id':'account','account_revision':2,'signal_date':'2023-01-03','execute_date':'2023-01-04',
            'request':{'strategy_version':'strategy','exit_version':'exit','market_by_sid':market,'input_manifest':deepcopy(manifest)},
            'input_manifest':deepcopy(manifest),'orders':[{'security_id':'S0','quantity':100}],
            'excluded':[{'status':'unknown','security_id':'S1'}], 'baseline':{'lots':[{'lot_id':str(i)} for i in range(size)]}},
        'publication':{'plan_id':'plan','status':'published','orders':[{'quantity':100}]},
        'valuation':{'date':'2023-01-03','cash':'1000','equity':'1200','holdings_value':'200',
            'lots':[{'lot_id':str(i)} for i in range(size)]}}


def test_large_market_state_and_manifests_do_not_accumulate_in_summary():
    small=record(1);large=record(6000)
    first=objects.prepared_summary(small);summary=objects.prepared_summary(large)
    raw=canonical(summary).encode()
    assert summary['summary_schema_version']=='v04-day-summary-2'
    assert len(raw)<2500 and len(raw)-len(canonical(first).encode())<100
    assert not any(marker in raw for marker in (b'MARKET_DETAIL_',b'SOURCE_DETAIL_',b'STATE_DETAIL_'))
    assert 'state' not in summary['evaluation'] and summary['evaluation']['state_present'] is True
    assert summary['draft']['request']=={'strategy_version':'strategy','exit_version':'exit'}
    assert summary['draft']['unknown_excluded_count']==1
    assert summary['input_manifest']['source_count']==6000 and summary['access_scope_count']==6000
    assert summary['evaluation']['row_counts']['universe_results']==6000
    assert summary['valuation']['holdings_value']=='200'
    assert summary['object_sha256']==hashlib.sha256(canonical(large).encode()).hexdigest()
    assert summary['object_bytes']==len(canonical(large).encode())
    objects.validate_summary(large,summary)


@pytest.mark.parametrize('version',[1,2])
def test_v1_v2_resolve_exactly_and_reject_hidden_value_tampering(tmp_path,version):
    store=Store(tmp_path);full=record()
    reference=objects.write_object(store,full)
    summary=legacy_summary(full) if version==1 else objects.prepared_summary(full)
    objects.validate_summary(full,summary)
    assert objects.resolve_summary(store.root,summary,reference)==full
    assert objects.resolve_summary(store.root,{**summary,'record_ref':reference},reference,embedded=True)==full
    altered=deepcopy(full);altered['draft']['request']['market_by_sid']['S0']['close']='999'
    with pytest.raises(ResearchBlocked):objects.validate_summary(altered,summary)
    forged=deepcopy(summary)
    forged['evaluation']['row_counts']['candidates']=0
    with pytest.raises(ResearchBlocked):objects.resolve_summary(store.root,forged,reference)


def test_unknown_version_missing_reference_and_unbounded_scalar_fail_closed(tmp_path,monkeypatch):
    store=Store(tmp_path);full=record();reference=objects.write_object(store,full)
    summary=objects.prepared_summary(full)
    with pytest.raises(ResearchBlocked,match='版本'):
        objects.validate_summary(full,{**summary,'summary_schema_version':'v04-day-summary-999'})
    with pytest.raises(ResearchBlocked):objects.resolve_summary(store.root,{**summary,'details_external':False},None)
    too_long=deepcopy(full);too_long['draft']['account_id']='中'*2049
    with pytest.raises(ResearchBlocked):objects.prepared_summary(too_long)
    monkeypatch.setattr(objects,'MAX_SUMMARY_BYTES',100)
    with pytest.raises(ResearchBlocked,match='64KiB'):objects.prepared_summary(full)
    assert objects.read_object(store.root,reference)==full


def test_record_reference_must_match_full_object_and_summaries_restore_all_state(tmp_path):
    store=Store(tmp_path);full=record();daily=objects.DailyRecords(store)
    reference=daily.append(full)
    summaries=daily.summaries()
    assert summaries[0]['object_sha256']==reference['object_sha256']
    assert len(canonical(summaries))<3500
    assert list(objects.iter_daily_records(store,{'daily':summaries,'daily_details_external':True}))==[full]
    changed=deepcopy(full);changed['evaluation']['state']['history'][0]['secret']='new'
    with pytest.raises(ResearchBlocked):daily.append(changed,reference)
    assert len(daily)==1
    assert daily[0]['evaluation']['state']==full['evaluation']['state']


def test_blocked_execution_summary_is_bounded_but_complete_execution_is_verified(tmp_path):
    store=Store(tmp_path)
    execution={'status':'partial_unknown','execute_date':'2023-01-04','account_id':'account',
        'outcomes':[{'order_id':str(i),'reason':'MISSING_DETAIL_'*30} for i in range(3000)],'fills':[]}
    full={'date':'2023-01-04','status':'blocked_execution_unknown','execution':execution}
    reference=objects.write_object(store,full);summary=objects.prepared_summary(full)
    assert len(canonical(summary))<800
    assert summary['execution']['row_counts']['outcomes']==3000
    restored=objects.resolve_summary(store.root,summary,reference)
    assert restored['execution']==execution
    with pytest.raises(ResearchBlocked):
        objects.validate_summary({**full,'execution':{**execution,'status':'executed'}},summary)
