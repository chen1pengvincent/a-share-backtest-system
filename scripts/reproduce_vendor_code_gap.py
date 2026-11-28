"""Read-only core counterexample using saved real vendor rows and dated aliases.

No evidence pack is imported, no source review is written and no snapshot built.
The stable identity below is an illustrative join key, not a certified fact.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from lqw.data import canonical
from lqw.normalization import _identity, _resolve, _Issues, normalize_collections, NormalizationError, PACK_VERSION

BASE = Path(__file__).resolve().parents[1]


def main():
    root = BASE / 'workspaces/round2-real-boundaries'
    req = {'api': 'daily', 'limit': 1000, 'params': {'ts_code': '920171.BJ', 'start_date': '20250925', 'end_date': '20250930'}}
    path = root / ('response-' + hashlib.sha256(canonical(req)).hexdigest() + '.json')
    saved = json.loads(path.read_bytes())
    refs, sid = ['official-notice-not-imported'], 'illustrative-zhisheng-stable-id'
    aliases = [
        {'code': '832171.BJ', 'security_id': sid, 'effective_from': '2021-11-15', 'effective_to': '2025-10-08', 'source_refs': refs},
        {'code': '920171.BJ', 'security_id': sid, 'effective_from': '2025-10-09', 'effective_to': None, 'source_refs': refs},
    ]
    pack = {'securities': [{'security_id': sid, 'board': 'BSE', 'list_date': '2021-11-15', 'delist_date': None, 'source_refs': refs}],
            'aliases': aliases, 'identity_coverage': {'start_date': '2025-09-25', 'end_date': '2025-10-14', 'security_ids': [sid], 'source_refs': refs}}
    issues = _Issues()
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE raw(api TEXT,data TEXT,provenance TEXT)')
        master = {'ts_code': '920171.BJ', 'list_date': '20211115', 'delist_date': None, 'list_status': 'L'}
        db.execute('INSERT INTO raw VALUES(?,?,?)', ('stock_basic', canonical(master).decode(), '{}'))
        securities, by_code, identity_report = _identity(db, '2025-09-25', '2025-10-14', pack, {refs[0]: {}}, issues)
        observed = []
        for row in saved['result']['rows']:
            d = row['trade_date']
            day = d[:4] + '-' + d[4:6] + '-' + d[6:]
            observed.append({'date': day, 'vendor_response_code': row['ts_code'],
                             'expected_historical_trading_code': '832171.BJ',
                             'current_resolved_identity': _resolve(by_code, row['ts_code'], day, issues),
                             'historical_code_resolution': _resolve(by_code, '832171.BJ', day, issues)})
        after_switch = _resolve(by_code, '920171.BJ', '2025-10-09', issues)
    separate_mapping_contract = None
    try:
        normalize_collections(object(), ['collection-' + '0' * 64], evidence_pack={
            'schema_version': PACK_VERSION, 'vendor_aliases': []})
    except NormalizationError as exc:
        separate_mapping_contract = str(exc)
    report = {'schema_version': 'lqw-vendor-code-gap-reproduction-v1', 'generated_at': datetime.now(timezone.utc).isoformat(),
              'evidence': 'real_rows_plus_explicit_unregistered_reproduction_facts',
              'core_modified': False, 'human_review_created': False, 'snapshot_created': False,
              'source_receipt': path.relative_to(BASE).as_posix(), 'source_receipt_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
              'hypothesis': 'The same alias intervals are incorrectly serving both vendor lookup keys and historical trading codes.',
              'aliases_preserve_actual_switch_date': aliases, 'rows': observed,
              'after_switch_resolution': after_switch, 'issues': issues.rows(),
              'separate_vendor_mapping_field_rejected': separate_mapping_contract,
              'reproduced': len(observed) == 4 and all(row['current_resolved_identity'] is None and row['historical_code_resolution'] == sid for row in observed) and after_switch == sid,
              'call_chain': ['lqw/worker.py:_dispatch normalize branch', 'lqw/normalization.py:normalize_collections',
                             'lqw/normalization.py:_identity', 'lqw/normalization.py:_build_bars', 'lqw/normalization.py:_resolve'],
              'local_code_gap': 'No separate provider/API/capture-vintage-scoped historical-row-to-security mapping; all raw market tables resolve through actual dated trading aliases.',
              'minimal_fix': ['Add evidence-backed vendor-symbol bindings separate from trading aliases, scoped by provider/API and historical row interval plus captured vintage.',
                              'Resolve raw daily/adj_factor/stk_limit/suspend_d/stock_st through those bindings while preserving raw bytes and provenance.',
                              'Independently resolve the historical trading code for each stable security/date; retain real alias switch dates in snapshot metadata.',
                              'Reject ambiguous mappings, double-mapped rows and duplicate prices; never move the 2025-10-09 actual switch date backwards.',
                              'Add regression cases for before/after code switch, cross-endpoint differences, duplicate returned old/new rows and source hash changes.'],
              'source_fact_limitations': 'Official switch notice is accessible in search; direct HTML download encountered 302/403. Current mapping page is saved. These are not human-approved facts.'}
    target = BASE / 'evidence/round2/vendor-code-gap-reproduction.json'
    target.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    print(json.dumps({k: report[k] for k in ('reproduced', 'core_modified', 'human_review_created', 'snapshot_created', 'issues', 'separate_vendor_mapping_field_rejected')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
