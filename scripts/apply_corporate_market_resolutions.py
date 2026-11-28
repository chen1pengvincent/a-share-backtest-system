"""Apply reviewed market-only boundaries; retain all account settlement issues.

The review names exact original issues and local issuer originals with receipts.
No ex-date, account entitlement, price or adjustment factor is synthesized.
"""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'audit/rebuild')]
from lqw.data_integrity import sha256, value_hash
from lqw.v04_corporate_evidence import issue_identity, issue_affects_market, issue_dates
from lqw.store import digest
from engine import Corporate


def main():
    base, out, review_path = [Path(x).resolve() for x in sys.argv[1:4]]
    if out.exists():
        raise FileExistsError(out)
    manifest = json.loads((base / 'manifest.json').read_text())
    for name, identity in manifest['files_sha256'].items():
        assert sha256(base / name) == identity, name
    corp = json.loads((base / 'corporate.json').read_text())
    meta = json.loads((base / 'meta.json').read_text())
    original_corp = deepcopy(corp)
    reviews = json.loads(review_path.read_text())
    copies, changes = {}, []
    for review in reviews:
        matching = [i for i in corp['issues'] if issue_identity(i) == review['issue_id']]
        assert matching and all(i == matching[0] for i in matching), review['issue_id']
        issue = matching[0]; before = deepcopy(issue)
        if issue.get('market_resolution'):
            assert review.get('replaces_market_resolution_sha256') == value_hash(issue['market_resolution'])
        if review.get('provider_original'):
            original = review['provider_original']
            path = base / 'corporate-originals' / (original['body_sha256'] + '.json')
            assert sha256(path) == original['body_sha256']
            data = json.loads(path.read_text())['data']
            raw = dict(zip(data['fields'], data['items'][original['row_index']]))
            assert raw['div_proc'] == '实施' and issue_dates(raw) == issue_dates(issue)
            security = next(s for s in meta['securities'] if s['security_id'] == issue['security_id'])
            assert raw['ts_code'] == security['code']
            issue['original_row'] = raw
            issue['raw_row'] = {'source_ref': original['body_sha256'], 'row_index': original['row_index'],
                'row_sha256': digest(raw), 'report_period': raw['end_date']}
            issue['source_refs'] = sorted(set(issue.get('source_refs', [])) | {original['body_sha256']})
        refs, originals = [], []
        for source in review['originals']:
            path = (ROOT / source['path']).resolve()
            receipt_path = (ROOT / source['receipt']).resolve()
            receipt = json.loads(receipt_path.read_text())
            identity = sha256(path)
            assert identity == receipt['body_sha256'] == source['sha256']
            assert receipt['http_status'] == 200 and source['review_basis']
            name = 'market-resolution-originals/' + identity + path.suffix.lower()
            copies[name] = path
            copies['market-resolution-originals/' + identity + '.receipt.json'] = receipt_path
            refs.append(identity)
            originals.append({'id': identity, 'path': name, 'url': receipt['url'],
                'acquired_at': receipt['acquired_at'], 'source_type': 'issuer_original_disclosure',
                'review_basis': source['review_basis']})
        issue['source_refs'] = sorted(set(issue.get('source_refs', [])) | set(refs))
        issue['market_resolution'] = {**review['resolution'], 'security_id': issue['security_id'],
            'source_refs': sorted(set(refs)), 'sources': originals,
            'scope': 'latest_series_market_effect_only_not_account_settlement'}
        # Exercise the actual consumer's contract before writing anything.
        assert not issue_affects_market(issue, review['check_after'])
        changes.append({'original_issue': before, 'reviewed_issue': deepcopy(issue),
                        'review': review, 'source_refs': refs})
        # The old importer sometimes retained identical issues from separate
        # provider report periods. Keep every row and annotate every exact copy.
        for duplicate in matching[1:]:
            duplicate.update(deepcopy(issue))
            changes.append({'original_issue': deepcopy(before), 'reviewed_issue': deepcopy(duplicate),
                            'review': review, 'source_refs': refs})
    assert corp['distributions'] == original_corp['distributions']
    assert corp.get('share_exchanges') == original_corp.get('share_exchanges')
    assert len(corp['issues']) == len(original_corp['issues'])
    old_book = Corporate(SimpleNamespace(root=str(base), securities=meta['securities']))
    book = deepcopy(old_book)
    replacements = {issue_identity(x['original_issue']): x['reviewed_issue'] for x in changes}
    for sid, issues in book.issues_by_sid.items():
        book.issues_by_sid[sid] = [replacements.get(i['issue_id'], i) for i in issues]
    changed_sids = {x['reviewed_issue']['security_id'] for x in changes}
    with np.load(base / 'bars.npz') as bars:
        arrays = {key: bars[key] for key in bars.files}
    cleared = {}
    for ordinal, security in enumerate(meta['securities']):
        sid = security['security_id']
        if sid not in changed_sids:
            continue
        cleared[sid] = []
        for row in np.flatnonzero(arrays['sid'] == ordinal):
            day = meta['calendar'][int(arrays['date'][row])]
            expected = any(e['security_id'] == sid for e in book.ex_date_events(day)) or book.blocked(day, sid)
            if bool(arrays['corporate_action_pending'][row]) and not expected:
                assert old_book.blocked(day, sid), (sid, day)
                arrays['corporate_action_pending'][row] = False
                cleared[sid].append(day)
    report = {'base_manifest_sha256': sha256(base / 'manifest.json'), 'script_sha256': sha256(__file__),
        'review_sha256': sha256(review_path), 'changes': changes, 'pending_flag_dates_cleared': cleared,
        'account_issues_retained': True, 'distributions_unchanged': True, 'other_arrays_unchanged': True}
    shutil.copytree(base, out)
    for name, path in copies.items():
        target = out / name; target.parent.mkdir(exist_ok=True)
        shutil.copy2(path, target); manifest['files_sha256'][name] = sha256(target)
    np.savez_compressed(out / 'bars.npz', **arrays)
    identity = value_hash(report)[:16]
    meta['dataset_identity'] += ':market-resolution:' + identity
    for name, value in [('corporate.json', corp), ('meta.json', meta),
                        ('market-resolution-review-' + identity + '.json', report)]:
        (out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
        manifest['files_sha256'][name] = sha256(out / name)
    manifest['files_sha256']['bars.npz'] = sha256(out / 'bars.npz')
    (out / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'output': str(out), 'issues_reviewed': len(changes),
                      'cleared_days': {k: len(v) for k, v in cleared.items()}}))


if __name__ == '__main__':
    main()
