from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from lqw.store import Store, StoreError


class StoreContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'workspace'
        self.store = Store(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def test_actual_sqlite_and_defaults(self):
        self.assertGreaterEqual(sqlite3.sqlite_version_info, (3, 51, 3))
        settings = self.store.meta('settings')
        self.assertFalse(settings['schedule_enabled'])
        self.assertFalse(settings['ai_enabled'])
        self.assertEqual(settings['daily_time'], '21:30')

    def test_connection_closed_and_transaction_rollback(self):
        with self.store.connect() as connection:
            connection.execute('SELECT 1')
        with self.assertRaises(sqlite3.ProgrammingError):
            connection.execute('SELECT 1')
        with self.assertRaisesRegex(RuntimeError, 'intentional'):
            with self.store.connect() as connection:
                connection.execute("INSERT INTO meta VALUES('rollback_test','true')")
                raise RuntimeError('intentional')
        self.assertIsNone(self.store.meta('rollback_test'))

    def test_content_version_does_not_overwrite(self):
        first = self.store.add_document('strategy', {'name': 'A', 'value': 1}, 'fixed')
        self.assertEqual(self.store.add_document('strategy', {'value': 1, 'name': 'A'}, 'fixed'), first)
        with self.assertRaises(StoreError):
            self.store.add_document('strategy', {'name': 'A', 'value': 2}, 'fixed')
        self.assertEqual(self.store.get_document('fixed')['value'], 1)
        second = self.store.add_document('strategy', {'name': 'A', 'value': 2})
        self.assertNotEqual(first['id'], second['id'])

    def test_document_corruption_detected(self):
        document = self.store.add_document('strategy', {'a': 1})
        with self.store.connect() as db:
            db.execute('UPDATE documents SET payload=? WHERE id=?', ('{"a":2}', document['id']))
        with self.assertRaisesRegex(StoreError, '哈希'):
            self.store.get_document(document['id'])

    def test_idempotency_binds_kind_and_payload(self):
        one = self.store.enqueue('backtest', {'x': 1}, 'same')
        two = self.store.enqueue('backtest', {'x': 1}, 'same')
        self.assertEqual(one['id'], two['id'])
        with self.assertRaises(StoreError):
            self.store.enqueue('backtest', {'x': 2}, 'same')
        with self.assertRaises(StoreError):
            self.store.enqueue('other', {'x': 1}, 'same')
        self.assertEqual(len(self.store.tasks()), 1)

    def test_concurrent_claim_has_one_winner(self):
        item = self.store.enqueue('demo', {}, 'one')
        stores = [Store(self.root) for _ in range(4)]
        with ThreadPoolExecutor(max_workers=4) as executor:
            claimed = list(executor.map(lambda pair: pair[1].claim(f'w-{pair[0]}'), enumerate(stores)))
        winners = [task for task in claimed if task]
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0]['id'], item['id'])

    def test_cancelled_queued_task_cannot_be_claimed(self):
        item = self.store.enqueue('demo', {})
        cancelled = self.store.cancel(item['id'])
        self.assertEqual(cancelled['status'], 'cancelled')
        self.assertIsNone(self.store.claim('w'))

    def test_recovery_preserves_interruption_and_success(self):
        running = self.store.enqueue('demo', {}, 'running')
        self.store.claim('w')
        succeeded = self.store.enqueue('demo', {}, 'done')
        self.store.claim('w')
        self.store.update_task(succeeded['id'], status='succeeded', result={'id': 'result-1'})
        self.store.recover()
        self.assertEqual(self.store.task(running['id'])['status'], 'interrupted')
        self.assertEqual(self.store.task(succeeded['id'])['status'], 'succeeded')
        self.assertIsNone(self.store.claim('new-worker'))

    def test_file_hashes_immutable_and_symlinks_rejected(self):
        document = self.store.add_document('snapshot', {'x': 1})
        directory = self.root / 'snapshots' / 'fixture'
        directory.mkdir()
        path = directory / 'data.parquet'
        path.write_bytes(b'fixture bytes, not actual parquet')
        self.store.register_files(document['id'], directory)
        path.write_bytes(b'different fixture')
        with self.assertRaisesRegex(StoreError, '已变化'):
            self.store.register_files(document['id'], directory)
        link = directory / 'outside'
        link.symlink_to(Path(self.temp.name) / 'elsewhere')
        with self.assertRaisesRegex(StoreError, '符号链接'):
            self.store.register_files(document['id'], directory)

    def test_external_directory_rejected(self):
        document = self.store.add_document('snapshot', {})
        outside = Path(self.temp.name) / 'outside'
        outside.mkdir()
        with self.assertRaisesRegex(StoreError, '越出'):
            self.store.register_files(document['id'], outside)

    def test_backup_contains_transaction_and_integrity(self):
        self.store.add_document('strategy', {'x': 1}, 'strategy-1')
        destination = Path(self.temp.name) / 'copy.sqlite3'
        with self.store.freeze():
            self.store.backup(destination)
        connection = sqlite3.connect(destination)
        try:
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(connection.execute('SELECT id FROM documents').fetchone()[0], 'strategy-1')
        finally:
            connection.close()


class StoreAdmission(unittest.TestCase):
    def test_outdated_sqlite_creates_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'not-created'
            with patch('lqw.store.sqlite3.sqlite_version_info', (3, 50, 4)):
                with self.assertRaisesRegex(StoreError, 'SQLite'):
                    Store(root)
            self.assertFalse(root.exists())

    def test_unknown_schema_read_is_nonmutating(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / 'workspace.sqlite3'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)')
            db.execute("INSERT INTO meta VALUES('schema_version','999')")
            db.commit()
            db.close()
            original = path.read_bytes()
            with self.assertRaisesRegex(StoreError, '不兼容'):
                Store(root)
            self.assertEqual(path.read_bytes(), original)
            check = sqlite3.connect(path)
            try:
                self.assertEqual(check.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall(), [('meta',)])
            finally:
                check.close()
