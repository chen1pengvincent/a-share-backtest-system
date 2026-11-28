from bisect import bisect_left
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from extend_release_runtime import financials


@pytest.mark.parametrize('legacy', [False, True])
def test_prior_close_announcement_is_visible_on_next_session_without_republication(tmp_path, legacy):
    row=dict(ts_code='000001.SZ',ann_date='20261029',f_ann_date='20261029',end_date='20260930',
             report_type='1',update_flag='0',total_assets=150,total_liab=50,
             total_hldr_eqy_exc_min_int=100,oth_eqt_tools=None)
    raw=json.dumps({'code':0,'data':{'fields':list(row),'items':[list(row.values())]}}).encode()
    h=hashlib.sha256(raw).hexdigest()
    rel='increment-originals/'+h+'.json'
    p=tmp_path/rel
    p.parent.mkdir()
    p.write_bytes(raw)
    source=dict(api='balancesheet_vip',body_path=rel,body_sha256=h)
    stored=dict(row,source_sha256=h)
    if legacy:
        del stored['total_hldr_eqy_exc_min_int'],stored['oth_eqt_tools']
    history={row['ts_code']:[stored]}
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE observations (code, body_sha256, payload, api, day, row_index)')
        timelines,stats=financials(db,history,tmp_path,[source])
    balance,equity=timelines[row['ts_code']]
    assert bisect_left(balance[0],'20261029')==0 and bisect_left(balance[0],'20261030')==1
    assert balance[1][0]['total_assets']=='150' and equity[1][0]['parent_equity']=='100'
    assert equity[1][0]['other_equity_instruments'] is None
    assert stats=={'carried_observations':1,'legacy_source_pages':int(legacy)}
    assert len(history[row['ts_code']])==1
