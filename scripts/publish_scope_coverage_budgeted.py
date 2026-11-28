"""Publish the final reviewed coverage report under a measured storage stage.

This command requires native services and collection to be stopped. It preserves
the existing report publisher, uses a frozen private input copy, and leaves an
unfinished durable stage on every failure after reservation.
"""
import argparse
from contextlib import closing, contextmanager
import fcntl
import hashlib
import json
import math
from pathlib import Path
import shutil
import sqlite3
import subprocess
import uuid
from unittest.mock import patch

from lqw.store import Store, canonical, digest
from lqw.detail_store import DetailReader, FORMAT, MAX_ROW_BYTES, MAX_MANIFEST_BYTES
from lqw.evidence import source_payload
from scripts import delivery_resources as resources
from scripts import publish_scope_coverage as publisher

BASE = Path(__file__).resolve().parents[1]
EVIDENCE = BASE / 'evidence/multiyear-research-20261011'
MAX_CONNECTIONS = 32
SQL_GROWTH_BYTES = 32 * 1024**2
SCHEMA_SQL, = [value for value in Store.__init__.__code__.co_consts
               if isinstance(value, str) and 'CREATE TABLE IF NOT EXISTS meta' in value]
ALLOWED_SQL = frozenset({
    "SELECT value FROM meta WHERE key='schema_version'",
    "INSERT OR IGNORE INTO meta VALUES('schema_version',?)",
    "INSERT OR IGNORE INTO meta VALUES('instance_id',?)",
    "INSERT OR IGNORE INTO meta VALUES('settings',?)",
    'BEGIN IMMEDIATE',
    'SELECT kind,payload_sha256 FROM documents WHERE id=?',
    'SELECT * FROM documents WHERE id=?',
    'INSERT INTO documents VALUES(?,?,?,?,?)',
    'INSERT OR IGNORE INTO documents VALUES(?,?,?,?,?)',
    'SELECT owner_id,size,sha256 FROM files WHERE path=?',
    'INSERT OR IGNORE INTO files VALUES(?,?,?,?)',
    'SELECT path,owner_id,size,sha256 FROM files WHERE owner_id=? ORDER BY path',
})
SCHEMA_QUERY = 'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name'


def expected_schema():
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript(SCHEMA_SQL)
        return db.execute(SCHEMA_QUERY).fetchall()


def require(test, message):
    if not test:
        raise ValueError(message)


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


class MeasuringSink:
    """Count and fingerprint the publisher's actual rows, without writing."""
    def __init__(self, root):
        self.tables, self.active = {}, {}

    def append(self, table, row):
        raw = (canonical(row) + '\n').encode('utf-8')
        require(len(raw) <= MAX_ROW_BYTES, 'MEASURED_ROW_TOO_LARGE')
        info = self.tables.setdefault(table, {'rows': 0, 'files': []})
        current = self.active.get(table)
        if current and (current['rows'] >= 50_000 or current['bytes'] + len(raw) > 16 * 1024**2):
            self.seal(table)
            current = None
        if current is None:
            current = {'path': f'{table}-{len(info["files"]):06d}.jsonl',
                       'rows': 0, 'bytes': 0, 'hash': hashlib.sha256()}
            self.active[table] = current
        current['rows'] += 1
        current['bytes'] += len(raw)
        current['hash'].update(raw)
        info['rows'] += 1

    def seal(self, table):
        current = self.active.pop(table)
        self.tables[table]['files'].append({key: current[key] for key in ('path', 'rows', 'bytes')}
                                          | {'sha256': current['hash'].hexdigest()})

    def finish(self):
        for table in list(self.active):
            self.seal(table)
        manifest = {'format': FORMAT, 'tables': self.tables}
        require(len(canonical(manifest).encode()) <= MAX_MANIFEST_BYTES, 'MEASURED_MANIFEST_TOO_LARGE')
        identity = digest(manifest)
        return {'detail_id': 'detail-' + identity, 'manifest_id': identity, 'tables': self.tables}

    def abort(self):
        pass


class MeasuringStore:
    def __init__(self, root):
        self.root, self.payload = root, None

    def publish_detail_files(self, detail_id):
        self.detail_id = detail_id

    def add_document(self, kind, payload, document_id):
        require(kind == 'scope_coverage' and payload['qualification_granted'] is False,
                'UNEXPECTED_SCOPE_DOCUMENT')
        self.payload = payload
        return {'id': document_id, **payload}


def measure_inputs(workspace, evidence_root, version):
    store, files = MeasuringStore(workspace), {}

    def source(_store, path, expected_sha, size):
        path = resources.safe_path(path, exists=True)
        require(path.is_relative_to(evidence_root) and path.stat().st_size == size
                and sha(path) == expected_sha, 'MEASURED_SOURCE_CHANGED')
        name = path.relative_to(evidence_root).as_posix()
        files[name] = {'bytes': size, 'sha256': expected_sha}
        return 'evidence-source-' + expected_sha

    # Only IO endpoints are replaced. The existing publisher still performs all
    # source-reference, qualification, CSV uniqueness and row construction checks.
    with patch.object(publisher, 'DetailSink', MeasuringSink), patch.object(publisher, '_copy_source', source):
        result = publisher.publish(store, evidence_root, version)
    refs = result['detail_refs']
    require(set(refs['tables']) == {'scope_years', 'scope_registry', 'scope_gaps', 'scope_security_years'},
            'UNEXPECTED_MEASURED_TABLES')
    require(len(files) <= 16, 'TOO_MANY_SCOPE_SOURCES')
    require(sum(len(table['files']) for table in refs['tables'].values()) <= 128, 'TOO_MANY_SCOPE_SHARDS')
    require(len(canonical(store.payload).encode()) <= 1024**2, 'SCOPE_SQL_PAYLOAD_TOO_LARGE')
    require(len(canonical({'format': FORMAT, 'tables': refs['tables']}).encode()) <= 1024**2,
            'DETAIL_SQL_PAYLOAD_TOO_LARGE')
    return {'source_files': files, 'source_bytes': sum(item['bytes'] for item in files.values()),
            'detail_bytes': sum(item['bytes'] for table in refs['tables'].values() for item in table['files']),
            'document_id': result['id'], 'payload': store.payload}


def workspace_state(workspace):
    database = workspace / 'workspace.sqlite3'
    require(database.is_file(), 'EXISTING_WORKSPACE_REQUIRED')
    wal = database.with_name(database.name+'-wal')
    require(not wal.exists() or wal.stat().st_size == 0, 'WORKSPACE_WAL_NOT_SETTLED')
    with database.open('rb') as stream:
        header = stream.read(100)
    require(header[:16] == b'SQLite format 3\x00' and header[18:20] == b'\x02\x02',
            'WORKSPACE_MUST_ALREADY_USE_WAL')
    # A clean WAL is mandatory: immutable reads cannot see outstanding frames.
    # This mode avoids the sidecar creation possible even with mode=ro.
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro&immutable=1', uri=True)) as db:
        require(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'WORKSPACE_DB_CORRUPT')
        schema = db.execute(SCHEMA_QUERY).fetchall()
        require(schema == expected_schema(), 'UNEXPECTED_WORKSPACE_SCHEMA')
        require(db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('queued','running')").fetchone()[0] == 0,
                'WORKSPACE_TASK_ACTIVE')
        page_count = db.execute('PRAGMA page_count').fetchone()[0]
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        documents = db.execute('SELECT id,kind,created_at,payload_sha256 FROM documents ORDER BY id').fetchall()
        for payload, checksum in db.execute('SELECT payload,payload_sha256 FROM documents'):
            require(hashlib.sha256(payload.encode()).hexdigest() == checksum, 'PRIOR_DOCUMENT_PAYLOAD_CHANGED')
        files = db.execute('SELECT path,owner_id,size,sha256 FROM files ORDER BY path').fetchall()
        meta = db.execute('SELECT * FROM meta ORDER BY key').fetchall()
        tasks = db.execute('SELECT * FROM tasks ORDER BY id').fetchall()
    physical = {p.name: p.stat().st_size for p in [database, database.with_name(database.name+'-wal'),
                database.with_name(database.name+'-shm')] if p.exists()}
    return {'page_count': page_count, 'page_size': page_size, 'schema': schema,
            'documents': documents, 'files': files, 'meta': meta, 'tasks': tasks, 'physical_bytes': physical}


class FetchOnlyCursor:
    def __init__(self, cursor):
        self.__cursor = cursor

    def fetchone(self):
        return self.__cursor.fetchone()

    def fetchall(self):
        return self.__cursor.fetchall()


class PublicationConnection:
    """Only the fixed publisher's SQL; no raw cursor or transaction escape."""
    def __init__(self, db):
        self.__db, self.__schema_seen, self.__used = db, False, False

    def execute(self, sql, parameters=()):
        require(sql in ALLOWED_SQL, 'SCOPE_SQL_NOT_ALLOWLISTED')
        require(all(type(value) in {str, int} for value in parameters), 'SCOPE_SQL_PARAMETER_TYPE')
        require(all(not isinstance(value, str) or len(value.encode()) <= 1024**2
                    for value in parameters), 'SCOPE_SQL_PARAMETER_TOO_LARGE')
        self.__used = True
        return FetchOnlyCursor(self.__db.execute(sql, parameters))

    def executescript(self, sql):
        require(sql == SCHEMA_SQL and not self.__schema_seen and not self.__used,
                'SCOPE_SQL_SCRIPT_NOT_ALLOWED')
        # Every schema object was compared byte-for-byte before yielding this
        # connection. The existing CREATE IF NOT EXISTS script is a no-op;
        # do not expose sqlite3.executescript's implicit commit mechanism.
        self.__schema_seen = True


def require_quiet():
    commands = subprocess.check_output(['/bin/ps', '-axo', 'pid=,command='], text=True).splitlines()
    for command in commands:
        if str(BASE) not in command and 'LocalQuantWorkbench' not in command and '-m lqw' not in command:
            continue
        require(not any(word in command for word in ('LocalQuantWorkbench', '-m lqw', 'scripts.collect_historical_',
                'scripts.resume_historical_market', 'monitor_native_v8.py', '--task task-')),
                'NATIVE_SERVICE_COLLECTION_OR_MONITOR_STILL_RUNNING')
    # No native service or worker may be alive for any workspace. Historical
    # task rows in unrelated stopped workspaces are not active processes; leave
    # those databases and their possibly unsettled WAL files untouched. The
    # target workspace's task rows are checked by workspace_state.


class BoundedStore(Store):
    """Same business writes, with explicit SQLite page and transaction limits."""
    def __init__(self, root, max_pages):
        self.max_pages, self.connection_count = max_pages, 0
        super().__init__(root)

    @contextmanager
    def connect(self):
        self.connection_count += 1
        require(self.connection_count <= MAX_CONNECTIONS, 'SCOPE_SQL_CONNECTION_BOUND')
        db = sqlite3.connect(self.path, timeout=30, cached_statements=0)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA synchronous=FULL')
            require(db.execute('PRAGMA journal_mode').fetchone()[0] == 'wal', 'SQL_JOURNAL_MODE_CHANGED')
            require(db.execute('PRAGMA max_page_count='+str(self.max_pages)).fetchone()[0] == self.max_pages,
                    'SCOPE_SQL_PAGE_BOUND')
            db.execute('PRAGMA cache_spill=OFF')
            require(db.execute('PRAGMA cache_spill').fetchone()[0] == 0, 'SQL_CACHE_SPILL_NOT_DISABLED')
            db.execute('PRAGMA temp_store=MEMORY')
            require([tuple(row) for row in db.execute(SCHEMA_QUERY).fetchall()] == expected_schema(),
                    'UNEXPECTED_WORKSPACE_SCHEMA')
            starts = 0

            def authorize(action, first, second, database, origin):
                nonlocal starts
                if action in {sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH, sqlite3.SQLITE_SAVEPOINT,
                              sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_CREATE_TEMP_TRIGGER}:
                    return sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_PRAGMA:
                    return sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_TRANSACTION and first == 'BEGIN':
                    starts += 1
                    if starts > 1:
                        return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            db.set_authorizer(authorize)
            with db:
                yield PublicationConnection(db)
        finally:
            db.close()


def verify_sources(root, inventory):
    for name, record in inventory.items():
        path = resources.safe_path(root / name, exists=True)
        require(path.stat().st_size == record['bytes'] and sha(path) == record['sha256'], 'FROZEN_SOURCE_CHANGED')


def verify_registered_files(workspace, records):
    for name, owner, size, checksum in records:
        path = resources.safe_path(workspace/name, exists=True)
        require(path.stat().st_size == size and sha(path) == checksum, 'REGISTERED_FILE_CHANGED')


def expected_records(measured):
    refs = measured['payload']['detail_refs']
    detail_id, folder = refs['detail_id'], 'research-details/' + refs['manifest_id']
    manifest = canonical({'format': FORMAT, 'tables': refs['tables']}).encode()
    docs = {measured['document_id']: ('scope_coverage', digest(measured['payload'])),
            detail_id: ('research_detail', digest(refs))}
    files = {(folder+'/manifest.json', detail_id, len(manifest), hashlib.sha256(manifest).hexdigest())}
    for table in refs['tables'].values():
        for entry in table['files']:
            files.add((folder+'/'+entry['path'], detail_id, entry['bytes'], entry['sha256']))
    for record in measured['source_files'].values():
        checksum, size = record['sha256'], record['bytes']
        identity = 'evidence-source-' + checksum
        payload = source_payload(checksum, size)
        docs[identity] = ('evidence_source', digest(payload))
        files.add((payload['path'], identity, size, checksum))
    return docs, files


def execute(workspace, evidence_root, version, prefix):
    require(sqlite3.sqlite_version == '3.53.4', 'SQLITE_BOUND_NOT_REVIEWED_FOR_THIS_VERSION')
    workspace = resources.safe_path(workspace, exists=True)
    require(workspace.parent == BASE / 'workspaces', 'WORKSPACE_OUTSIDE_PROJECT')
    evidence_root = resources.safe_path(evidence_root, exists=True)
    require(evidence_root == EVIDENCE, 'SCOPE_SOURCE_ROOT_CHANGED')
    prefix = resources.safe_path(prefix)
    require(prefix.parent == EVIDENCE and not any(prefix.parent.glob(prefix.name+'-*.json')), 'FRESH_RECEIPT_PREFIX_REQUIRED')
    require_quiet()
    before = workspace_state(workspace)
    verify_registered_files(workspace, before['files'])
    measured = measure_inputs(workspace, evidence_root, version)
    max_pages = before['page_count'] + math.ceil(SQL_GROWTH_BYTES / before['page_size'])
    database_bound = max_pages * before['page_size']
    # FULL synchronization can repeat the final frame to cross a sector
    # boundary. sqlite3SectorSize caps the sector at 65536 bytes.
    wal_padding_bound = 65536 + before['page_size'] + 24
    wal_bound = MAX_CONNECTIONS * (32 + max_pages * (before['page_size'] + 24) + wal_padding_bound)
    # SHM's page index is smaller than its corresponding WAL frames. Reserve an
    # entire additional WAL bound plus 1MiB, retaining all existing WAL/SHM bytes.
    sql_bound = database_bound + 2 * wal_bound + 1024**2
    total = 2 * measured['source_bytes'] + measured['detail_bytes'] + MAX_MANIFEST_BYTES + sql_bound + 32*1024**2
    resources.TEMPORARY.mkdir(parents=True, exist_ok=True)
    scratch = resources.TEMPORARY / ('scope-'+uuid.uuid4().hex)
    result_path = prefix.with_name(prefix.name+'-completed.json')
    stage_id, plan = resources.reserve('reviewed_scope_publication', [BASE/'workspaces', resources.TEMPORARY],
        total, total, {key: total for key in resources.CATEGORY_KEYS},
        {'workspace': str(workspace), 'version': version, 'measurement': measured,
         'database_before': {key: before[key] for key in ('page_count','page_size','physical_bytes')},
         'max_pages': max_pages, 'max_connections': MAX_CONNECTIONS, 'database_bound': database_bound,
         'wal_bound': wal_bound, 'wal_padding_per_transaction': wal_padding_bound,
         'sqlite_version': sqlite3.sqlite_version,
         'sqlite_bound_sources': ['https://raw.githubusercontent.com/sqlite/sqlite/version-3.53.4/src/pager.c',
                                  'https://raw.githubusercontent.com/sqlite/sqlite/version-3.53.4/src/wal.c'],
         'sql_and_shm_bound': sql_bound, 'private_source_copy': str(scratch)},
        prefix.with_name(prefix.name+'-preflight.json'))
    try:
        require_quiet()
        require(workspace_state(workspace) == before, 'WORKSPACE_CHANGED_AFTER_MEASUREMENT')
        scratch.mkdir(mode=0o700)
        for name, record in measured['source_files'].items():
            original, copied = evidence_root/name, scratch/name
            copied.parent.mkdir(parents=True, exist_ok=True)
            with original.open('rb') as source, copied.open('xb') as destination:
                count = 0
                for block in iter(lambda: source.read(1024**2), b''):
                    count += len(block)
                    require(count <= record['bytes'], 'SOURCE_GREW_DURING_COPY')
                    destination.write(block)
            copied.chmod(0o400)
        verify_sources(scratch, measured['source_files'])
        verify_sources(evidence_root, measured['source_files'])
        store = BoundedStore(workspace, max_pages)
        with store.freeze():
            result = publisher.publish(store, scratch, version)
            actual_payload = {key:value for key,value in result.items() if key not in {'id','kind','created_at'}}
            require(result['id'] == measured['document_id'] and actual_payload == measured['payload'], 'PUBLISHED_SCOPE_DIFFERS_FROM_MEASUREMENT')
            checked = DetailReader(workspace/'research-details', result['detail_refs']['detail_id']).verify()
            require(checked['tables'] == measured['payload']['detail_refs']['tables'], 'DETAIL_CONTENT_DIFFERS_FROM_MEASUREMENT')
            after = workspace_state(workspace)
            require(set(before['documents']) <= set(after['documents']) and set(before['files']) <= set(after['files']),
                    'PRIOR_IMMUTABLE_RECORD_CHANGED')
            expected_docs, expected_files = expected_records(measured)
            actual_docs = {identity: (kind, checksum) for identity, kind, created, checksum in after['documents']}
            require(set(actual_docs) == {row[0] for row in before['documents']} | set(expected_docs)
                    and all(actual_docs[identity] == value for identity, value in expected_docs.items()),
                    'PUBLISHED_DOCUMENT_SET_MISMATCH')
            require(set(after['files']) == set(before['files']) | expected_files, 'PUBLISHED_FILE_SET_MISMATCH')
            require(after['schema'] == before['schema'] and after['page_size'] == before['page_size']
                    and after['page_count'] <= max_pages, 'SQLITE_FINAL_BOUND_MISMATCH')
            require(after['meta'] == before['meta'] and after['tasks'] == before['tasks'], 'PRIOR_WORKSPACE_STATE_CHANGED')
            verify_registered_files(workspace, after['files'])
            verify_sources(scratch, measured['source_files'])
            verify_sources(evidence_root, measured['source_files'])
        shutil.rmtree(scratch)
        require_quiet()
        completed = resources.finish(stage_id, plan,
            {'document_id': result['id'], 'qualification_granted': False, 'version': version,
             'source_files': measured['source_files'], 'detail_refs': result['detail_refs'],
             'sql_connections': store.connection_count, 'old_documents_unchanged': True, 'old_files_unchanged': True,
             'private_copy_removed': not scratch.exists()}, result_path)
    except BaseException as exc:
        resources.write_evidence(prefix.with_name(prefix.name+'-failed.json'),
            {'stage_id': stage_id, 'status': 'failed; durable stage remains pending unless completion already committed',
             'error_type': type(exc).__name__, 'error': str(exc), 'private_source_copy': str(scratch)})
        raise
    return {'status': 'completed', 'document_id': result['id'], 'stage_id': stage_id, 'completion_evidence': completed}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--receipt-prefix', type=Path, required=True)
    args = parser.parse_args()
    with (EVIDENCE/'full-market-write.lock').open('a+b') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = execute(args.workspace, EVIDENCE, args.version, args.receipt_prefix)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
