"""Explicit, evidence-bound local storage administration; never sends a request."""
import argparse
import json
from pathlib import Path

from lqw.data import canonical
from lqw.multiyear_provider import (activate_storage_policy, current_storage_policy,
                                    digest, ledger, now)

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / 'evidence/multiyear-research-20261011'
UNCHANGED_TABLES = ('policy', 'attempts', 'stops', 'cache', 'bodies')


def logical_record(db, table):
    rows = [list(row) for row in db.execute('SELECT * FROM ' + table).fetchall()]
    encoded = sorted(canonical(row).decode() for row in rows)
    return {'rows': len(rows), 'sha256': digest(canonical(encoded))}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    source = args.policy.resolve(strict=True)
    output = args.output.resolve()
    if not source.is_relative_to(EVIDENCE) or not output.is_relative_to(EVIDENCE) or output.exists():
        raise ValueError('POLICY_EVIDENCE_OR_APPEND_ONLY_OUTPUT_PATH')
    raw = source.read_bytes()
    if digest(raw) != args.sha256:
        raise ValueError('POLICY_FILE_CHANGED')
    policy = json.loads(raw)
    if raw != canonical(policy):
        raise ValueError('POLICY_FILE_NOT_CANONICAL')
    for ref in policy['evidence_refs']:
        path = (EVIDENCE / ref['path']).resolve(strict=True)
        if not path.is_relative_to(EVIDENCE) or digest(path.read_bytes()) != ref['sha256']:
            raise ValueError('POLICY_BOUND_EVIDENCE_CHANGED')
    with ledger() as (db, root):
        before = current_storage_policy(db)
        unchanged = {table: logical_record(db, table) for table in UNCHANGED_TABLES}
        after = activate_storage_policy(db, policy)
        checked = {table: logical_record(db, table) for table in UNCHANGED_TABLES}
        if unchanged != checked:
            raise RuntimeError('RESOURCE_AMENDMENT_CHANGED_PROVIDER_HISTORY')
        report = {'schema_version': 'lqw-storage-policy-activation-v1', 'at': now(),
                  'policy_file': source.relative_to(EVIDENCE).as_posix(), 'policy_sha256': args.sha256,
                  'ledger_root': str(root), 'before': before, 'after': after,
                  'unchanged_provider_tables': unchanged, 'provider_tables_identical_after': True,
                  'artifacts_bytes': db.execute('SELECT COALESCE(SUM(size),0) FROM artifacts').fetchone()[0],
                  'credentials_read': False, 'network_requests': 0,
                  'request_limits_or_counts_reset': False, 'persistent_stops_cleared': False}
    with output.open('xb') as stream:
        stream.write(canonical(report))
    print(json.dumps({'output': str(output), 'revision': after['revision'],
                      'raw_storage_bytes': after['raw_storage_bytes'],
                      'request_history_preserved': True}))


if __name__ == '__main__':
    main()
