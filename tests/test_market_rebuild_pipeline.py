"""Portable acquisition/export contracts, including source relocation."""
from copy import deepcopy
from datetime import date
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'scripts'))
from collect_market_inputs import bootstrap_plan, market_plan, contracts
from collect_research_fields import Collector
from lqw.data import canonical
from lqw.data_integrity import EvidenceRecord, sha256
from lqw.v04_corporate import normalize_dividend_rows
from lqw.v04_partitioned import write_partitioned
from test_v04_partitioned import fixture


def test_range_bounds_are_not_equality_filters_but_period_and_code_are(tmp_path):
    collector = Collector('unused', {}, tmp_path, interval=0)
    class Client:
        rows = [{'exchange':'SSE','cal_date':'20260105','is_open':1}]
        def request(self, *args, **kwargs):
            return dict(rows=deepcopy(self.rows),accepted=True,status='accepted',row_count=len(self.rows),at_limit=False)
    client = Client(); collector.local.client = client
    receipt = collector.observe(dict(api='trade_cal',params={'start_date':'20260101','end_date':'20260106'},limit=100))
    assert receipt['result']['accepted']
    client.rows = [{'ts_code':'600000.SH','end_date':'20250331'}]
    receipt = collector.observe(dict(api='balancesheet_vip',params={'period':'20250630'},limit=100))
    assert receipt['result']['status']=='partition_condition_mismatch'
    receipt = collector.observe(dict(api='daily',params={'ts_code':'000001.SZ'},limit=100))
    assert not receipt['result']['accepted']


def test_market_plan_includes_delisted_candidates_and_explicit_code_partitions():
    fields = contracts(ROOT/'config/data-schemas')
    bootstrap = bootstrap_plan(date(2025,12,30),date(2026,1,5),fields)
    assert {r['params']['list_status'] for r in bootstrap if r['api']=='stock_basic'} == {'L','D','P','G','UN'}
    calendar = ['2026-01-05']
    plan = market_plan(calendar,['000001.SZ','600000.SH'],fields,selected_codes=['000001.SZ'])
    assert len(plan)==8 and all(r['params']['ts_code']=='000001.SZ' for r in plan)
    assert all(r['params'].get('trade_date')=='20260105' for r in plan[:6])
    with pytest.raises(ValueError):
        market_plan(calendar,['600000.SH'],fields,selected_codes=['000001.SZ'])


def test_sqlite_export_keeps_units_full_terms_original_claims_and_movable_paths(tmp_path):
    workspace = tmp_path/'workspace'; original = workspace/'retained';original.mkdir(parents=True)
    row = dict(ts_code='600000.SH',div_proc='实施',end_date='20241231',ann_date='20251120',imp_ann_date='20251125',
        record_date='20251201',ex_date='20251202',pay_date='20251203',div_listdate='20251204',
        cash_div_tax=.5,stk_div=.1,stk_bo_rate=0,stk_co_rate=.1)
    body = original/'body.json';body.write_bytes(canonical(dict(code=0,data=dict(fields=list(row),items=[list(row.values())],has_more=False))))
    checksum = sha256(body)
    receipt = original/'receipt.json';receipt.write_bytes(canonical(dict(api='dividend',response_sha256=checksum)))
    source = dict(id=checksum,api='dividend',body_path='retained/body.json',body_sha256=checksum,
        receipt_path='retained/receipt.json',receipt_sha256=sha256(receipt),evidence_kind='latest_series',
        published_at=None,publication_time_status='unknown',acquired_at='2026-11-15T00:00:00Z',validated_at='2026-11-15T00:00:00Z')
    parsed = normalize_dividend_rows([row],security_map={'S000':['600000.SH']},source=source)
    raw = fixture(count=32,securities=1)
    raw['securities'][0].update(code='600000.SH',display_name='保留名称',source_refs=['identity-original'])
    raw.update(corporate_actions=parsed['actions'],corporate_action_issues=[],source_manifest=[source])
    for bar in raw['bars']:
        bar.update(amount='123.45',volume='123400',circ_mv='123',circ_mv_unit='wan_yuan')
    dataset = workspace/'nested/dataset.sqlite';dataset.parent.mkdir()
    write_partitioned(dataset,raw,raw['bars'])
    before = sha256(dataset)
    out = tmp_path/'compact'
    cmd = [sys.executable,str(ROOT/'scripts/export_compact_dataset.py'),'--dataset',str(dataset),'--out',str(out),'--workers','2']
    result = subprocess.run(cmd,cwd=ROOT,capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stdout+result.stderr
    assert sha256(dataset)==before
    with np.load(out/'bars.npz') as arrays:
        assert (arrays['amount']==1234500).all() and (arrays['volume']==1234000000).all()
    meta = json.loads((out/'meta.json').read_text())
    assert meta['securities'][0]['display_name']=='保留名称'
    event = json.loads((out/'corporate.json').read_text())['distributions'][0]
    for key in ('record_date','ex_date','pay_date','share_available_date','implementation_announcement_date','cash_gross_per_share','bonus_ratio'):
        assert event[key]==parsed['actions'][0][key]
        assert key in event['sources'][0]['verified_claims']
    moved = tmp_path/'moved';shutil.copytree(out,moved)
    records = json.loads((moved/'evidence-index.json').read_text())['records']
    for record in records:
        assert not Path(record['local_path']).is_absolute()
        EvidenceRecord(**dict(record,local_path=str(moved/record['local_path'])))
    manifest = json.loads((moved/'manifest.json').read_text())
    assert all(sha256(moved/name)==expected for name,expected in manifest['files_sha256'].items())
    assert subprocess.run(cmd,cwd=ROOT,capture_output=True).returncode!=0
    body.write_text('{}')
    broken = subprocess.run(cmd[:-3]+[str(tmp_path/'broken'),'--workers','2'],cwd=ROOT,capture_output=True,text=True)
    assert broken.returncode!=0
