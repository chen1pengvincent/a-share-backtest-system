from datetime import date
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import prepare_settlement_view as sv


def archive(flags):
    def observations(api):
        for exchange,series in flags.items():
            rows=[dict(exchange=exchange,cal_date=d,is_open=opened) for d,opened in series]
            yield dict(params=dict(exchange=exchange,start_date='20261128')),rows,'a'*64
    return SimpleNamespace(observations=observations)


def test_missing_day_or_exchange_conflict_blocks():
    rows=[('20261128',0),('20261129',0),('20261130',1)]
    for second in (rows[:1]+rows[2:],rows[:1]+[('20261129',1)]):
        with pytest.raises(ValueError):
            sv.next_open(archive({'SSE':rows,'SZSE':second}),date(2026,11,27))


def test_view_has_only_empty_settlement_day_and_verified_parent(monkeypatch,tmp_path):
    data=tmp_path/'data';data.mkdir();work=tmp_path/'isolated'
    sv.save(data/'meta.json',dict(calendar=['2026-11-27'],dataset_identity='sample'))
    sv.save(data/'corporate.json',{})
    np.savez(data/'bars.npz',date=[0],close=[12]);np.savez(data/'day_index.npz',day_ptr=[0,1],day_rows=[0])
    sv.save(data/'manifest.json',dict(files_sha256={f.name:sv.sha256(f) for f in data.iterdir()}))
    calendar=work/'calendar/2026-11-27';calendar.mkdir(parents=True);sv.save(calendar/'summary.json',dict(complete=2))
    rows=[('20261128',0),('20261129',0),('20261130',1)]
    monkeypatch.setattr(sv,'Archive',lambda path:archive({'SSE':rows,'SZSE':rows}))
    view=sv.prepare(data,work)
    assert sv.prepare(data,work)==view and sv.sha256(view/'bars.npz')==sv.sha256(data/'bars.npz')
    assert sv.read(view/'meta.json')['calendar']==['2026-11-27','2026-11-30']
    with np.load(view/'day_index.npz') as v:assert v['day_ptr'].tolist()==[0,1,1] and v['day_rows'].tolist()==[0]
    with pytest.raises(ValueError,match='原行情面板'):sv.prepare(view,work)
    (data/'corporate.json').write_text('modified')
    with pytest.raises(ValueError,match='父底座摘要不符'):sv.prepare(data,work)
