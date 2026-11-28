"""Recheck an actual restored workspace without a second large data copy.

The archive's original SQLite database remains authoritative. Existing restored
files are read under publication locks by the unchanged product validator.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import subprocess
import tempfile
import unicodedata
import zipfile

from lqw import migration
from lqw.store import canonical, digest
from scripts import delivery_resources as resources

BASE = Path(__file__).resolve().parents[1]
EVIDENCE = BASE / 'evidence/multiyear-research-20261011'
SCOPES = {'pingan', 'shsz', 'star', 'large_input'}
DRIVER_SHA = 'e9ade2e7a88f77f7e3bd11bba25e6da23cfe8e1698730deaafe3b983b809f69d'
HELPER_SHA = 'da596ac4c96104f8c2fea0e5fd06bbe2cddbe2130b42e48c448bf044d0b49c99'
SOURCE_SHA = 'fbf4646adf157e1d18fe7bd63241d4f81b025e3cf2440b5225e3cf6040b32cfc'
EXE_SHA = 'ddbc92d6a87654690bb1042d2b2c3d6e969bde2dffbddea652152e9900bdeaf6'
MAX_EVIDENCE = 64 * 1024**2
MAX_DATABASE = 512 * 1024**2
MAX_SCAN_MEMBER = 256 * 1024**2
INSTALLED_EXECUTABLE = Path('/Applications/Local Quant Workbench.app/Contents/MacOS/LocalQuantWorkbench')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprint(path):
    with path.open('rb') as stream:
        value = hashlib.file_digest(stream, 'sha256').hexdigest()
    return {'bytes': path.stat().st_size, 'sha256': value}


def exact(left, right):
    return canonical(left) == canonical(right)


def controlled(path, root=BASE):
    path = resources.safe_path(Path(path), exists=True)
    require(path.is_relative_to(root), 'RESTORE_EVIDENCE_PATH_OUTSIDE_ROOT')
    return path


def bound_path(name):
    path = Path(name)
    if path == INSTALLED_EXECUTABLE:
        require(path.resolve(strict=True) == path and not path.is_symlink() and path.is_file(),
                'RESTORE_BOUND_EXECUTABLE_PATH_UNSAFE')
        return path
    return controlled(path)


def archive_metadata(path):
    """Bound all sizes and validate the original transport envelope, read-only."""
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        require(0 < len(members) <= migration.MAX_FILES, 'RESTORE_ARCHIVE_MEMBER_LIMIT')
        seen, expanded = set(), 0
        for member in members:
            name = migration._safe_name(member.filename)
            normalized = unicodedata.normalize('NFC', name).casefold()
            require(normalized not in seen and not member.is_dir() and not member.flag_bits & 1,
                    'RESTORE_ARCHIVE_DUPLICATE_DIRECTORY_OR_ENCRYPTED')
            seen.add(normalized)
            require(stat.S_IFMT(member.external_attr >> 16) in (0, stat.S_IFREG), 'RESTORE_ARCHIVE_SPECIAL_MEMBER')
            require(0 <= member.file_size <= MAX_SCAN_MEMBER or name == 'workspace.sqlite3',
                    'RESTORE_ARCHIVE_SCAN_MEMBER_TOO_LARGE')
            expanded += member.file_size
        require(expanded <= migration.MAX_EXPANDED, 'RESTORE_ARCHIVE_EXPANDED_LIMIT')
        info = archive.getinfo('manifest.json')
        require(info.file_size <= migration.MAX_MANIFEST, 'RESTORE_ARCHIVE_MANIFEST_LIMIT')
        raw = archive.read(info)
        manifest = migration._decode(raw)
        require(isinstance(manifest, dict) and manifest.get('format') == migration.FORMAT
                and manifest.get('schema_version') == migration.SCHEMA_VERSION
                and manifest.get('app_version') in migration.READABLE_APP_VERSIONS,
                'RESTORE_ARCHIVE_FORMAT')
        migration._no_credentials(manifest)
        require(manifest.get('credentials_included') is False and manifest.get('schedule_enabled') is False,
                'RESTORE_ARCHIVE_SECRET_OR_AUTOMATION_BOUNDARY')
        migration._build_manifest(manifest.get('source_build_manifest'))
        files = manifest.get('files')
        require(isinstance(files, list) and files and all(isinstance(x, dict) for x in files),
                'RESTORE_ARCHIVE_FILE_LIST')
        names = [migration._safe_name(x.get('path')) for x in files]
        require(len(names) == len(set(names)) and 'manifest.json' not in names
                and 'workspace.sqlite3' in names and set(names) | {'manifest.json'} == {m.filename for m in members},
                'RESTORE_ARCHIVE_INVENTORY')
        for entry in files:
            name = entry['path']
            require(name == 'workspace.sqlite3' or name.startswith(('snapshots/', 'collections/',
                    'research-details/', 'evidence-sources/', 'daily-inputs/')), 'RESTORE_ARCHIVE_UNKNOWN_MEMBER')
            require(type(entry.get('size')) is int and entry['size'] == archive.getinfo(name).file_size
                    and migration._sha256(entry.get('sha256')), 'RESTORE_ARCHIVE_MEMBER_IDENTITY')
        database = next(x for x in files if x['path'] == 'workspace.sqlite3')
        require(0 < database['size'] <= MAX_DATABASE, 'RESTORE_ARCHIVE_DATABASE_LIMIT')
    return {'manifest': manifest, 'manifest_sha256': hashlib.sha256(raw).hexdigest(),
            'file_inventory_sha256': digest(files), 'database': database,
            'expanded_bytes': expanded, 'member_count': len(members)}


def prepare(path, report_path, report_sha, config_path, expected_build):
    path = controlled(path)
    report_path = controlled(report_path, EVIDENCE)
    config_path = controlled(config_path, EVIDENCE)
    require(report_path.stat().st_size <= MAX_EVIDENCE and config_path.stat().st_size <= MAX_EVIDENCE,
            'RESTORE_REPORT_SIZE_LIMIT')
    require(fingerprint(report_path)['sha256'] == report_sha, 'RESTORE_REPORT_SHA_MISMATCH')
    report = migration._decode(report_path.read_bytes())
    require(report.get('schema') == 'independent-v9-final-restore-four-scope-review-v2'
            and report.get('status') == 'passed_with_scope_limits'
            and report.get('driver_sha256') == DRIVER_SHA and report.get('helper_sha256') == HELPER_SHA
            and report.get('source_sha256') == SOURCE_SHA == expected_build['source_sha256']
            and report.get('executable_sha256') == EXE_SHA, 'RESTORE_REVIEW_NOT_APPROVED_VERSION')
    require(report.get('checks') and all(x.get('status') == 'passed' for x in report['checks']),
            'RESTORE_REVIEW_HAS_FAILED_CHECKS')
    bound = report['files_read_and_bound']
    require(isinstance(bound, dict) and 0 < len(bound) <= 100000, 'RESTORE_BOUND_INVENTORY_INVALID')
    retained = {str(report_path): fingerprint(report_path)}
    # The review's complete evidence set is part of its claim, including raw
    # saved payloads that are not decoded again below. Do not retain a subset.
    for name, identity in bound.items():
        require(isinstance(identity, dict) and set(identity) == {'bytes', 'sha256'}
                and type(identity['bytes']) is int and identity['bytes'] >= 0
                and migration._sha256(identity['sha256']), 'RESTORE_BOUND_IDENTITY_INVALID')
        item = bound_path(name)
        require(fingerprint(item) == identity, 'RESTORE_REVIEW_BOUND_FILE_CHANGED')
        if item == INSTALLED_EXECUTABLE:
            require(identity['sha256'] == EXE_SHA, 'RESTORE_BOUND_EXECUTABLE_CHANGED')
        retained[str(item)] = identity

    def read_bound(name):
        item = controlled(name, EVIDENCE)
        require(item.stat().st_size <= MAX_EVIDENCE, 'RESTORE_EVIDENCE_SIZE_LIMIT')
        current = fingerprint(item)
        require(bound.get(str(item)) == current, 'RESTORE_REVIEW_BOUND_FILE_CHANGED')
        retained[str(item)] = current
        return migration._decode(item.read_bytes())

    config = read_bound(config_path)
    require(config.get('status') == 'ready_for_independent_review'
            and set(config.get('restored_replays', {})) == SCOPES
            and Path(config['workspace_archive']) == path, 'RESTORE_CONFIG_ARCHIVE_OR_SCOPE')
    archive_identity = fingerprint(path)
    require(bound.get(str(path)) == archive_identity and archive_identity == {
        'bytes': report['archive_bytes'], 'sha256': report['archive_sha256']}, 'RESTORE_ARCHIVE_CHANGED_SINCE_REVIEW')
    retained[str(path)] = archive_identity
    source = controlled(config['workspace'])
    restored = controlled(report['restored_workspace'])
    require(source.parent == restored.parent == BASE/'workspaces' and restored != source
            and restored.name.startswith('imported-') and path.parent == source/'exports', 'RESTORE_WORKSPACE_ROOT_MISMATCH')
    exported, imported, launch = [read_bound(config[key]) for key in ('export_task', 'import_task', 'restored_launch')]
    er, ir = exported['result'], imported['result']
    require(exported['kind'] == 'export' and imported['kind'] == 'import'
            and exported['status'] == imported['status'] == 'succeeded'
            and exported['error'] is None and imported['error'] is None
            and er['status'] == ir['status'] == 'completed', 'RESTORE_NATIVE_TASK_NOT_SUCCESSFUL')
    require(imported['payload'] == {'path': str(path)} and er['path'] == str(path)
            and er['bytes'] == archive_identity['bytes']
            and er['sha256'] == ir['archive_sha256'] == archive_identity['sha256']
            and ir['path'] == launch['workspace'] == str(restored)
            and launch['restored_archive_sha256'] == archive_identity['sha256'], 'RESTORE_NATIVE_TASK_BINDING')
    require(exact(er['source_build_manifest'], expected_build)
            and exact(ir['source_build_manifest'], expected_build) and exact(ir['import_build_manifest'], expected_build)
            and launch['executable_sha256'] == EXE_SHA, 'RESTORE_NATIVE_BUILD_MISMATCH')
    require(config['delivery_source'] == {'mode': 'delivery_source_is_actual_export', 'path': str(path), **archive_identity},
            'RESTORE_DELIVERY_SOURCE_MISMATCH')
    large = read_bound(config['large_input_review'])
    require(large['status'] == 'passed_with_scope_limits' and large['source_sha256'] == SOURCE_SHA
            and large['full_market_qualification_granted'] is False, 'RESTORE_LARGE_INPUT_REVIEW_MISSING')
    replays = []
    for scope, directory in config['restored_replays'].items():
        directory = controlled(directory, EVIDENCE/'native-v9-records')
        base_dir = (controlled(config['large_input_run_records'], EVIDENCE/'native-v9-records')
                    if scope == 'large_input' else EVIDENCE/'native-v9-records'/f'{scope}-baseline')
        baseline = read_bound(base_dir/'run.json')
        task, run = read_bound(directory/'task.json'), read_bound(directory/'run.json')
        require(task['kind'] == 'replay' and task['status'] == 'succeeded' and task['error'] is None
                and task['result_id'] == run['id'] == 'run-'+task['id'] and run['run_kind'] == 'replay'
                and run['task_id'] == task['id'] and task['payload'] == {'run_id': baseline['id']}
                and run['original_run_id'] == baseline['id'] and baseline['run_kind'] == 'backtest'
                and run['snapshot_id'] == baseline['snapshot_id'] and run['strategy_id'] == baseline['strategy_id']
                and exact(run['provenance'], expected_build) and exact(baseline['provenance'], expected_build),
                'RESTORE_REPLAY_IDENTITY_MISMATCH')
        result = run['result']; result_sha = digest(baseline['result'])
        require(result['status'] == 'completed' and result['exact_match'] is True
                and type(result['difference_count']) is int and result['difference_count'] == 0
                and result['difference_paths'] == [] and result['paths_truncated'] is False
                and result['source_identity_matches'] is True and result['runtime_identity_matches'] is True
                and result['frozen_local_inputs'] is True and result['workbench_data_fetch_performed'] is False
                and result['comparison'] == 'exact_json_types_structure_and_values_no_tolerance'
                and result['expected_result_sha256'] == result['actual_result_sha256'] == result_sha,
                'RESTORE_REPLAY_NOT_EXACT')
        if scope == 'large_input':
            require(large['run_id'] == baseline['id'] and large['snapshot_id'] == baseline['snapshot_id']
                    and large['complete_actual_result_sha256'] == result_sha, 'RESTORE_LARGE_INPUT_BASELINE_MISMATCH')
        summary = {'scope': scope, 'run_id': run['id'], 'task_id': task['id'],
                   'original_run_id': baseline['id'], 'result_sha256': result_sha, 'difference_count': 0}
        require(summary in report['replays'], 'RESTORE_REPLAY_REVIEW_MISMATCH')
        replays.append({'summary': summary, 'baseline': baseline, 'task': task, 'run': run})
    require(report['replay_count'] == len(report['replays']) == 4
            and {x['scope'] for x in report['replays']} == SCOPES
            and len({x['run']['id'] for x in replays}) == 4
            and len({x['baseline']['id'] for x in replays}) == 4, 'RESTORE_REPLAY_DUPLICATE_OR_MISSING')
    metadata = archive_metadata(path)
    require(exact(metadata['manifest']['source_build_manifest'], expected_build)
            and er['file_count'] == len(metadata['manifest']['files']), 'RESTORE_EXPORT_MANIFEST_MISMATCH')
    return {'archive': str(path), 'archive_identity': archive_identity, 'metadata': metadata,
            'source_workspace': str(source), 'restored_workspace': str(restored),
            'import_task': imported, 'export_task': exported, 'replays': replays,
            'retained_evidence': retained, 'review_path': str(report_path), 'review_sha256': report_sha,
            'reserved_bytes': 2*metadata['database']['size'] + 64*1024**2}


def verify_retained(prepared):
    for name, identity in prepared['retained_evidence'].items():
        require(fingerprint(bound_path(name)) == identity, 'RESTORE_VERIFICATION_SOURCE_CHANGED')


def verify_restored_inventory(root, registered):
    expected = {row[0] for row in registered}
    actual = set()
    for dirname in ('snapshots', 'collections', 'daily-inputs', 'research-details', 'evidence-sources'):
        directory = root/dirname
        require(not directory.is_symlink(), 'RESTORE_UNREGISTERED_DATA_SYMLINK')
        if not directory.exists():
            continue
        require(directory.is_dir(), 'RESTORE_DATA_DIRECTORY_INVALID')
        for path in directory.rglob('*'):
            require(not path.is_symlink(), 'RESTORE_UNREGISTERED_DATA_SYMLINK')
            mode = path.lstat().st_mode
            require(stat.S_ISDIR(mode) or stat.S_ISREG(mode), 'RESTORE_SPECIAL_DATA_FILE')
            if stat.S_ISREG(mode):
                name = path.relative_to(root).as_posix()
                if name == 'research-details/.publish.lock':
                    require(path.stat().st_size == 0, 'RESTORE_DATA_LOCK_HAS_UNREGISTERED_CONTENT')
                else:
                    actual.add(name)
    require(actual == expected, 'RESTORE_UNREGISTERED_OR_OMITTED_DATA_FILE')


def state(root):
    database = controlled(root/'workspace.sqlite3')
    wal = database.with_name(database.name+'-wal')
    require(not wal.exists() or wal.stat().st_size == 0, 'RESTORE_DATABASE_WAL_NOT_SETTLED')
    before = fingerprint(database)
    with closing(sqlite3.connect(database.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
        db.row_factory = sqlite3.Row
        require(db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok', 'RESTORE_DATABASE_CORRUPT')
        require(db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('running','queued')").fetchone()[0] == 0,
                'RESTORE_WORKSPACE_TASK_ACTIVE')
        docs = {r['id']: dict(r) for r in db.execute('SELECT * FROM documents')}
        tasks = {r['id']: dict(r) for r in db.execute('SELECT * FROM tasks')}
        files = [tuple(r) for r in db.execute('SELECT path,owner_id,size,sha256 FROM files ORDER BY path')]
        meta = {r['key']: migration._decode(r['value']) for r in db.execute('SELECT * FROM meta')}
    require(fingerprint(database) == before, 'RESTORE_DATABASE_CHANGED_DURING_READ')
    return {'documents': docs, 'tasks': tasks, 'files': files, 'meta': meta, 'database_identity': before}


def check_task(current, recorded):
    row = dict(current['tasks'].get(recorded['id'], {}))
    require(row, 'RESTORE_DURABLE_TASK_MISSING')
    for key in ('payload', 'result', 'error'):
        row[key] = migration._decode(row[key]) if row[key] is not None else None
    require(all(key in recorded and exact(value, recorded[key]) for key, value in row.items()),
            'RESTORE_DURABLE_TASK_DIFFERS')


def check_document(current, recorded):
    row = current['documents'].get(recorded['id'])
    require(row and hashlib.sha256(row['payload'].encode()).hexdigest() == row['payload_sha256'],
            'RESTORE_DURABLE_DOCUMENT_MISSING_OR_CHANGED')
    actual = {**migration._decode(row['payload']), 'id': row['id'], 'kind': row['kind'], 'created_at': row['created_at']}
    require(exact(actual, recorded), 'RESTORE_DURABLE_DOCUMENT_DIFFERS')


def validate(prepared, temporary_root, scan_raw, scan_database):
    verify_retained(prepared)
    path = Path(prepared['archive']); root = Path(prepared['restored_workspace'])
    require(archive_metadata(path) == prepared['metadata'], 'RESTORE_ARCHIVE_METADATA_CHANGED')
    processes = subprocess.check_output(['/bin/ps', '-axo', 'pid=,command='], text=True)
    require(not any('LocalQuantWorkbench' in line or '-m lqw' in line for line in processes.splitlines()),
            'RESTORE_VALIDATION_REQUIRES_STOPPED_NATIVE_SERVICES')
    manifest = prepared['metadata']['manifest']; findings = []
    with resources.workspace_publish_guards():
        original_state = state(Path(prepared['source_workspace'])); restored_state = state(root)
        verify_restored_inventory(root, restored_state['files'])
        check_task(original_state, prepared['export_task']); check_task(original_state, prepared['import_task'])
        imported = prepared['import_task']['result']; meta = restored_state['meta']
        require(meta['instance_id'] == imported['instance_id']
                and meta['settings']['ai_enabled'] is False and meta['settings']['schedule_enabled'] is False
                and meta['migration_origin']['archive_sha256'] == prepared['archive_identity']['sha256']
                and exact(meta['migration_origin']['source_build_manifest'], imported['source_build_manifest'])
                and exact(meta['migration_origin']['import_build_manifest'], imported['import_build_manifest'])
                and exact(meta['migration_origin']['historical_replay_status'], imported['historical_replay_status']),
                'RESTORE_INSTANCE_OR_ORIGIN_MISMATCH')
        for record in prepared['replays']:
            check_task(restored_state, record['task']); check_document(restored_state, record['run'])
            check_document(original_state, record['baseline']); check_document(restored_state, record['baseline'])
        with tempfile.TemporaryDirectory(prefix='restored-db-check-', dir=temporary_root) as directory:
            database = Path(directory)/'workspace.sqlite3'; db_entry = prepared['metadata']['database']
            with zipfile.ZipFile(path) as archive:
                with archive.open('workspace.sqlite3') as incoming, database.open('xb') as outgoing:
                    count, hashed = 0, hashlib.sha256()
                    for block in iter(lambda: incoming.read(1024**2), b''):
                        count += len(block)
                        require(count <= db_entry['size'], 'RESTORE_DATABASE_COPY_EXCEEDS_BOUND')
                        outgoing.write(block); hashed.update(block)
                require(count == db_entry['size'] and hashed.hexdigest() == db_entry['sha256'], 'RESTORE_ORIGINAL_DATABASE_CHANGED')
                references = migration._validate_workspace(root, database)
                expected = {x['path']: (x['size'], x['sha256']) for x in manifest['files'] if x['path'] != 'workspace.sqlite3'}
                require({x['path']: (x['size'], x['sha256']) for x in references} == expected,
                        'RESTORE_ARCHIVE_DATABASE_FILE_GRAPH_MISMATCH')
                with closing(sqlite3.connect(database.as_uri()+'?mode=ro&immutable=1', uri=True)) as db:
                    exported_meta = dict(db.execute('SELECT key,value FROM meta'))
                    require(set(exported_meta) <= set(migration.SAFE_META), 'RESTORE_EXPORT_HAS_UNSANITIZED_META')
                    settings = migration._decode(exported_meta['settings'])
                    require(settings['ai_enabled'] is False and settings['schedule_enabled'] is False,
                            'RESTORE_EXPORT_HAS_ENABLED_AUTOMATION')
                    exported_docs = {r[0]: r for r in db.execute('SELECT id,kind,created_at,payload,payload_sha256 FROM documents')}
                    for identity, row in exported_docs.items():
                        require(tuple(restored_state['documents'][identity][key] for key in ('id','kind','created_at','payload','payload_sha256')) == row,
                                'RESTORE_HISTORICAL_DOCUMENT_CHANGED')
                    require(set(restored_state['documents']) - set(exported_docs) == {x['run']['id'] for x in prepared['replays']},
                            'RESTORE_UNEXPECTED_NEW_DOCUMENTS')
                    catalog = [tuple(r) for r in db.execute('SELECT path,owner_id,size,sha256 FROM files ORDER BY path')]
                    require(catalog == restored_state['files'], 'RESTORE_REGISTERED_FILE_SET_CHANGED')
                findings.extend(scan_database(database, path.name+':workspace.sqlite3'))
                for item in manifest['files']:
                    name = item['path']; hashed, count, chunks = hashlib.sha256(), 0, []
                    with archive.open(name) as incoming:
                        for block in iter(lambda: incoming.read(1024**2), b''):
                            count += len(block)
                            require(count <= item['size'], 'RESTORE_MEMBER_EXCEEDS_DECLARED_BYTES')
                            hashed.update(block)
                            if name != 'workspace.sqlite3': chunks.append(block)
                    require(count == item['size'] and hashed.hexdigest() == item['sha256'], 'RESTORE_MEMBER_CONTENT_CHANGED')
                    if name != 'workspace.sqlite3':
                        findings.extend(scan_raw(b''.join(chunks), name, name.endswith('.json')))
                findings.extend(scan_raw(archive.read('manifest.json'), 'manifest.json', True))
            require(fingerprint(database) == {'bytes': db_entry['size'], 'sha256': db_entry['sha256']},
                    'RESTORE_VALIDATOR_MODIFIED_ORIGINAL_DATABASE')
        require(state(root) == restored_state and state(Path(prepared['source_workspace'])) == original_state,
                'RESTORE_WORKSPACES_CHANGED_DURING_VALIDATION')
        verify_restored_inventory(root, restored_state['files'])
    verify_retained(prepared)
    require(not findings, 'NESTED_WORKSPACE_SENSITIVE_FINDINGS:'+json.dumps(findings, ensure_ascii=False))
    return {'path': str(path), 'sha256': prepared['archive_identity']['sha256'], 'bytes': prepared['archive_identity']['bytes'],
            'files': len(manifest['files']), 'all_hashes_and_references_valid': True,
            'original_database_sanitized': True, 'original_database_and_all_member_content_scanned': True,
            'validation_method': 'reused_restored_files_full_product_validator_v1',
            'second_import_performed': False, 'second_raw_tree_or_zip_copy_created': False,
            'restored_workspace': str(root), 'restore_review': prepared['review_path'],
            'restore_review_sha256': prepared['review_sha256'], 'replays': [x['summary'] for x in prepared['replays']],
            'manifest_sha256': prepared['metadata']['manifest_sha256'],
            'original_database_identity': db_entry}
