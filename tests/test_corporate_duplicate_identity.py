"""Regression for double share allocation from different evidence identifiers."""
from pathlib import Path
from types import SimpleNamespace
import json
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'audit/rebuild'))
import engine


def event(identifier, **changes):
    return dict(event_id=identifier, security_id='S1', kind='distribution',
        record_date='2017-07-21', ex_date='2017-07-24', share_available_date='2017-07-25',
        cash_gross_per_share='0', bonus_ratio='0.3', **changes)


def read(tmp_path, events):
    (tmp_path/'corporate.json').write_text(json.dumps(dict(distributions=events, issues=[])))
    return engine.Corporate(SimpleNamespace(root=tmp_path,
        securities=[dict(security_id=s) for s in ['S1','S2']]))


@pytest.mark.parametrize('ratio',['0.3','0.4'])
def test_different_evidence_ids_cannot_allocate_twice(tmp_path, ratio):
    a,b=event('issuer-original'),event('provider-completion')
    b['bonus_ratio']=ratio
    with pytest.raises(ValueError, match='公司行为重复'):
        read(tmp_path,[a,b])


def test_distinct_securities_keep_their_distributions(tmp_path):
    a,b=event('issuer-1'),event('issuer-2')
    b['security_id']='S2'
    reader=read(tmp_path,[a,b])
    assert len(reader.by_ex_date['2017-07-24'])==2


def test_distinct_distribution_dates_remain_valid(tmp_path):
    a,b=event('first'),event('second')
    b.update(record_date='2017-08-21',ex_date='2017-08-22',share_available_date='2017-08-23')
    reader=read(tmp_path,[a,b])
    assert len(reader.by_security['S1'])==2


def test_original_single_event_allocates_once(tmp_path):
    reader=read(tmp_path,[event('issuer-original')])
    events=reader.by_ex_date['2017-07-24']
    assert len(events)==1 and events[0]['bonus']*1400==420
