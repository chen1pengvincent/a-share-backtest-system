from datetime import date
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import update_daily_precision as ops
from stage_release_increment import visible_in_window


def test_period_boundary_checks_old_restatements(monkeypatch, tmp_path):
    start, end = date(2026,12,31),date(2027,1,4)
    sessions=['2026-12-31','2027-01-04']
    cols=('daily','daily_basic','adj_factor')
    market=[dict(api=api,params={'trade_date':day.replace('-','')}) for api in cols for day in sessions]
    financial=[]
    for year in range(2009,2027):
        for quarter in ('0331','0630','0930','1231'):
            for api in ('balancesheet_vip','income_vip','fina_indicator_vip'):
                params=dict(period=f'{year}{quarter}')
                if api!='fina_indicator_vip':params['report_type']='1'
                financial.append(dict(api=api,params=params))
    monkeypatch.setattr(ops,'Archive',lambda path:SimpleNamespace(plan=financial if path.name=='financial' else market))
    (tmp_path/'financial').mkdir()
    (tmp_path/'financial/visible-window.json').write_text(json.dumps(dict(start_date='20261231',end_date='20270104')))
    assert visible_in_window(dict(ann_date='20230428',f_ann_date='20270102',end_date='20221231'),
                             dict(start_date='20261231',end_date='20270104'))
    ops.verify_plans(tmp_path,start,end,sessions)
    financial.pop(2)  # A missing 2009 BPS partition can hide an announcement this week.
    with pytest.raises(ValueError,match='财务分区不全'):
        ops.verify_plans(tmp_path,start,end,sessions)


@pytest.mark.parametrize('disagree,missing', [(True,False),(False,True),(False,False)])
def test_holiday_requires_complete_both_market_calendars(monkeypatch,tmp_path,disagree,missing):
    rows=[dict(exchange=market,cal_date='20261128',is_open=int(disagree and market=='SZSE'))
          for market in ('SSE','SZSE') if not missing or market!='SSE']
    monkeypatch.setattr(ops,'Archive',lambda path:SimpleNamespace(observations=lambda api:[(None,rows,None)]))
    day=date(2026,11,28)
    if disagree or missing:
        with pytest.raises(ValueError,match='交易日历'):ops.calendar_sessions(tmp_path,day,day)
    else:
        assert ops.calendar_sessions(tmp_path,day,day)==[]


@pytest.mark.parametrize('history,factor,basic,ok', [(11,1.0001,1,True),(12,1.0001,1,False),
                                                    (11,float('nan'),1,False),(11,1.0001,0,False)])
def test_publish_checks_prefix_and_daily_inputs(tmp_path,history,factor,basic,ok):
    old,new=tmp_path/'old',tmp_path/'new'
    old.mkdir();new.mkdir()
    first,second='2026-11-26','2026-11-27'
    m=dict(calendar=[first],increment=dict(added_rows=1,counts={}))
    for path,meta in ((old,m),(new,dict(m,calendar=[first,second]))):
        (path/'meta.json').write_text(json.dumps(meta))
    np.savez(old/'bars.npz',date=[0],close=[11],volume=[100],adj_factor=[1.],daily_basic_observed=[1],
             total_mv=[1100],total_share=[100])
    np.savez(new/'bars.npz',date=[0,1],close=[history,12],volume=[100,100],adj_factor=[1.,factor],daily_basic_observed=[1,basic],
             total_mv=[1100,1200],total_share=[100,100])
    for name in ('precision-report.json','financial-valuation.json','day_index.npz','corporate.json'):
        (new/name).write_bytes(b'{}')
    (new/'manifest.json').write_text(json.dumps(dict(files_sha256={p.name:ops.sha256(p) for p in new.iterdir()})))
    if ok:
        assert ops.verify_data(old,new,[second])['verified_prefix_rows']==1
    else:
        with pytest.raises(ValueError):ops.verify_data(old,new,[second])
