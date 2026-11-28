"""External request reconciliation retains its exactly-once count after a crash."""
import json
import sqlite3

import pytest

from lqw import multiyear_provider as provider
from scripts import v04_readiness_collect as collect


def fixture(tmp_path, monkeypatch):
    base = tmp_path / 'evidence'; base.mkdir()
    raw = tmp_path/'raw.json'; raw.write_text('{"code":0}')
    receipt = tmp_path/'receipt.json'; receipt.write_text('{"status":"accepted_empty"}')
    entry = {'external_attempt_key':'exact-one','api':'dividend','params':{'ts_code':'000001.SZ'},
        'limit':2000,'fields':'ts_code,end_date','status':'accepted_empty','acquired_at':'2026-10-23T02:00:00+00:00',
        'receipt_path':'receipt.json','receipt_file_sha256':collect.sha(receipt),
        'raw_path':'raw.json','raw_sha256':collect.sha(raw),'actual_attempt_count':1,'matched_shared_ledger_attempt_ids':[]}
    (base/'external-attempts-index.json').write_text(json.dumps({'errors':[],'unmatched_external_http_attempts':1,'entries':[entry]}))
    monkeypatch.setattr(collect,'ROOT',tmp_path);monkeypatch.setattr(collect,'BASE',base)
    original_ledger=provider.ledger
    monkeypatch.setattr(provider,'ledger',lambda: original_ledger(tmp_path/'ledger'))
    return base,tmp_path/'ledger'


def test_restart_completes_reserved_external_receipt_without_recount_or_report_overwrite(tmp_path,monkeypatch):
    base,ledger=fixture(tmp_path,monkeypatch)
    original=provider.body_ref
    monkeypatch.setattr(provider,'body_ref',lambda *args: (_ for _ in ()).throw(RuntimeError('interrupt before receipt')))
    with pytest.raises(RuntimeError):collect.reconcile()
    with sqlite3.connect(ledger/'budget.sqlite3') as db:
        assert db.execute('SELECT COUNT(*),SUM(receipt IS NULL) FROM attempts').fetchone()==(1,1)
    monkeypatch.setattr(provider,'body_ref',original)
    repaired=collect.reconcile()
    assert repaired['imported']==[] and repaired['completed_interrupted_imports']==[1]
    saved=(base/'external-attempts-ledger-reconciliation.json').read_bytes()
    retried=collect.reconcile()
    assert retried['already_counted']==[1]
    assert (base/'external-attempts-ledger-reconciliation.json').read_bytes()==saved
    with sqlite3.connect(ledger/'budget.sqlite3') as db:
        assert db.execute('SELECT COUNT(*),SUM(receipt IS NULL) FROM attempts').fetchone()==(1,0)


def test_receipt_written_before_db_commit_keeps_original_bytes(tmp_path,monkeypatch):
    base,ledger=fixture(tmp_path,monkeypatch)
    original=provider.finish
    def interrupted(db,root,attempt,receipt,**kwargs):
        receipt['finished_at']=provider.now()
        provider.budget_atomic(db,root/'receipts'/f'{attempt}.json',provider.canonical(receipt))
        raise RuntimeError('interrupt after receipt')
    monkeypatch.setattr(provider,'finish',interrupted)
    with pytest.raises(RuntimeError):collect.reconcile()
    raw=(ledger/'receipts/1.json').read_bytes()
    monkeypatch.setattr(provider,'finish',original)
    result=collect.reconcile()
    assert result['completed_interrupted_imports']==[1]
    assert (ledger/'receipts/1.json').read_bytes()==raw
