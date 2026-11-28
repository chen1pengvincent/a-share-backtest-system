"""Independent resource recovery must preserve provider failures and all usage."""
from pathlib import Path

import pytest

from lqw import multiyear_provider as provider


def amended_ledger(db, root):
    before = provider.current_storage_policy(db)
    db.execute("INSERT INTO storage_failures VALUES(1,'first','raw_storage_exhausted',?,'{}')", (before['sha256'],))
    db.execute("INSERT INTO stops VALUES('akshare','*','raw_storage_exhausted')")
    db.execute("INSERT INTO stops VALUES('tushare','*','credential_invalid')")
    db.execute("INSERT INTO stops VALUES('akshare','endpoint','permission_denied')")
    db.execute("INSERT INTO attempts VALUES(10,'tushare','daily','old-failed',0,'failed',NULL)")
    db.execute("INSERT INTO attempts VALUES(11,'akshare','old','old-unknown',0,'reserved_outcome_unknown',NULL)")
    db.commit()
    evidence = root / 'independent-review.json'
    evidence.write_bytes(provider.canonical({'scope': 'synthetic finite storage recovery only'}))
    references = [{'path': evidence.name, 'sha256': provider.digest(evidence.read_bytes())}]
    amended = {key: value for key, value in before.items() if key != 'sha256'}
    amended.update(revision=2, previous_sha256=before['sha256'], raw_storage_bytes=40_000_000_000,
                   evidence_refs=references)
    policy = provider.activate_storage_policy(db, amended)
    return dict(failure_id=1, policy_sha256=policy['sha256'], reason='Independent synthetic reviewed amendment',
                evidence_refs=references, evidence_root=root)


def test_global_credentials_and_original_failed_requests_survive_storage_recovery(tmp_path):
    with provider.ledger(tmp_path / 'same-ledger') as (db, root):
        args = amended_ledger(db, tmp_path)
        history = {name: [tuple(row) for row in db.execute('SELECT * FROM ' + name)]
                   for name in ('policy', 'attempts', 'cache', 'bodies', 'storage_failures', 'storage_policy_history')}
        ledger_path = Path(db.execute('PRAGMA database_list').fetchone()[2])
        result = provider.resolve_storage_stop(db, **args)
        assert result['cleared_active_stops'] == [{'provider': 'akshare', 'endpoint': '*', 'reason': 'raw_storage_exhausted'}]
        assert [tuple(row) for row in db.execute('SELECT * FROM stops ORDER BY provider')] == [
            ('akshare', 'endpoint', 'permission_denied'), ('tushare', '*', 'credential_invalid')]
        assert history == {name: [tuple(row) for row in db.execute('SELECT * FROM ' + name)] for name in history}
        assert Path(db.execute('PRAGMA database_list').fetchone()[2]) == ledger_path
        assert ledger_path.parent == root
        with pytest.raises(provider.ProviderError, match='PERSISTENT_STOP'):
            provider.reserve(db, 'tushare', 'daily', 'old-failed')
        assert db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0] == 2


def test_recovery_rescans_existing_registered_root_before_releasing_stop(tmp_path):
    with provider.ledger(tmp_path / 'same-ledger') as (db, root):
        args = amended_ledger(db, tmp_path)
        external = tmp_path / 'retained-output'
        external.mkdir()
        provider.register_storage(db, root, external)
        sparse = external / 'new-copy.bin'
        # A sparse file tests the real logical-path budget without consuming 40 GB.
        with sparse.open('wb') as handle:
            handle.truncate(40_000_000_001)
        before = [tuple(row) for row in db.execute('SELECT * FROM stops ORDER BY provider')]
        with pytest.raises(provider.ProviderError, match='RAW_STORAGE_BUDGET_EXHAUSTED'):
            provider.resolve_storage_stop(db, **args)
        assert [tuple(row) for row in db.execute('SELECT * FROM stops ORDER BY provider')] == before
        assert db.execute('SELECT size FROM artifacts WHERE path=?', (str(sparse),)).fetchone()[0] == sparse.stat().st_size
        assert db.execute('SELECT COUNT(*) FROM storage_stop_resolutions').fetchone()[0] == 0
        assert db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0] == 2
        assert db.execute('SELECT COUNT(*) FROM storage_failures').fetchone()[0] == 1
        assert not db.in_transaction
