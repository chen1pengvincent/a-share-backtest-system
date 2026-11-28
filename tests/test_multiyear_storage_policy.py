"""Resource amendments retain usage and fail before network/credential access."""
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from lqw import multiyear_provider as p
from lqw.data import canonical


def amendment(db, **changes):
    old = p.current_storage_policy(db)
    value = {k: v for k, v in old.items() if k != 'sha256'}
    value.update(revision=old['revision'] + 1, previous_sha256=old['sha256'],
                 raw_storage_bytes=40_000_000_000, minimum_free_disk_bytes=32 * 1024**3,
                 reason='Test fixture: preserve all copies and reserve OS headroom')
    value.update(changes)
    return value


@pytest.fixture
def ledger(tmp_path):
    with p.ledger(tmp_path / 'ledger') as (db, root):
        yield db, root


def test_real_usage_and_stops_survive_amendment_and_reopen(ledger):
    db, root = ledger
    db.execute("INSERT INTO attempts VALUES(17,'tushare','daily','prior',0,'failed',NULL)")
    db.execute("INSERT INTO cache VALUES('frozen','receipts/frozen.json')")
    db.execute("INSERT INTO stops VALUES('tushare','daily','permission_denied')")
    db.commit()
    before = {table: db.execute('SELECT * FROM ' + table).fetchall()
              for table in ('attempts', 'cache', 'stops', 'policy')}
    old = p.current_storage_policy(db)
    with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)):
        new = p.activate_storage_policy(db, amendment(db))
    assert new['revision'] == 2 and new['previous_sha256'] == old['sha256']
    assert new['raw_storage_bytes'] == 40_000_000_000
    assert all(db.execute('SELECT * FROM ' + table).fetchall() == rows for table, rows in before.items())
    assert json.loads(db.execute('SELECT payload FROM storage_policy_history WHERE revision=1').fetchone()[0]) == p.initial_storage_policy()
    with pytest.raises(p.ProviderError, match='PERSISTENT_STOP'):
        p.reserve(db, 'tushare', 'daily', 'still_denied')
    # A second read-only connection establishes durable commit, without nesting locks.
    with sqlite3.connect((root / 'budget.sqlite3').as_uri() + '?mode=ro', uri=True) as reread:
        assert p.current_storage_policy(reread) == new


@pytest.mark.parametrize('mutation', [
    {'revision': 3}, {'revision': 2.0}, {'previous_sha256': '0' * 64},
    {'programme_sha256': '0' * 64}, {'request_caps': {'tushare': 30001, 'akshare': 15000}},
    {'raw_storage_bytes': 12_000_000_000}, {'raw_storage_bytes': True},
    {'minimum_free_disk_bytes': -1}, {'accounting': 'sha_dedup'},
    {'reason': ''}, {'evidence_refs': []}, {'evidence_refs': [{'path': 'x', 'sha256': 'bad'}]},
    {'unreviewed_field': True},
])
def test_invalid_amendment_cannot_change_active_policy(ledger, mutation):
    db, _ = ledger
    before = p.current_storage_policy(db)
    with pytest.raises(p.ProviderError):
        p.activate_storage_policy(db, amendment(db, **mutation))
    assert p.current_storage_policy(db) == before
    assert db.execute('SELECT COUNT(*) FROM storage_policy_history').fetchone()[0] == 1
    assert db.execute('SELECT COUNT(*) FROM stops').fetchone()[0] == 0


def test_insufficient_headroom_rolls_back_amendment_without_losing_history(ledger):
    db, _ = ledger
    before = p.current_storage_policy(db)
    with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=31 * 1024**3)):
        with pytest.raises(p.ProviderError, match='HEADROOM'):
            p.activate_storage_policy(db, amendment(db))
    assert p.current_storage_policy(db) == before
    assert db.execute('SELECT COUNT(*) FROM storage_policy_history').fetchone()[0] == 1
    assert db.execute('SELECT COUNT(*) FROM stops').fetchone()[0] == 0


def test_history_update_delete_and_invalid_head_cannot_silently_revert_limit(ledger):
    db, _ = ledger
    for sql in ('DELETE FROM storage_policy_history', "UPDATE storage_policy_history SET sha256='bad'"):
        with pytest.raises(sqlite3.IntegrityError, match='IMMUTABLE'):
            db.execute(sql)
    row = tuple(db.execute('SELECT * FROM storage_policy_history').fetchone())
    with pytest.raises(sqlite3.IntegrityError, match='IMMUTABLE'):
        db.execute('INSERT OR REPLACE INTO storage_policy_history VALUES(?,?,?)', row)
    db.execute("UPDATE storage_policy_state SET sha256='bad'")
    db.commit()
    with pytest.raises(p.ProviderError, match='HEAD_MISMATCH'):
        p.check_space(db, 0)


@pytest.mark.parametrize('reason', ['size', 'headroom'])
def test_exhaustion_stops_before_a_reservation_or_network(ledger, reason):
    db, _ = ledger
    with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)):
        p.activate_storage_policy(db, amendment(db))
    if reason == 'size':
        db.execute("INSERT INTO artifacts VALUES('/test-frozen-source',39990000000)")
        db.commit()
    free = 32 * 1024**3 + 1 if reason == 'headroom' else 100 * 1024**3
    with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=free)):
        with pytest.raises(p.ProviderError, match='STORAGE|HEADROOM'):
            p.reserve(db, 'tushare', 'daily', 'must_not_send')
    assert db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0] == 0
    assert db.execute('SELECT COUNT(*) FROM stops').fetchone()[0] == 2


def test_negative_reservation_and_reduced_free_space_policy_are_rejected(ledger):
    db, _ = ledger
    with pytest.raises(p.ProviderError, match='INVALID_STORAGE'):
        p.check_space(db, -1)
    with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)):
        first = p.activate_storage_policy(db, amendment(db))
        with pytest.raises(p.ProviderError, match='HISTORY_INVALID'):
            p.activate_storage_policy(db, amendment(db, raw_storage_bytes=41_000_000_000,
                                                   minimum_free_disk_bytes=0))
    assert p.current_storage_policy(db) == first


def test_storage_failure_does_not_erase_prior_rate_or_permission_reason(ledger):
    db, _ = ledger
    db.execute("INSERT INTO stops VALUES('tushare','*','http_429')")
    db.commit()
    with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)):
        new = p.activate_storage_policy(db, amendment(db))
    with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=1)):
        with pytest.raises(p.ProviderError, match='HEADROOM'):
            p.reserve(db, 'akshare', 'public_test', 'blocked_before_network')
    stops = dict(db.execute('SELECT provider,reason FROM stops'))
    assert stops == {'tushare': 'http_429', 'akshare': 'disk_headroom_exhausted'}
    event = db.execute('SELECT reason,policy_sha256 FROM storage_failures').fetchone()
    assert tuple(event) == ('disk_headroom_exhausted', new['sha256'])


def test_activation_retry_is_idempotent_and_does_not_clear_stops(ledger):
    db, _ = ledger
    value = amendment(db)
    with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)):
        first = p.activate_storage_policy(db, value)
        assert p.activate_storage_policy(db, value) == first
    assert db.execute('SELECT COUNT(*) FROM storage_policy_history').fetchone()[0] == 2


def test_activation_rejects_outer_transaction_without_touching_caller_write(ledger):
    db, _ = ledger
    value = amendment(db)
    before = p.current_storage_policy(db)
    db.execute("INSERT INTO attempts VALUES(17,'tushare','daily','pending',0,'failed',NULL)")
    with pytest.raises(p.ProviderError, match='CLEAN_TRANSACTION'):
        p.activate_storage_policy(db, value)
    assert db.in_transaction
    assert db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0] == 1
    assert p.current_storage_policy(db) == before
    db.rollback()


def test_commit_lock_failure_cannot_activate_later_when_reader_releases(ledger):
    db, root = ledger
    before = p.current_storage_policy(db)
    db.execute('PRAGMA busy_timeout=0')
    reader = sqlite3.connect((root / 'budget.sqlite3').as_uri() + '?mode=ro', uri=True)
    try:
        reader.execute('BEGIN')
        reader.execute('SELECT * FROM storage_policy_history').fetchall()
        with patch.object(p.shutil, 'disk_usage', return_value=SimpleNamespace(free=100 * 1024**3)):
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                p.activate_storage_policy(db, amendment(db))
        assert not db.in_transaction
        assert p.current_storage_policy(db) == before
        reader.rollback()
        db.commit()
        assert p.current_storage_policy(reader) == before
        assert db.execute('SELECT COUNT(*) FROM storage_policy_history').fetchone()[0] == 1
    finally:
        reader.close()


@pytest.mark.parametrize('value', [None, [], 2, 'invalid'])
def test_invalid_policy_object_is_rejected_without_state_change(ledger, value):
    db, _ = ledger
    before = p.current_storage_policy(db)
    with pytest.raises(p.ProviderError, match='INVALID_OBJECT'):
        p.activate_storage_policy(db, value)
    assert p.current_storage_policy(db) == before
    assert not db.in_transaction
