"""Apply explicitly reviewed issuer notices to incomplete retained provider rows.

This is an offline preparation step. It preserves the issue and all original
bytes, validates every already-known provider term, and never fills a missing
term without an explicit review. Run with BASE OUTPUT REVIEW_DIRECTORY ...
"""
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT), str(ROOT / 'audit/rebuild')]
from lqw.data_integrity import sha256, value_hash, EvidenceRecord
from lqw.v04_corporate_evidence import issue_dates, issue_identity, validate_issue_completion
from corporate_model import distribution

base, out = map(lambda p: Path(p).resolve(), sys.argv[1:3])
if out.exists():
    raise FileExistsError(out)
manifest = json.loads((base / 'manifest.json').read_text())
for name, expected in manifest['files_sha256'].items():
    assert sha256(base / name) == expected, name
corp = json.loads((base / 'corporate.json').read_text())
meta = json.loads((base / 'meta.json').read_text())
index = json.loads((base / 'evidence-index.json').read_text())
original_events = deepcopy(corp['distributions'])
original_issues = deepcopy(corp['issues'])
changes, records, copies = [], [], []
for directory in map(lambda p: Path(p).resolve(), sys.argv[3:]):
    review = json.loads((directory / 'review.json').read_text())
    receipt = json.loads((directory / 'notice.receipt.json').read_text())
    assert sha256(directory / 'notice.pdf') == review['notice_sha256'] == receipt['body_sha256']
    assert review['review_basis'] and receipt['http_status'] == 200
    security = next(s for s in meta['securities'] if s['code'] == review['code'])
    sid = security['security_id']
    matching = [i for i in corp['issues'] if i.get('security_id') == sid
                and issue_dates(i)['ex_date'] == review['ex_date']]
    assert len(matching) == 1 and matching[0]['code'] != 'corporate_terms_conflict'
    issue = matching[0]
    original_issue = deepcopy(issue)
    previous_issue_id = issue_identity(issue)
    # Locate the original full dividend response already retained for this
    # security. A later source with conflicting known values cannot replace it.
    observed = {}
    for existing in original_events:
        if existing['security_id'] != sid:
            continue
        for ref in existing.get('original_rows', []):
            source = base / 'corporate-originals' / (ref['body_sha256'] + '.json')
            if not source.exists():
                continue
            assert sha256(source) == ref['body_sha256']
            wire = json.loads(source.read_text())
            assert wire['code'] == 0 and wire['data'].get('has_more') is False
            data = wire['data']
            for row_index, values in enumerate(data['items']):
                row = dict(zip(data['fields'], values))
                if (row['ts_code'] == review['code'] and row.get('ex_date') == review['ex_date'].replace('-', '')
                        and row.get('div_proc') == '实施'):
                    observed[value_hash(row)] = (row, {**ref, 'row_index': row_index})
    assert len(observed) == 1, (review['code'], 'provider row ambiguous', len(observed))
    row_hash, (row, ref) = next(iter(observed.items()))
    issue['original_row'] = row
    issue['raw_row'] = {**ref, 'row_sha256': row_hash}
    # Older issues omitted the raw row; binding it gives the current issue a
    # more specific identity. Keep the exact prior record and link both IDs.
    fields = ('record_date', 'ex_date', 'implementation_announcement_date',
              'cash_gross_per_share', 'bonus_ratio', 'retained_ratio', 'share_available_date', 'pay_date')
    claims = {field: review[field] for field in fields if review[field] is not None}
    identity = 'issuer-completed-' + value_hash([sid, review['ex_date']])
    event = {'event_id': identity, 'security_id': sid, 'kind': 'distribution',
             **{field: review[field] for field in fields}, 'source_refs': [receipt['body_sha256']],
             'sources': [{'id': receipt['body_sha256'], 'evidence_kind': 'reconstructed',
                          'verified_claims': claims, 'historical_publication_date': review['implementation_announcement_date']}],
             'original_rows': [ref], 'revision_id': 'issuer-reviewed-' + value_hash(claims)}
    assert not any(e['event_id'] == identity or (e['security_id'] == sid and e['ex_date'] == event['ex_date'])
                   for e in corp['distributions'])
    validate_issue_completion(issue, event)
    distribution(event, meta['securities'].index(security))
    target = out / 'runtime-corporate-originals' / directory.name
    record = dict(evidence_id=receipt['body_sha256'], source_type='issuer_original_notice',
        original_url=receipt['url'], local_path=str(target / 'notice.pdf'), sha256=receipt['body_sha256'],
        acquired_at=receipt['acquired_at'], published_at=None,
        earliest_visible_at=(date.fromisoformat(review['implementation_announcement_date']) + timedelta(days=1)).isoformat() + 'T00:00:00+08:00',
        security_ids=[sid], event_ids=[identity], proves=sorted(claims),
        not_certified=review['not_certified'], parser_version='issuer-visual-and-text-review-v1',
        review_version='runtime-actual-dependency-20261114')
    assert not any(r['evidence_id'] == record['evidence_id'] for r in index['records'])
    records.append(record); copies.append((directory, target)); corp['distributions'].append(event)
    changes.append({'previous_issue_id': previous_issue_id, 'issue_id': issue_identity(issue),
                    'original_issue': original_issue, 'event_id': identity, 'code': review['code'],
                    'review': review, 'provider_row_sha256': row_hash, 'provider_original': ref})
assert corp['distributions'][:len(original_events)] == original_events
assert len(corp['issues']) == len(original_issues)
assert all({k: v for k, v in current.items() if k not in {'original_row', 'raw_row'}}
           == {k: v for k, v in old.items() if k not in {'original_row', 'raw_row'}}
           for current, old in zip(corp['issues'], original_issues))
shutil.copytree(base, out)
for directory, target in copies:
    shutil.copytree(directory, target)
    for path in target.iterdir():
        if path.is_file():
            manifest['files_sha256'][str(path.relative_to(out))] = sha256(path)
for record in records:
    EvidenceRecord(**record)
    if index.get('path_base') == 'index_directory':
        record['local_path'] = str(Path(record['local_path']).relative_to(out))
index['records'].extend(records)
report = {'base_manifest_sha256': sha256(base / 'manifest.json'), 'script_sha256': sha256(__file__),
          'changes': changes, 'existing_events_unchanged': True, 'issues_retained': True}
name = 'corporate-completions-' + value_hash(report)[:16] + '.json'
meta['dataset_identity'] += ':issuer-completed:' + value_hash(report)[:16]
for filename, value in [('corporate.json', corp), ('meta.json', meta), ('evidence-index.json', index), (name, report)]:
    (out / filename).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    manifest['files_sha256'][filename] = sha256(out / filename)
(out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
print(json.dumps({'output': str(out), 'completed_events': len(changes), 'report': name}))
