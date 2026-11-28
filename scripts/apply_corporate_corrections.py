"""Apply reviewed corrections to known terms in a NEW immutable data version.

Review JSON names exact event/old values, new terms, official original+SHA256,
publication date, acquisition receipt and reviewed pages. Originals and old
terms are retained. This is distinct from filling a previously unknown term.
"""
import argparse
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import shutil
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.data_integrity import sha256, value_hash, EvidenceRecord


def correct(base, out, reviews):
    if out.exists():
        raise FileExistsError(out)
    manifest = json.loads((base / 'manifest.json').read_text())
    for name, expected in manifest['files_sha256'].items():
        if sha256(base / name) != expected:
            raise ValueError('旧版本文件校验失败: ' + name)
    corp = json.loads((base / 'corporate.json').read_text())
    meta = json.loads((base / 'meta.json').read_text())
    index = json.loads((base / 'evidence-index.json').read_text())
    changes, copies = [], []
    for path in reviews:
        review = json.loads(path.read_text())
        original = (path.parent / review['original_file']).resolve()
        if sha256(original) != review['original_sha256'] or not review['reviewed_pages'] or not review['review_basis']:
            raise ValueError('缺少已复核公告原件')
        matching = [v for v in corp['distributions'] if v['event_id'] == review['event_id']]
        if len(matching) != 1:
            raise ValueError('被修正事件必须唯一')
        event = matching[0]; previous = deepcopy(event)
        for key, expected in review['expected'].items():
            if event.get(key) != expected:
                raise ValueError('待修正值已变化，须重新复核: ' + key)
        claims = {k: v for k, v in event.items() if k in ('record_date', 'ex_date', 'pay_date', 'share_available_date',
                    'implementation_announcement_date', 'bonus_ratio', 'cash_gross_per_share', 'retained_ratio')}
        claims.update(review['changes'])
        identity = review['original_sha256']
        target = Path('reviewed-corporate-corrections') / identity / original.name
        record = dict(evidence_id=identity, source_type='issuer_original_notice',
            original_url=review['original_url'], local_path=str(original), sha256=identity,
            acquired_at=review['acquired_at'], published_at=None,
            earliest_visible_at=(date.fromisoformat(review['publication_date']) + timedelta(days=1)).isoformat() + 'T00:00:00+08:00',
            security_ids=[event['security_id']], event_ids=[event['event_id']], proves=sorted(claims),
            not_certified=['individual_account_receipt', 'contemporaneous_capture', 'personal_dividend_tax'],
            parser_version='issuer-reviewed-term-correction-v1', review_version=review['review_version'])
        EvidenceRecord(**record)
        record['local_path'] = str(target)
        if any(v['evidence_id'] == identity for v in index['records']):
            raise ValueError('原件身份已存在，须明确合并其证明范围')
        index['records'].append(record)
        event.update(review['changes'])
        event.update(source_refs=[identity], sources=[dict(id=identity, verified_claims=claims,
            evidence_kind='reconstructed', historical_publication_date=review['publication_date'])],
            revision_id='issuer-correction-' + value_hash([previous['revision_id'], review]),
            corrected_previous_revision_id=previous.get('revision_id'),
            evidence_kind='reconstructed', correction_components=review.get('components', []))
        changes.append(dict(event_id=event['event_id'], previous_event=previous, corrected_event=deepcopy(event), review=review))
        copies.append((original, target, path))
    shutil.copytree(base, out)
    added = []
    for original, target, review in copies:
        destination = out / target; destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, destination); added.append(str(target))
        shutil.copy2(review, destination.parent / 'review.json'); added.append(str(target.parent / 'review.json'))
    report = dict(base_manifest_sha256=sha256(base / 'manifest.json'), script_sha256=sha256(__file__), changes=changes)
    meta['dataset_identity'] += ':corrected:' + value_hash(report)[:16]
    for name, value in [('corporate.json', corp), ('meta.json', meta), ('evidence-index.json', index), ('corporate-corrections.json', report)]:
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n'); added.append(name)
    manifest['corporate_corrections'] = {k: v for k, v in report.items() if k != 'changes'} | {'events': len(changes)}
    manifest['files_sha256'].update({name: sha256(out / name) for name in added})
    (out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base', type=Path, required=True); p.add_argument('--out', type=Path, required=True)
    p.add_argument('--review', type=Path, nargs='+', required=True)
    a = p.parse_args(); result = correct(a.base, a.out, a.review)
    print(json.dumps({'output': str(a.out), 'events': len(result['changes'])}))


if __name__ == '__main__':
    main()
