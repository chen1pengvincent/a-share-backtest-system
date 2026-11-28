"""Measured reservations for the exact native import/export call chains.

All workspace raw files, including crash leftovers, share the durable barrier.
Native completion must identify the unique operation in the registered workspace.
Local sealing completes its own synchronous stage; external PID receipts cannot
release a reservation.
"""
import argparse
from contextlib import closing, contextmanager, ExitStack
import fcntl
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import zipfile

from lqw.data import canonical
from lqw.multiyear_provider import (active_storage_stages, begin_storage_stage,
    complete_storage_stage, current_storage_policy, digest, ledger, now, register_storage)

BASE = Path(__file__).resolve().parents[1]
EVIDENCE = BASE / 'evidence/multiyear-research-20261011'
RELEASE = BASE / 'releases/multiyear-research-20261011'
CATEGORY_KEYS = {'normalised_and_results': 'normalised_and_result_storage_bytes',
                 'temporary': 'temporary_bytes', 'backup': 'application_backup_bytes'}
OPERATIONS = {'native_input_import': 'daily_research', 'native_workspace_restore': 'import',
              'native_workspace_export': 'export'}


@contextmanager
def workspace_publish_guards():
    with ExitStack() as stack:
        for database in sorted((BASE / 'workspaces').glob('*/workspace.sqlite3')):
            safe_path(database, exists=True)
            lock = stack.enter_context((database.parent / '.publish.lock').open('a+b'))
            # Never wait holding budget.lock while a native task may need it.
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_hash(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def read_evidence(path):
    path = Path(path).resolve(strict=True)
    require(path.is_relative_to(EVIDENCE), 'EVIDENCE_OUTSIDE_PROJECT')
    raw = path.read_bytes()
    return path, json.loads(raw), {'path': path.relative_to(EVIDENCE).as_posix(), 'sha256': digest(raw)}


def safe_path(value, *, exists=False):
    path = Path(value)
    require(path.is_absolute() and path.resolve(strict=exists) == path and not path.is_symlink()
            and path.is_relative_to(BASE), 'UNSAFE_PROJECT_PATH')
    return path


def measure(roots, *, allow_app_links=False):
    files = {}
    for name in roots:
        root = safe_path(name)
        candidates = [root] if root.is_file() else root.rglob('*')
        for path in candidates:
            if path.is_symlink():
                apps = [parent for parent in path.parents if parent.suffix == '.app' and parent.is_relative_to(root)]
                require(allow_app_links and path.is_relative_to(BASE / 'releases') and bool(apps)
                        and path.resolve(strict=True).is_relative_to(apps[0]),
                        'RESOURCE_SYMLINK')
                # A package link consumes only the link itself. Its target is
                # counted at its real path; never traverse the link again.
                files[str(path)] = path.lstat().st_size
                continue
            if path.is_file():
                files[str(path)] = path.stat().st_size
    return {'bytes': sum(files.values()), 'file_count': len(files),
            'path_size_inventory_sha256': digest(canonical(files))}


def category_reading():
    """Categories follow real product paths and include new UUID destinations."""
    workspaces = BASE / 'workspaces'
    children = [p for p in workspaces.iterdir() if p.is_dir() and not p.is_symlink()]
    normal = [p / name for p in children for name in ('snapshots', 'research-details', 'workspace.sqlite3',
        'workspace.sqlite3-wal', 'workspace.sqlite3-shm', 'v04-inputs', 'v04-evidence')]
    normal += [p / 'historical-data' for p in children]
    # New phase-1 versions are retained derivations. Count their entire evidence
    # roots conservatively, including failed builds and acquisition receipts.
    normal += list((BASE / 'evidence').glob('phase1-data-*'))
    temporary = [p for p in children if p.name.startswith('.import-')]
    temporary += [p for w in children for p in w.glob('.export-*')]
    temporary += [p for w in children for p in (w / 'daily-inputs').glob('.multiyear-*')]
    temporary += [p for w in children for p in (w / 'historical-data').glob('.historical-*')]
    temporary += [p for w in children for p in w.glob('.v04-partition-*')]
    temporary += [p for w in children for p in (w / 'research-details').glob('.staging-*')]
    temporary += [RELEASE / 'temporary-validation']
    new_releases = sorted((BASE / 'releases').glob('v04-*'))
    temporary += [p / 'temporary-validation' for p in new_releases]
    temporary += [p / 'build-temporary' for p in new_releases]
    backup = [RELEASE, *new_releases] + [p / 'exports' for p in children]
    backup += [p for p in children if p.name.startswith('imported-')]
    roots = {'normalised_and_results': normal, 'temporary': temporary, 'backup': backup}
    return {key: {**measure([str(p) for p in paths], allow_app_links=key in {'backup', 'temporary'}), 'roots': [str(p) for p in paths]}
            for key, paths in roots.items()}


def bundle_inventory(path, expected_sha):
    manifest_path = path / 'manifest.json'
    require(file_hash(manifest_path) == expected_sha, 'BUNDLE_MANIFEST_CHANGED')
    manifest = json.loads(manifest_path.read_bytes())
    require(manifest['id'] == digest(canonical({k: v for k, v in manifest.items() if k != 'id'})), 'BUNDLE_ID_CHANGED')
    expected, expanded = {'manifest.json'}, manifest_path.stat().st_size
    for entry in manifest['files']:
        name = entry['path']; source = path / name
        require(name not in expected and not Path(name).is_absolute() and '..' not in Path(name).parts, 'UNSAFE_BUNDLE_MEMBER')
        require(source.resolve(strict=True) == source and source.is_file() and source.stat().st_size == entry['bytes']
                and file_hash(source) == entry['sha256'], 'BUNDLE_SOURCE_CHANGED')
        expected.add(name); expanded += entry['bytes']
    actual = set()
    for p in path.rglob('*'):
        require(not p.is_symlink(), 'BUNDLE_SYMLINK')
        if p.is_file(): actual.add(p.relative_to(path).as_posix())
    require(actual == expected, 'BUNDLE_INVENTORY_CHANGED')
    return expanded, len(expected), manifest


def workspace_inventory(path):
    with closing(sqlite3.connect((path / 'workspace.sqlite3').as_uri() + '?mode=ro', uri=True)) as db:
        files = db.execute('SELECT path,size,sha256 FROM files ORDER BY path').fetchall()
        docs = db.execute('SELECT id,kind,payload_sha256 FROM documents ORDER BY id').fetchall()
    for name, size, sha in files:
        source = safe_path(path / name, exists=True)
        require(source.is_relative_to(path) and source.stat().st_size == size and file_hash(source) == sha, 'WORKSPACE_SOURCE_CHANGED')
    return {'sha256': digest(canonical({'files': files, 'documents': docs})),
            'bytes': sum(row[1] for row in files) + (path / 'workspace.sqlite3').stat().st_size,
            'file_count': len(files) + 1}


def input_allocations(spec):
    inputs = spec['copy_inputs']
    require(type(inputs) is list and len(inputs) == 1, 'ONE_EXACT_COPY_INPUT_REQUIRED')
    item = inputs[0]
    operation = spec['operation']
    expected_kind = {'native_input_import': 'bundle', 'native_workspace_restore': 'workspace_archive',
                     'native_workspace_export': 'workspace'}.get(operation)
    require(expected_kind is not None and set(item) == {'kind', 'path', 'sha256', 'copies'}
            and item['kind'] == expected_kind and type(item['copies']) is int
            and item['copies'] == 1, 'COPY_CONTRACT_INVALID')
    path = safe_path(item['path'], exists=True)
    require(type(item['sha256']) is str and len(item['sha256']) == 64, 'COPY_IDENTITY_REQUIRED')
    database_copy_bytes = 0
    if expected_kind == 'bundle':
        expanded, count, _ = bundle_inventory(path, item['sha256'])
    elif expected_kind == 'workspace_archive':
        require(path.is_file() and file_hash(path) == item['sha256'], 'WORKSPACE_ARCHIVE_CHANGED')
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
            require(len({m.filename for m in members}) == len(members)
                    and all(not m.is_dir() and not Path(m.filename).is_absolute() and '..' not in Path(m.filename).parts for m in members),
                    'UNSAFE_WORKSPACE_ARCHIVE')
            expanded, count = sum(m.file_size for m in members), len(members)
            database_copy_bytes = 2 * sum(m.file_size for m in members if m.filename == 'workspace.sqlite3')
    else:
        require(path == safe_path(spec['workspace'], exists=True), 'EXPORT_WORKSPACE_MISMATCH')
        record = workspace_inventory(path)
        require(record['sha256'] == item['sha256'], 'WORKSPACE_DOCUMENT_GRAPH_CHANGED')
        expanded, count = record['bytes'], record['file_count']
        database_copy_bytes = 2 * (path / 'workspace.sqlite3').stat().st_size
    allowance = 32 * 1024**2 + count * 1024
    reserved = (expanded + database_copy_bytes + allowance) * item['copies']
    categories = {key: 0 for key in CATEGORY_KEYS}
    categories['temporary'] = reserved
    if operation in {'native_workspace_restore', 'native_workspace_export'}:
        categories['backup'] = reserved
    elif operation == 'native_input_import':
        categories['normalised_and_results'] = reserved
    allocation = {**item, 'expanded_bytes': expanded, 'additional_database_copy_bytes': database_copy_bytes,
                  'metadata_allowance_bytes': allowance, 'reserved_bytes': reserved}
    return [allocation], reserved, categories


def task_matches(task, kind, source):
    if task['kind'] != kind:
        return False
    payload = json.loads(task['payload'])
    return kind == 'export' or Path(payload.get('path', '')).resolve() == source


def terminal_evidence(spec, task_id, began_at):
    require(spec['operation'] in OPERATIONS, 'LOCAL_SEAL_MUST_COMPLETE_IN_ITS_OWN_SYNCHRONOUS_PROCESS')
    workspace = safe_path(spec['workspace'], exists=True)
    require(workspace.parent == BASE / 'workspaces', 'WORKSPACE_OUTSIDE_DECLARED_PARENT')
    kind = OPERATIONS[spec['operation']]
    source = safe_path(spec['copy_inputs'][0]['path'], exists=True)
    candidates = []
    for database in (BASE / 'workspaces').glob('*/workspace.sqlite3'):
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            active = db.execute("SELECT id FROM tasks WHERE status IN ('queued','running')").fetchall()
            require(not active, 'WORKSPACE_WRITER_STILL_ACTIVE')
            if database.parent == workspace:
                tasks = [dict(row) for row in db.execute('SELECT id,kind,status,created_at,updated_at,payload,result,error FROM tasks WHERE created_at>=?', (began_at,)).fetchall()]
                candidates = [t for t in tasks if task_matches(t, kind, source)]
    require(len(candidates) == 1 and candidates[0]['id'] == task_id, 'TASK_NOT_UNIQUE_BOUND_STAGE_OPERATION')
    task = candidates[0]
    require(task['status'] in {'succeeded', 'failed', 'blocked', 'cancelled', 'interrupted'}, 'TASK_NOT_TERMINAL')
    processes = subprocess.check_output(['/bin/ps', '-axo', 'pid=,command='], text=True)
    require(not any('--task ' + task_id in line for line in processes.splitlines()), 'NATIVE_TASK_PROCESS_STILL_RUNNING')
    input_allocations(spec)  # Verify original bytes again before releasing anything.
    result = json.loads(task['result']) if task['result'] else {}
    item = spec['copy_inputs'][0]
    if task['status'] == 'succeeded':
        if kind == 'daily_research':
            manifest = json.loads((source / 'manifest.json').read_bytes())
            require(result.get('daily_input_id') == 'multiyear-input-' + manifest['id'], 'TASK_INPUT_RESULT_MISMATCH')
            bundle_inventory(workspace / 'daily-inputs' / manifest['id'], item['sha256'])
        elif kind == 'import':
            require(result.get('archive_sha256') == item['sha256'], 'TASK_ARCHIVE_RESULT_MISMATCH')
            target = safe_path(result.get('path', ''), exists=True)
            require(target.parent == workspace.parent and target.name.startswith('imported-'), 'UNCOUNTED_RESTORED_WORKSPACE')
            workspace_inventory(target)
        else:
            target = safe_path(result.get('path', ''), exists=True)
            require(target.parent == workspace / 'exports' and file_hash(target) == result.get('sha256'), 'EXPORT_RESULT_MISMATCH')
    return {'kind': 'native_terminal_task', 'workspace': str(workspace), 'task_id': task_id,
            'status': task['status'], 'updated_at': task['updated_at'], 'task_record_sha256': digest(canonical(task))}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('begin', 'complete'))
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--registration', type=Path,
                        default=EVIDENCE / 'resource-storage-registration-v2.json')
    parser.add_argument('--stage-id')
    parser.add_argument('--task-id')
    args = parser.parse_args()
    _, spec, spec_ref = read_evidence(args.spec)
    require(spec['operation'] in OPERATIONS, 'UNSUPPORTED_STORAGE_OPERATION')
    workspace = safe_path(spec['workspace'], exists=True)
    require(workspace.parent == BASE / 'workspaces', 'WORKSPACE_OUTSIDE_DECLARED_PARENT')
    raw_roots = [str(BASE / 'workspaces')]
    output = safe_path(args.output)
    require(output.is_relative_to(EVIDENCE) and not output.exists() and output.parent.is_dir(), 'APPEND_ONLY_EVIDENCE_OUTPUT_REQUIRED')
    for ref in spec['evidence_refs']:
        _, _, actual = read_evidence(EVIDENCE / ref['path'])
        require(actual == ref, 'STAGE_SOURCE_EVIDENCE_CHANGED')
    _, registration, registration_ref = read_evidence(args.registration)
    with ledger() as (db, root), workspace_publish_guards():
        policy = current_storage_policy(db)
        require(registration_ref in policy['evidence_refs'], 'ACTIVE_POLICY_DOES_NOT_BIND_OPERATIONAL_BUDGET')
        readings = category_reading()
        if args.action == 'begin':
            require(args.stage_id is None and not active_storage_stages(db), 'EXISTING_STAGE_MUST_BE_RECONCILED')
            for database in (BASE / 'workspaces').glob('*/workspace.sqlite3'):
                with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as workspace_db:
                    require(workspace_db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('queued','running')").fetchone()[0] == 0,
                            'WORKSPACE_WRITER_STILL_ACTIVE')
            measure(raw_roots)
            for directory in raw_roots:
                db.execute('INSERT OR IGNORE INTO storage_roots VALUES(?)', (directory,))
            db.commit()
            register_storage(db, root, raw_roots[-1], force=True)
            allocations, reserved, categories = input_allocations(spec)
            value = {'schema_version': 'lqw-local-storage-stage-v1', 'created_at': now(),
                'operation': spec['operation'], 'policy_sha256': policy['sha256'],
                'raw_copy_roots': raw_roots, 'additional_raw_bytes': reserved, 'peak_additional_disk_bytes': reserved,
                'categories': {key: {'used_bytes': readings[key]['bytes'], 'additional_bytes': categories[key],
                                    'cap_bytes': registration['after'][budget_key]} for key, budget_key in CATEGORY_KEYS.items()},
                'evidence_refs': [spec_ref, registration_ref, *spec['evidence_refs']]}
            identity = begin_storage_stage(db, value)
            report = {'stage_id': identity, 'plan': value, 'input_allocations': allocations,
                      'before_category_measurements': readings, 'status': 'reserved_before_operation', 'at': now()}
        else:
            active = active_storage_stages(db)
            require(args.stage_id in active and spec_ref in active[args.stage_id]['evidence_refs'], 'ACTIVE_STAGE_SPEC_MISMATCH')
            value = active[args.stage_id]
            terminal = terminal_evidence(spec, args.task_id, value['created_at'])
            verification = {'operation_finished': True, 'raw_roots_reconciled': value['raw_copy_roots'],
                'category_measurements': {key: row['bytes'] for key, row in readings.items()},
                'evidence_refs': [spec_ref], 'terminal_operation': terminal}
            complete_storage_stage(db, args.stage_id, verification, evidence_root=EVIDENCE)
            report = {'stage_id': args.stage_id, 'verification': verification,
                      'after_category_measurements': readings, 'status': 'reconciled_after_operation', 'at': now(),
                      'artifacts_bytes': db.execute('SELECT COALESCE(SUM(size),0) FROM artifacts').fetchone()[0]}
    with output.open('xb') as stream:
        stream.write(canonical(report))
    print(json.dumps({'output': str(output), 'stage_id': report['stage_id'], 'status': report['status']}))


if __name__ == '__main__':
    main()
