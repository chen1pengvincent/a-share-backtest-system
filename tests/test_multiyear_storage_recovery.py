"""Reviewed storage recovery cannot erase unrelated stops or past usage."""
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from lqw import multiyear_provider as p


def prepare(db, tmp_path):
    policy = p.current_storage_policy(db)
    db.execute("INSERT INTO storage_failures VALUES(1,'actual-test-time','raw_storage_exhausted',?,'{}')", (policy['sha256'],))
    for provider in p.CAPS:
        db.execute("INSERT INTO stops VALUES(?,'*','raw_storage_exhausted')", (provider,))
    db.execute("INSERT INTO stops VALUES('tushare','dividend','permission_denied')")
    db.execute("INSERT INTO attempts VALUES(17,'tushare','daily','old',0,'failed',NULL)")
    db.commit()
    evidence = tmp_path / 'review.json'; evidence.write_bytes(p.canonical({'test': 'finite resources reviewed'}))
    refs = [{'path': evidence.name, 'sha256': p.digest(evidence.read_bytes())}]
    amended = {k: v for k, v in policy.items() if k != 'sha256'}
    amended.update(revision=2, previous_sha256=policy['sha256'], raw_storage_bytes=40_000_000_000, evidence_refs=refs)
    new = p.activate_storage_policy(db, amended)
    return dict(failure_id=1, policy_sha256=new['sha256'], reason='Test-only approved recovery', evidence_refs=refs, evidence_root=tmp_path)


def test_recovery_preserves_history_and_retry_never_clears_later_failure(tmp_path):
    with p.ledger(tmp_path / 'ledger') as (db, root):
        args = prepare(db, tmp_path)
        old = {t: [tuple(r) for r in db.execute('SELECT * FROM '+t)] for t in ('attempts','policy','cache','bodies','storage_failures')}
        result = p.resolve_storage_stop(db, **args)
        assert len(result['cleared_active_stops']) == 2
        assert [tuple(r) for r in db.execute('SELECT * FROM stops')] == [('tushare','dividend','permission_denied')]
        assert old == {t: [tuple(r) for r in db.execute('SELECT * FROM '+t)] for t in old}
        db.execute("INSERT INTO storage_failures VALUES(2,'later','raw_storage_exhausted',?,'{}')", (args['policy_sha256'],))
        db.execute("INSERT INTO stops VALUES('tushare','*','raw_storage_exhausted')"); db.commit()
        assert p.resolve_storage_stop(db, **args) == result
        assert db.execute("SELECT COUNT(*) FROM stops WHERE endpoint='*'").fetchone()[0] == 1
        assert db.execute('SELECT COUNT(*) FROM storage_stop_resolutions').fetchone()[0] == 1
        for sql in ('DELETE FROM storage_stop_resolutions', "UPDATE storage_stop_resolutions SET payload='{}'"):
            with pytest.raises(sqlite3.IntegrityError, match='IMMUTABLE'): db.execute(sql)


def test_recovery_rechecks_actual_space_and_is_atomic(tmp_path):
    with p.ledger(tmp_path / 'ledger') as (db, root):
        args = prepare(db, tmp_path)
        before = [tuple(r) for r in db.execute('SELECT * FROM stops')]
        with patch.object(p.shutil,'disk_usage',return_value=SimpleNamespace(free=1)):
            with pytest.raises(p.ProviderError, match='HEADROOM'): p.resolve_storage_stop(db, **args)
        assert not db.in_transaction
        assert before == [tuple(r) for r in db.execute('SELECT * FROM stops')]
        assert db.execute('SELECT COUNT(*) FROM storage_stop_resolutions').fetchone()[0] == 0


@pytest.mark.parametrize('mutation', ['file', 'policy', 'failure', 'path'])
def test_wrong_review_or_changed_failure_cannot_unlock(tmp_path, mutation):
    with p.ledger(tmp_path / 'ledger') as (db, root):
        args = prepare(db, tmp_path)
        if mutation == 'file': (tmp_path/'review.json').write_text('changed')
        elif mutation == 'policy': args['policy_sha256'] = '0'*64
        elif mutation == 'failure': args['failure_id'] = 10
        elif mutation == 'path': args['evidence_refs'] = [{'path':'../review.json','sha256':'0'*64}]
        with pytest.raises(p.ProviderError): p.resolve_storage_stop(db, **args)
        assert db.execute('SELECT COUNT(*) FROM stops').fetchone()[0] == 3
        assert db.execute('SELECT COUNT(*) FROM storage_stop_resolutions').fetchone()[0] == 0
