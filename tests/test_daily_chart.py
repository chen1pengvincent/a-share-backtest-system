"""The chart must show frozen quotes, actual fills and fixed historical anchors."""
import json
from pathlib import Path
import numpy as np
import pytest
from lqw.daily_chart import chart
from lqw.daily_verification import file_hash
from lqw.contracts import ResearchBlocked


def fixture(tmp_path, factor=False):
    data=tmp_path/'data';data.mkdir();out=tmp_path/'result';out.mkdir()
    (data/'meta.json').write_text(json.dumps({'dataset_identity':'frozen-original','evidence_kind':'latest_series',
        'calendar':['2020-01-02','2020-01-03','2020-01-06'],
        'securities':[{'security_id':'A','code':'000001.SZ','name':'名称','aliases':['旧称'],'list_date':'2019-01-01'}]}))
    np.savez(data/'bars.npz',sid=[0,0,0],date=[0,1,2],open=[100000,60000,80000],high=[120000,70000,90000],
        low=[90000,50000,70000],close=[110000,60000,80000],volume=[10000000,20000000,30000000],
        amount=[110000000,120000000,240000000],adj_factor=[1.,2.,4.],suspended=[0,0,0])
    (data/'corporate.json').write_text('{}');np.savez(data/'day_index.npz',day_ptr=[0,1,2,3])
    inputs={name:file_hash(data/name) for name in ['meta.json','bars.npz','day_index.npz','corporate.json']}
    artifacts={'data-inventory-run.json':json.dumps([{'path':k,'sha256':v} for k,v in inputs.items()]),
        'trades-run.jsonl':json.dumps({'security_id':'A','date':'2020-01-03','side':'buy','fill_price':'6.01','quantity':100})+'\n',
        'decisions-run.jsonl':json.dumps({'date':'2020-01-02','candidates':[{'security_id':'A','reason':'saved signal'}],
            'exit_checks':[{'security_id':'A','status':'not_triggered','reasons':[]}], 'evaluation':{}})+'\n'}
    if factor:artifacts={'factor-rows.jsonl':json.dumps({'date':'2020-01-02','security_id':'A','factor_value':'.25','label_status':'mature'})+'\n'}
    for name,text in artifacts.items():(out/name).write_text(text)
    manifest={'input_sha256':inputs,'files':{name:{'path':name,'sha256':file_hash(out/name)} for name in artifacts}}
    (out/'run_manifest.json').write_text(json.dumps(manifest))
    return data,out,{'id':'test','name':'test strategy','end':'2020-01-03',**({'kind':'factor'} if factor else {})}


def test_original_quotes_fixed_adjustment_and_saved_signals(tmp_path):
    data,out,job=fixture(tmp_path)
    raw=chart(out,job,data,'A');forward=chart(out,job,data,'A','forward')
    assert [r['date'] for r in raw['rows']]==['2020-01-02','2020-01-03']
    assert [float(r['close']) for r in forward['rows']]==[5.5,6.0]
    assert [r['raw_close'] for r in forward['rows']]==[r['close'] for r in raw['rows']]
    assert forward['anchor']=={'date':'2020-01-03','adj_factor':'2.0'}
    assert raw['rows'][0]['volume']=='1000.0000'
    assert forward['fills'][0]['fill_price']=='6.01'
    assert len(raw['signals'])==1 and raw['signals'][0]['reason']=='saved signal'
    assert raw['securities'][0]['aliases']==['旧称']
    (data/'meta.json').write_text((data/'meta.json').read_text().replace('frozen-original','new-revision'))
    with pytest.raises(ResearchBlocked,match='原始行情版本'):
        chart(out,job,data,'A')


def test_changed_saved_events_are_rejected_and_factor_rows_are_bound(tmp_path):
    data,out,job=fixture(tmp_path,factor=True)
    result=chart(out,job,data,'A')
    assert result['signals']==result['fills']==[]
    assert result['indicators'][0]['factor_value']=='.25'
    (out/'factor-rows.jsonl').write_text('{}\n')
    with pytest.raises(ResearchBlocked,match='文件已改变'):
        chart(out,job,data,'A')
