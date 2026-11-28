from copy import deepcopy

import pytest

from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw import v04_service as service, v04_execution as execution
from lqw.v04_objects import read_object, iter_daily_records
from lqw.migration import export_workspace, import_workspace
from lqw.build_info import build_identity
from test_v04_adversarial import service_fixture, momentum, research_registration
from test_v04_objects_summary_v2 import legacy_summary


@pytest.mark.parametrize('stop_after',['preparation','signal'])
def test_legacy_checkpoint_survives_archive_then_new_summary_result_and_archive(tmp_path,monkeypatch,stop_after):
    store=Store(tmp_path/'original');source=service_fixture(count=8)
    saved=service.save_dataset(store,source);dataset=service.load_dataset(store,saved['id'])
    strategy=service.save_strategy(store,momentum());study=research_registration(source)
    study.update(start_date=source['calendar'][2],end_date=source['calendar'][4],execution_observation_end=source['calendar'][5])
    original=store.add_document;stopped=False
    def legacy_checkpoint(kind,value,document_id=None):
        nonlocal stopped
        if kind in {'v04_preparation','v04_backtest_step'}:
            value=deepcopy(value)
            key,ref=('prepared','prepared_ref') if kind=='v04_preparation' else ('record','record_ref')
            if value.get(ref):value[key]=legacy_summary(read_object(store.root,value[ref]))
        result=original(kind,value,document_id)
        if not stopped and kind==('v04_preparation' if stop_after=='preparation' else 'v04_backtest_step'):
            stopped=True;raise RuntimeError('controlled old version interruption')
        return result
    monkeypatch.setattr(store,'add_document',legacy_checkpoint)
    with pytest.raises(RuntimeError):service.backtest(store,dataset,strategy['definition'],study,account_id='same',stream_details=True)
    monkeypatch.setattr(store,'add_document',original)
    restored=Store(import_workspace(export_workspace(store)['path'],tmp_path/'restored')['path'])
    dataset=service.load_dataset(restored,saved['id'])
    result=service.backtest(restored,dataset,strategy['definition'],study,account_id='same',stream_details=True)
    assert all(row['summary_schema_version']=='v04-day-summary-2' for row in result['daily'])
    request={'type':'backtest','dataset_id':saved['id'],'strategy_id':strategy['id'],'study':study}
    restored.add_document('v04_run',{'type':'backtest','dataset_id':saved['id'],'strategy_id':strategy['id'],
        'request':request,'result':result,'status':result['status'],'automatic_adoption':False,'provenance':build_identity()},'legacy-resumed-run')
    fresh=Store(tmp_path/'fresh');service.save_dataset(fresh,source);service.save_strategy(fresh,momentum())
    expected=service.backtest(fresh,Dataset(source),strategy['definition'],study,account_id='same',stream_details=True)
    for key in ('economic_account','metrics','fills','timeline','equity_curve'):assert result[key]==expected[key]
    final=Store(import_workspace(export_workspace(restored)['path'],tmp_path/'final')['path'])
    assert execution.get_account(final,'same')==execution.get_account(restored,'same')
    assert list(iter_daily_records(final,result))==list(iter_daily_records(restored,result))
