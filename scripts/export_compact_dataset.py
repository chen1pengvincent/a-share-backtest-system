"""Convert normalized SQLite observations without dropping source/event facts.

The array encoder is shared with convert2. Complete metadata, event terms,
review inputs and original bytes are then retained in the portable output.
This exports known evidence; unresolved terms remain unresolved.
"""
import argparse
from copy import deepcopy
from decimal import Decimal
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'audit/rebuild')]
import convert2
from lqw.data_integrity import EvidenceRecord, sha256
from lqw.store import digest
from lqw.corporate_price_review import apply_price_reviews


def locate(dataset, value, expected):
    value = Path(value)
    candidates = [value] if value.is_absolute() else [parent/value for parent in dataset.parents]
    for path in candidates:
        if path.is_file() and sha256(path) == expected:
            return path
    raise ValueError('标准化数据引用的原件缺失或摘要不符: ' + str(value))


def iso(value):
    if value in (None, ''):
        return None
    value = str(value)
    return value[:4]+'-'+value[4:6]+'-'+value[6:] if len(value) == 8 else value


def preserve(dataset, output):
    with sqlite3.connect(dataset.as_uri()+'?mode=ro', uri=True) as db:
        header = json.loads(db.execute('SELECT payload FROM header').fetchone()[0])
        events = {'corporate_actions':[], 'corporate_action_issues':[], 'corporate_no_distributions':[]}
        for collection, payload in db.execute('SELECT collection,payload FROM corporate_chunks ORDER BY id'):
            if collection in events:
                events[collection].extend(json.loads(zlib.decompress(payload)))
    compact_meta = json.loads((output/'meta.json').read_text())
    metadata = deepcopy(header['metadata'])
    metadata.update({k:compact_meta[k] for k in ('dataset_identity','rules','row_count','generated_at','source_dataset_sha256')})
    if header['row_count'] != compact_meta['row_count']:
        raise ValueError('标准化行数与转换结果不一致')
    for collection in events:
        metadata.pop(collection, None)
    files, bodies, records = {}, {}, {}

    def copy_original(value, checksum, suffix):
        original = locate(dataset, value, checksum)
        relative = 'originals/'+checksum+suffix
        target = output/relative
        if not target.exists():
            target.parent.mkdir(exist_ok=True)
            shutil.copy2(original, target)
        files[relative] = checksum
        return relative

    for source in metadata.get('source_manifest', []):
        source['body_path'] = copy_original(source['body_path'], source['body_sha256'], '.bin')
        bodies[source['id']] = source
        if source.get('receipt_path'):
            source['receipt_path'] = copy_original(source['receipt_path'], source['receipt_sha256'], '.receipt.json')
        if source.get('text_path'):
            source['text_path'] = copy_original(source['text_path'], source['text_sha256'], '.txt')
        acquired = source.get('acquired_at')
        if acquired:
            records[source['id']] = dict(evidence_id=source['id'], source_type=source.get('api','retained_original'),
                original_url=source.get('url') or ('https://api.tushare.pro' if source.get('api') != 'official_support_original' else None),
                local_path=source['body_path'], sha256=source['body_sha256'], acquired_at=acquired,
                published_at=None, earliest_visible_at=None, security_ids=[], event_ids=[],
                proves=['retained_original_bytes'], not_certified=['历史首次版本和具体条款须按对应复核记录解释'],
                parser_version='normalized-sqlite-export-v1', review_version='byte-and-identity-preserving-export')
    for support in metadata.get('conversion_support_manifest', []):
        support['path'] = copy_original(support['path'], support['sha256'], '.support.json')
    catalog = metadata.get('historical_rule_catalog')
    if catalog:
        by_hash = {v['body_sha256']:v for v in bodies.values()}
        catalog['sources'] = {}
        for name, checksum in catalog['original_hashes'].items():
            source = by_hash[checksum]
            catalog['sources'][name] = dict(id=name, sha256=checksum, path=source['body_path'],
                url=source.get('url'), acquired_at=source['acquired_at'], validated_at=source['validated_at'])

    unsupported = {v.get('kind') for v in events['corporate_actions']} - {'distribution', 'share_exchange'}
    if unsupported:
        raise ValueError('不能转换未知公司行动类型: '+str(unsupported))
    corporate = dict(distributions=[v for v in events['corporate_actions'] if v['kind']=='distribution'],
        issues=events['corporate_action_issues'],
        share_exchanges=[v for v in events['corporate_actions'] if v['kind']=='share_exchange'],
        no_distributions=events['corporate_no_distributions'])
    if metadata.get("corporate_scope_reviews"):
        corporate["corporate_scope_reviews"] = deepcopy(metadata["corporate_scope_reviews"])
        corporate["corporate_scope_exclusions"] = deepcopy(metadata.get("corporate_scope_exclusions", []))
    price_reviews = metadata.get('corporate_price_reviews', [])
    corporate['distributions'] = apply_price_reviews(corporate['distributions'], price_reviews)
    if price_reviews:
        corporate['corporate_price_reviews'] = deepcopy(price_reviews)
    price_by_event = {r['expected']['event_id']:r for r in price_reviews}
    dates = dict(record_date='record_date', ex_date='ex_date', pay_date='pay_date',
                 share_available_date='div_listdate', implementation_announcement_date='imp_ann_date')
    numbers = dict(cash_gross_per_share='cash_div_tax', bonus_ratio='stk_div')
    securities = {v['security_id']:v for v in metadata['securities']}
    cache = {}
    for event in corporate['distributions']:
        if event.get('kind') != 'distribution':
            continue
        new_refs, exact_rows, exact_sources = [], [], []
        security = securities[event['security_id']]
        codes = {security['code'], *[a['code'] for a in security.get('provider_addresses', [])]}
        for ref in event.get('raw_rows', []):
            source = bodies[ref['source_ref']]
            if source.get('api') != 'dividend':
                raise ValueError('分红事件引用了其他类别原件')
            if source['id'] not in cache:
                body = json.loads((output/source['body_path']).read_bytes())
                cache[source['id']] = [dict(zip(body['data']['fields'], row)) for row in body['data']['items']]
            row = cache[source['id']][ref['row_index']]
            if digest(row) != ref['row_sha256'] or row['ts_code'] not in codes or row['div_proc'] != '实施':
                raise ValueError('分红原始行身份或内容不符')
            claims = {'retained_ratio':'1'}
            for target, field in dates.items():
                value = iso(row.get(field))
                if value is not None and event.get(target) is not None:
                    if value != event[target]:
                        raise ValueError('分红日期与原始行不符: '+target)
                    claims[target] = value
            for target, field in numbers.items():
                value = row.get(field)
                if value is not None and event.get(target) is not None:
                    if Decimal(str(value)) != Decimal(str(event[target])):
                        raise ValueError('分红金额与原始行不符: '+target)
                    claims[target] = str(value)
            identity = source['id']+':row:'+str(ref['row_index'])
            records[identity] = dict(evidence_id=identity, source_type='provider_latest_dividend_row',
                original_url='https://api.tushare.pro', local_path=source['body_path'], sha256=source['body_sha256'],
                acquired_at=source['acquired_at'], published_at=None, earliest_visible_at=None,
                security_ids=[event['security_id']], event_ids=[event['event_id']], proves=sorted(claims),
                not_certified=['历史首次发布版本','实际公开时刻','账户实际到账与零碎股'],
                parser_version='tushare-dividend-exact-row-v1', review_version='exact-field-match-v1')
            exact_sources.append(dict(id=identity, verified_claims=claims, evidence_kind='latest_series',
                row_index=ref['row_index'], row_sha256=ref['row_sha256'],
                historical_publication_date=iso(row.get('imp_ann_date')),
                historical_date_basis='provider_reported_implementation_date_not_independently_verified'))
            exact_rows.append(dict(body_sha256=source['body_sha256'], body_path=source['body_path'],
                row_index=ref['row_index'], row_sha256=ref['row_sha256'], receipt_path=source['receipt_path'],
                acquired_at=source['acquired_at']))
            new_refs.append(identity)
        if new_refs:
            # Keep explicitly retained non-provider sources when refreshing
            # the exact provider row citations. They may prove separate terms.
            supplements = [s for s in event.get('sources', [])
                if s['id'] in bodies and bodies[s['id']].get('api') == 'official_support_original']
            event.update(source_refs=sorted(set(new_refs+[s['id'] for s in supplements])),
                sources=exact_sources+supplements, original_rows=exact_rows)
        review = price_by_event.get(event['event_id'])
        if review:
            identity = review['original_sha256']
            if identity not in records or identity not in bodies or bodies[identity].get('api') != 'official_support_original':
                raise ValueError('除息公式的公告原件未随标准化数据保留')
            record = records[identity]
            record.update(source_type='issuer_reviewed_ex_price_formula',
                security_ids=sorted(set(record['security_ids']+[event['security_id']])),
                event_ids=sorted(set(record['event_ids']+[event['event_id']])),
                proves=sorted(set(record['proves'])|set(review['quotes'])),
                earliest_visible_at=review['earliest_visible_at'],
                parser_version='issuer-explicit-price-formula-v1',
                review_version=review['review_sha256'],
                not_certified=['首次公开的精确时刻','实际到账和分红税','其他未审事件'])
    for record in records.values():
        EvidenceRecord(**dict(record, local_path=str(output/record['local_path'])))
    report = dict(source_sqlite_sha256=sha256(dataset), source_identity=header['identity'],
        metadata_preserved=True, full_corporate_terms_preserved=True,
        source_files=len(files), evidence_records=len(records),
        scope='Retained observations and existing reviews; does not resolve missing terms or certify first-published historical versions')
    for name, value in [('meta.json',metadata),('corporate.json',corporate),
                        ('evidence-index.json',dict(path_base='index_directory', records=list(records.values()))),
                        ('compact-export.json',report)]:
        (output/name).write_text(json.dumps(value, ensure_ascii=False, indent=2)+'\n')
        files[name] = sha256(output/name)
    files.update({name:sha256(output/name) for name in ('bars.npz','day_index.npz')})
    manifest = json.loads((output/'manifest.json').read_text())
    manifest.update(evidence_index='evidence-index.json', files_sha256=files, compact_export=report)
    (output/'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2)+'\n')
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dataset', type=Path, required=True); p.add_argument('--out', type=Path, required=True)
    p.add_argument('--workers', type=int, choices=range(1,9), default=2)
    a = p.parse_args(); dataset, output = a.dataset.resolve(), a.out.resolve()
    convert2.main(['--dataset',str(dataset),'--output',str(output),'--workers',str(a.workers)])
    print(json.dumps(preserve(dataset,output), ensure_ascii=False))


if __name__ == '__main__':
    main()
