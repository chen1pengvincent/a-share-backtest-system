"""Read-only, locked storage-stage evidence; no requests, credentials or DB copies."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import platform
import shutil
import sqlite3

from lqw.multiyear_provider import ledger_root

BASE = Path(__file__).resolve().parents[1]
EVIDENCE = BASE/'evidence/multiyear-research-20261011'


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output
    if (not output.is_absolute() or output.resolve() != output
            or output.parent != EVIDENCE or output.exists()):
        raise ValueError('FRESH_CONTROLLED_OUTPUT_REQUIRED')
    root = ledger_root(); database = root/'budget.sqlite3'
    queries = {
        'storage_stages': 'SELECT id,payload FROM storage_stages ORDER BY id',
        'storage_stage_completions': 'SELECT stage_id,sha256,payload FROM storage_stage_completions ORDER BY stage_id',
        'storage_policy_history': 'SELECT revision,sha256,payload FROM storage_policy_history ORDER BY revision',
        'storage_policy_state': 'SELECT singleton,sha256 FROM storage_policy_state ORDER BY singleton',
        'policy': 'SELECT provider,cap,programme FROM policy ORDER BY provider',
        'storage_roots': 'SELECT path FROM storage_roots ORDER BY path',
    }
    with (root/'budget.lock').open('rb') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        with closing(sqlite3.connect(database.as_uri()+'?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            tables = {name: [dict(row) for row in db.execute(query)] for name,query in queries.items()}
            artifacts = dict(db.execute('SELECT COUNT(*) AS count,COALESCE(SUM(size),0) AS bytes FROM artifacts').fetchone())
            counts = {name: len(rows) for name,rows in tables.items()}
            counts.update({name: db.execute('SELECT COUNT(*) FROM '+name).fetchone()[0]
                           for name in ('artifacts','attempts','stops','cache','bodies','storage_failures')})
            support = {name: (root/name).stat().st_size if (root/name).exists() else None
                       for name in ('budget.sqlite3','budget.sqlite3-wal','budget.sqlite3-shm','budget.sqlite3-journal','budget.lock')}
            record = {'schema_version': 'locked-readonly-storage-stage-extract-v1',
                'captured_at': datetime.now(timezone.utc).isoformat(), 'ledger_root': str(root),
                'read_method': 'budget.lock held; SQLite mode=ro; one explicit read transaction; original payload strings preserved',
                'tables': tables, 'table_row_counts': counts, 'artifacts': artifacts,
                'ledger_file_bytes': support, 'free_disk_bytes': shutil.disk_usage(root).free,
                'python': platform.python_version(), 'sqlite': sqlite3.sqlite_version,
                'provider_source_sha256': hashlib.sha256((BASE/'lqw/multiyear_provider.py').read_bytes()).hexdigest(),
                'capture_source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                'database_copied': False, 'provider_requests_made': False,
                'sensitive_credentials_read': False, 'requires_final_settled_snapshot_crosscheck': True}
            db.rollback()
        record['canonical_extract_sha256'] = hashlib.sha256(canonical(record)).hexdigest()
        with output.open('xb') as stream:
            stream.write(canonical(record))
    print(json.dumps({'path': str(output), 'sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
                      'stages': len(tables['storage_stages']), 'completions': len(tables['storage_stage_completions'])}))


if __name__ == '__main__':
    main()
