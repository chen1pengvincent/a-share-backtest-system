"""Publish reviewed scope reports as portable, paged evidence, never eligibility."""
import argparse
import csv
import hashlib
import json
from pathlib import Path

from lqw.detail_store import DetailSink
from lqw.evidence import _copy_source
from lqw.store import Store, digest


def publish(store, evidence_root, version):
    root = Path(evidence_root).resolve()
    if not version.startswith('v') or not version[1:].isdigit():
        raise ValueError('INVALID_REPORT_VERSION')
    files = {}

    def read(relative, expected=None, decode=True):
        path = root / relative
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError('INVALID_REPORT_PATH')
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if expected is not None and expected != sha:
            raise ValueError('REPORT_REFERENCE_CHANGED')
        files[relative] = {'path': path, 'sha256': sha, 'bytes': len(raw)}
        return json.loads(raw) if decode else raw

    def linked(document, field, decode=True):
        entry = document[field]
        return read(entry['path'], entry['sha256'], decode)

    yearly = read(f'review/universe-yearly-coverage-evidence-{version}.json')
    registry = linked(yearly, 'registry')
    inventory = linked(yearly, 'source_inventory')
    linked(registry, 'source_inventory')
    linked(registry, 'boundary_dispositions')
    linked(registry, 'independent_yearbook_review')
    linked(yearly, 'detailed_availability', False)
    gaps = read(f'review/universe-machine-gaps-{version}.json')
    linked(gaps, 'registry')
    linked(gaps, 'per_year_detail', False)
    if (yearly['qualification_granted'] is not False
            or registry['candidate_registry_is_not_complete_historical_universe'] is not True
            or registry['all_original_rows_retained'] is not True
            or gaps['scope_not_reduced'] is not True
            or gaps['registry'] != yearly['registry']
            or gaps['per_year_detail'] != yearly['detailed_availability']
            or registry['source_inventory'] != yearly['source_inventory']):
        raise ValueError('REPORT_BOUNDARY_OR_REFERENCE_CONFLICT')
    records = registry['records']
    codes = {r['provider_code'] for r in records}
    if len(codes) != len(records) or len(records) != registry['raw_original_provider_code_count']:
        raise ValueError('REGISTRY_DUPLICATE_OR_MISSING')
    years = yearly['years']
    if any(r['qualified_full_market_coverage'] is not False for r in years):
        raise ValueError('UNSUPPORTED_FULL_MARKET_QUALIFICATION')
    sink = DetailSink(store.root / 'research-details')
    count = 0
    try:
        for row in years:
            sink.append('scope_years', {
                '年份': row['year'], '候选证券数': row['candidate_distinct_identity_groups_anytime'],
                '有行情证券代码数': row['daily_provider_codes_with_received_rows'],
                '取得行情证券日数': row['daily_received_code_dates'],
                '尚未解释缺行情日数': row['daily_unexplained_candidate_missing_dates'],
                '交易日历尚未取得代码数': row['calendar_unknown_candidate_provider_codes'],
                '日期冲突代码数': row.get('provider_codes_with_unresolved_boundary_conflict', '原报告未单列'),
                '全市场回测资格': '未取得', '原始统计': row,
            })
        for row in records:
            sink.append('scope_registry', row)
        for row in gaps['records']:
            if row['provider_code'] not in codes:
                raise ValueError('GAP_IDENTITY_NOT_IN_REGISTRY')
            sink.append('scope_gaps', row)
        seen = set()
        with (root / yearly['detailed_availability']['path']).open(encoding='utf-8-sig', newline='') as source:
            for row in csv.DictReader(source):
                key = row['provider_code'], row['year']
                if key in seen or key[0] not in codes or row['trading_qualification'] != 'not_granted':
                    raise ValueError('INVALID_SECURITY_YEAR_OR_QUALIFICATION')
                seen.add(key)
                sink.append('scope_security_years', row)
                count += 1
        refs = sink.finish()
        store.publish_detail_files(refs['detail_id'])
    except BaseException:
        sink.abort()
        raise
    sources = []
    for name, entry in sorted(files.items()):
        identity = _copy_source(store, entry['path'], entry['sha256'], entry['bytes'])
        sources.append({'name': name, 'id': identity, 'sha256': entry['sha256'], 'bytes': entry['bytes']})
    payload = {
        'schema_version': 'lqw-scope-coverage-document-v1',
        'title': f'2012年起沪深北历史候选范围 · {version}',
        'qualification_granted': False,
        'summary': {
            '报告日期': yearly['created_at_utc'], '报告年份': [r['year'] for r in years],
            '原始候选登记行数': len(records), '逐证券年度明细行数': count,
            '历史范围完整性': '仍有缺口；候选登记不等于完整历史股票名单',
            '全市场回测资格': '未取得；逐证券缺口见明细',
            '数据口径': '当前取得的历史资料；未证明历史原始发布版本',
            '备份内容': '包含本报告、候选登记、逐年明细及来源索引原件；索引指向的全部市场原始响应另见完整研究备份',
            '来源原件回执数': len(inventory['original_primary_receipts']),
        },
        'detail_refs': refs, 'source_files': sources,
    }
    return store.add_document('scope_coverage', payload, 'scope-coverage-' + digest(payload))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--evidence-root', required=True)
    parser.add_argument('--version', required=True)
    args = parser.parse_args()
    result = publish(Store(args.workspace), args.evidence_root, args.version)
    print(json.dumps({'id': result['id'], 'tables': result['detail_refs']['tables']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
