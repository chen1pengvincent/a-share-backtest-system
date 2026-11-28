"""Register retained, explicitly reviewed distribution sources in a new snapshot.

The review supplies exact event terms and issuer evidence. Supporting captures
are indexed as observations only; they do not acquire historical field claims.
"""
from pathlib import Path
from copy import deepcopy
from datetime import date, timedelta
import argparse
import json
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lqw.data_integrity import EvidenceRecord, sha256


def prepare_records(base, corporate, index, reviews):
    base = Path(base).resolve()
    indexed = {r['evidence_id']: r for r in index['records']}
    events = {e['event_id']: e for e in corporate['distributions']}
    records = {}
    for review in reviews:
        event = events[review['event_id']]
        if event['security_id'] != review['security_id']:
            raise ValueError('Review security mismatch')
        for field, value in review['claims'].items():
            if event.get(field) != value:
                raise ValueError('Reviewed field mismatch: ' + field)
        issuer = review['issuer_source_ref']
        if issuer not in event['source_refs']:
            raise ValueError('Reviewed issuer is not referenced by the event')
        publication = date.fromisoformat(review['publication_date'])
        visible = (publication + timedelta(days=1)).isoformat() + 'T00:00:00+08:00'
        if visible[:10] > event['record_date']:
            raise ValueError('Reviewed terms unavailable at record date')
        sources = {s['id']: s for s in event['sources']}
        for identity in event['source_refs']:
            source = sources[identity]
            relative = Path(source['path'])
            original = (base / relative).resolve()
            if relative.is_absolute() or not original.is_relative_to(base):
                raise ValueError('Original is outside the snapshot')
            if sha256(original) != source['sha256']:
                raise ValueError('Original hash mismatch')
            if identity in indexed:
                old = indexed[identity]
                if old['sha256'] != source['sha256'] or event['event_id'] not in old['event_ids']:
                    raise ValueError('Existing evidence binding differs')
                continue
            primary = identity == issuer
            record = dict(evidence_id=identity, source_type='reviewed_issuer_distribution' if primary
                else 'retained_distribution_observation', original_url=source.get('url'),
                local_path=str(relative), sha256=source['sha256'], acquired_at=source['acquired_at'],
                published_at=None, earliest_visible_at=visible if primary else None,
                security_ids=[event['security_id']], event_ids=[event['event_id']],
                proves=sorted(review['claims']) if primary else ['raw_source_observation'],
                not_certified=['Exact intraday publication time', 'Actual account fractional allocation',
                    'Historical adjustment-factor sequence'], parser_version='reviewed-source-index-v1',
                review_version=review['review_id'])
            EvidenceRecord(**{**record, 'local_path': str(original)})
            if identity in records and records[identity] != record:
                raise ValueError('Conflicting review binding')
            records[identity] = record
    return list(records.values())


def build(base, output, review_path):
    base, output, review_path = map(Path, (base, output, review_path))
    if output.exists():
        raise FileExistsError(output)
    read = lambda p: json.loads(p.read_text())
    manifest = read(base / 'manifest.json')
    for name in ('corporate.json', 'evidence-index.json', 'meta.json'):
        if sha256(base / name) != manifest['files_sha256'][name]:
            raise ValueError('Snapshot checksum mismatch: ' + name)
    index = read(base / 'evidence-index.json')
    if index.get('path_base') != 'index_directory':
        raise ValueError('This indexer requires a portable snapshot')
    reviews = read(review_path)
    records = prepare_records(base, read(base / 'corporate.json'), index, reviews['events'])
    index = deepcopy(index)
    index['records'].extend(records)
    meta = read(base / 'meta.json')
    meta['dataset_identity'] += ':reviewed-source-index:' + sha256(review_path)[:16]
    report = dict(base_manifest_sha256=sha256(base / 'manifest.json'),
        review_sha256=sha256(review_path), script_sha256=sha256(__file__),
        reviewed_events=len(reviews['events']), added_records=len(records),
        economic_terms_unchanged=True, market_values_unchanged=True)
    subprocess.run(['cp', '-cR', str(base), str(output)], check=True)
    for name, value in [('evidence-index.json', index), ('meta.json', meta),
                        ('reviewed-source-index-report.json', report)]:
        (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
        manifest['files_sha256'][name] = sha256(output / name)
    manifest['parent_manifest_sha256'] = report['base_manifest_sha256']
    (output / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--review', required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.base, args.out, args.review), ensure_ascii=False))
