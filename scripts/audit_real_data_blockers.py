"""Offline evidence inventory: distinguish unavailable inputs from unfinished work."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

from lqw.ingestion import validate_collection, iter_collection_rows

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE / 'workspaces/round2-real-data'
MANIFEST = '72ceb00fcf2ee00835583a4bd8552874337e90b6876cbdab09715e6cebe28df5'


def main():
    manifest = validate_collection(ROOT, MANIFEST)
    tables = defaultdict(list)
    for item in iter_collection_rows(ROOT, MANIFEST, manifest=manifest):
        tables[item['api']].append(item['record'])
    with sqlite3.connect((ROOT / 'workspace.sqlite3').as_uri() + '?mode=ro', uri=True) as db:
        documents = dict(db.execute('SELECT kind,COUNT(*) FROM documents GROUP BY kind'))
        latest_id, latest_raw = db.execute("SELECT id,payload FROM documents WHERE kind='normalization' ORDER BY created_at DESC LIMIT 1").fetchone()
        latest = json.loads(latest_raw)
    boundary_path = BASE / 'evidence/round2/real-boundary-sample.json'
    boundary = json.loads(boundary_path.read_bytes())
    receipts = [json.loads((BASE / row['receipt_path']).read_bytes()) for row in boundary['results'] if row.get('receipt_path')]
    receipt_checks = []
    for row in boundary['results']:
        if not row.get('receipt_path'):
            continue
        raw = (BASE / row['receipt_path']).read_bytes()
        receipt_checks.append({'path': row['receipt_path'], 'sha256_valid': hashlib.sha256(raw).hexdigest() == row['receipt_sha256']})
    source_index = json.loads((BASE / 'evidence/round2/boundary-public-sources/index.json').read_bytes())
    source_checks = []
    for source in source_index['sources']:
        checked = dict(source)
        if source.get('local_path'):
            raw = (BASE / source['local_path']).read_bytes()
            checked['saved_bytes_and_hash_valid'] = len(raw) == source['bytes'] and hashlib.sha256(raw).hexdigest() == source['sha256']
        source_checks.append(checked)
    master = tables['stock_basic']
    master_dates = {row['ts_code']: {'list_date': row.get('list_date'), 'delist_date': row.get('delist_date'), 'list_status': row.get('list_status')}
                    for row in master if row['ts_code'] in {'600837.SH', '601211.SH', '300799.SZ', '920171.BJ', '832171.BJ'}}
    matching = [row for row in tables['bse_mapping'] if row.get('o_code') == '832171.BJ' or row.get('n_code') == '920171.BJ']
    findings = [
        {'id': 'permissions', 'classification': 'no_observed_permission_denial',
         'finding': '原24块已存响应以及新增17次样本均没有permission_denied。名称历史及分红接口已返回非空，不能称为尚无权限。',
         'limit': '这不等于未查询接口、全历史范围、长期频率或付费额度已全部验证。'},
        {'id': 'collection_scope', 'classification': 'preparation_not_previously_done',
         'finding': '原全市场集合只含2026-09-30；当前主表有退市身份，不等于已经拉取跨退市/换股/换码历史。此次新增原始边界样本补齐了最小观察，尚不是完整归一化集合。'},
        {'id': 'namechange_dividend', 'classification': 'available_raw_preparation',
         'finding': '已取3份名称历史和4份分红历史。dividend不提供完整配股/吸收合并全部权益阶段，空事件或复权因子不能证明零事件。'},
        {'id': 'vendor_code', 'classification': 'local_code_gap_identified_and_source_fix_under_verification',
         'finding': '旧码832171.BJ在2025-09-25至09-30返回空；新码920171.BJ同区间4行。旧normalizer把取数键当实际交易别名，真实生效日不改时4行不能解析。新增独立vendor_code_mappings与trading_code修根因。',
         'reproduction': 'evidence/round2/vendor-code-gap-reproduction.json',
         'limits': '源码修复和合成测试不是实际人工作证；真实资料仍未建立已审包、未生成真实snapshot。'},
        {'id': 'price_limit_exemption', 'classification': 'local_code_fix_with_official_source_gathered_not_human_reviewed',
         'finding': '300799.SZ的2024-07-08供应商限价上限999999.999、下限0.01；已保存并核对官方入整理期PDF，正文明确首日无限价、后续20%。源码现使有来源的豁免优先且绑定完整事实公开指纹，供应商原数值和冲突记录保留；不能凭极值自动推断。精确首次披露时点和真实事实包仍未审。'},
        {'id': 'raw_b_share_scope', 'classification': 'local_code_fix_requires_real_classification_evidence',
         'finding': '源码新增只支持b_share的raw_scope_exclusions，按API/原码/日期/集合版本限定，禁止排除任何A主表/交易别名/供应商映射目标，并逐条保留原值与排除来源。未声称真实79条额外限价代码均为B股，真实分类仍未完成。'},
        {'id': 'official_sources', 'classification': 'partly_gathered_public_source_preparation',
         'finding': '已保存5份官方托管原文，包括海通终止上市、左江摘牌和首日无限价公告、北交所代码表及海通较晚合并摘要。北交所切换通知能经官方搜索定位，但本机直接下载遇到302/403；这是该次公共网页获取限制，不是Tushare权限结论。'},
        {'id': 'publication_vintage', 'classification': 'unresolved_evidence_requirement',
         'finding': '原全市场样本仍有16716项逐字段时点/版本证明缺失。当天下载、网页路径日期和目前查询到的历史值不能自动证明当时可知；部分公开文档晚于事件，不能倒填known_at。'},
        {'id': 'human_review', 'classification': 'human_evidence_review_not_performed',
         'finding': '数据库没有evidence_pack/evidence_review/snapshot。本轮不伪造人类审查或授信。必须先做好可核对事实与原文包，才有可交给人审的具体材料。'},
    ]
    report = {
        'schema_version': 'lqw-real-data-blocker-audit-v1', 'generated_at': datetime.now(timezone.utc).isoformat(),
        'scope': '第二轮旧全市场单日集合及新增17次小范围事件边界回执；全历史未采集。',
        'old_collection': {'manifest_id': MANIFEST, 'validation': 'passed', 'files': len(manifest['files']),
                           'requests': len(manifest['metadata']['requests']), 'receipts': len(manifest['metadata']['receipts']),
                           'request_status_counts': dict(Counter(row['status'] for row in manifest['metadata']['requests'])),
                           'receipt_status_counts': dict(Counter(row['status'] for row in manifest['metadata']['receipts'])),
                           'config': manifest['metadata']['config'], 'table_rows': {api: len(rows) for api, rows in tables.items()},
                           'master_status_counts': dict(Counter(row['list_status'] for row in master)),
                           'selected_master_rows': master_dates, 'selected_bse_mapping': matching,
                           'mapping_list_date_is_code_effective_date': False},
        'latest_normalization': {'id': latest_id, 'status': latest['status'], 'snapshot_id': latest['snapshot_id'],
                                 'counts': latest['report']['counts'],
                                 'issues': [{key: item[key] for key in ('contract', 'code', 'count')} for item in latest['report']['issues']]},
        'document_kind_counts': documents, 'new_boundary_requests': {
            'attempts': sum(row['result'].get('attempts', 0) for row in receipts), 'rows': sum(row['result'].get('row_count', 0) for row in receipts),
            'status_counts': boundary['status_counts'], 'receipt_hashes': receipt_checks,
            'phase2_attempts': boundary['phase2_attempts_upper_bound'], 'combined_round2_attempts': boundary['combined_round2_attempts_upper_bound'],
            'budget_pass': boundary['budget_pass'], 'report_path': boundary_path.relative_to(BASE).as_posix()},
        'portable_boundary_receipts_index': 'evidence/round2/real-boundary-receipts/index.json',
        'official_public_sources': source_checks,
        'bse_notice_search_observation': {'url': 'https://www.bse.cn/important_news/200026735.html',
            'title': '关于北交所存量上市公司代码切换上线的通知', 'publication_date_on_search_result': '2025-09-12',
            'effective_date_on_search_result': '2025-10-09', 'original_html_saved': False,
            'search_result_is_not_original_file': True, 'subsequent_direct_probe_status': 403},
        'findings': findings,
        'next_order': ['完成并独立复核已发现的本机表达性缺口，重新打包后再验收。',
                       '仅用已有回执和已保存原文建立明确限定证券/日期的候选事实包，保留未确认的权益阶段和公开时间。',
                       '补齐实际来源与时点版本后提交人工逐项审查；不让用户用空的通过勾选代替证据。',
                       '只有真实边界全链通过，才另定全历史范围与预算。'],
        'assurance': {'old_collection_written': False, 'real_human_review_created': False, 'real_verified_snapshot_created': False,
                      'tushare_requests_during_this_audit': 0, 'purchases': 0}
    }
    path = BASE / 'evidence/round2/real-data-blocker-audit.json'
    path.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    print(json.dumps({'audit': path.relative_to(BASE).as_posix(), 'old_collection_validation': 'passed',
                      'new_attempts': report['new_boundary_requests']['attempts'], 'new_rows': report['new_boundary_requests']['rows'],
                      'combined_round2_attempts': report['new_boundary_requests']['combined_round2_attempts'],
                      'raw_receipts_intact': all(row['sha256_valid'] for row in receipt_checks)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
