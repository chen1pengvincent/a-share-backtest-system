"""Assemble the preregistered real merger case from retained bytes, offline.

The independent source-meaning review is an input, not a qualification badge.
Keep a blocked complete compile and the narrower terms replay separately.
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import shutil
import sys

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from lqw.contracts import ResearchBlocked
from lqw.data import canonical
from lqw.corporate_actions import RESEARCH_VERSION, terms_hash
from lqw.conversion_claim import VERSION as CLAIM_VERSION, ROLE, VALUATION
from lqw.identity_scope import VERSION as SCOPE_VERSION
from lqw.intraday_halts import OPENING_POLICY
from lqw.share_exchange_inputs import VERSION as EXCHANGE_VERSION, compile_share_exchanges
from lqw.multiyear_inputs import VERSION, check_bundle, compile_inputs, day
from lqw.multiyear_provider import now, validate_tushare
from scripts.delivery_resources import reserve, finish, CATEGORY_KEYS

ROOT = BASE / 'evidence/multiyear-research-20261011'
OLD = ROOT / 'frozen-inputs-shsz-v1'
OUT = ROOT / 'review/native-haitong-candidate-v1'
SID = 'CN_A_SH_600837_19940224'
TARGET = 'CN_A_SH_601211_20150626'
CODES = {'600837.SH', '601211.SH'}


def sha(raw): return hashlib.sha256(raw).hexdigest()
def read(path): return json.loads(path.read_bytes())


def prepare():
    semantic_path = ROOT / 'review/issuer-terms-semantic-review-v2.json'
    assert sha(semantic_path.read_bytes()) == 'ced92a0abe640ca40d26f6e166f60766bb0effe63528051a14cab474cb6cdbc3'
    semantic = read(semantic_path)
    old_manifest = read(OLD / 'manifest.json')
    rules = [r for r in read(OLD / 'rules.json') if r['board'] == 'SH_MAIN']
    refs = {ref for r in rules for ref in r['source_refs']}
    files, inventory = {}, {}
    def add(source, relative, expected=None):
        raw = source.read_bytes(); digest = sha(raw)
        if expected is not None: assert digest == expected
        assert relative not in inventory or inventory[relative]['sha256'] == digest
        files[relative] = source
        inventory[relative] = {'source': str(source.relative_to(BASE)), 'bytes': len(raw), 'sha256': digest}
    manifest = {'schema_version': VERSION, 'plan_file': 'plan.json', 'identities_file': 'identities.json',
                'rules_file': 'rules.json', 'primary': [], 'secondary': [], 'proofs': [], 'legacy_primary': []}
    raw = {}
    for directory in ['primary', 'purpose/primary', 'universe/primary']:
        for path in sorted((ROOT / directory).glob('*.json')):
            value = read(path); call = value.get('call', {}); params = call.get('params', {}); api = call.get('api')
            selected = ((directory == 'primary' and (api == 'index_daily' or (api == 'trade_cal' and params['exchange'] == 'SSE')))
                or (directory == 'purpose/primary' and params.get('ts_code') in CODES)
                or (directory == 'universe/primary' and api == 'stock_basic' and params.get('exchange') == 'SSE'
                    and params.get('list_status') in {'L', 'D'}))
            if not selected: continue
            validate_tushare(value, path.parent, call)
            assert value.get('id') == sha(canonical({k: v for k, v in value.items() if k != 'id'}))
            assert value['result']['at_limit'] is False
            relative = str(path.relative_to(ROOT)); add(path, relative)
            body = path.parent / value['body_path']; add(body, str(body.relative_to(ROOT)), value['body_sha256'])
            manifest['primary'].append({'path': relative, 'body_root': directory})
            raw.setdefault(api, []).extend(value['result']['rows'])
    for proof in old_manifest['proofs']:
        if proof['id'] not in refs: continue
        relative = 'proofs/rules/' + proof['id']
        add(OLD / proof['path'], relative, proof['sha256'])
        manifest['proofs'].append({**deepcopy(proof), 'path': relative})
    for key in ('haitong-implementation', 'haitong-listing'):
        source = semantic['sources'][key]; relative = 'proofs/' + key + '.pdf'
        add(BASE / source['body']['file'], relative, source['body']['sha256'])
        manifest['proofs'].append({'id': key, 'path': relative, 'sha256': source['body']['sha256'],
            'url': source['url'], 'meaning': '发行人实施及上市公告；具体时刻未知，日期与过渡请求权角色按独立语义审查逐字段保留。'})
        add(BASE / source['metadata']['file'], 'provenance/' + key + '.json', source['metadata']['sha256'])
    add(semantic_path, 'provenance/issuer-terms-semantic-review-v2.json')
    add(ROOT / 'purpose-samples-v2.json', 'provenance/purpose-samples-v2.json')
    add(OLD / 'plan.json', 'provenance/parent-shsz-plan.json')
    add(OLD / 'manifest.json', 'provenance/parent-shsz-manifest.json')
    initial = max((r for r in raw['daily'] if r['ts_code'] == '601211.SH' and r['trade_date'] < '20250304'), key=lambda r: r['trade_date'])
    assert initial['trade_date'] == '20250303' and str(initial['close']) == '17.88'
    plan = deepcopy(read(OLD / 'plan.json'))
    plan.update(id='haitong-share-conversion-2012-candidate-v1', frozen_at=now(),
        parent_plan_sha256=sha((OLD / 'plan.json').read_bytes()),
        identity_scope_contract=SCOPE_VERSION, share_exchange_contract=EXCHANGE_VERSION,
        intraday_halt_policy=OPENING_POLICY)
    plan.pop('market_partition_policy', None)
    plan['question'] = '预登记海通历史身份在2012起固定MA20账户中，能否按真实条款承接国泰君安股份，并保持成本、不可卖请求权和共享现金连续？'
    plan['selection'] = {'scope_kind': 'registered_haitong_merger_candidate', 'security_ids': [SID, TARGET],
        'vendor_codes': ['600837.SH', '601211.SH'], 'no_substitution': True,
        'strategy_security_ids': [SID], 'supporting_security_ids': [TARGET],
        'supporting_holdings_policy': 'existing_strategy_rebalance_may_liquidate_no_new_buy',
        'rule': '沿用收益观察前登记的海通用途；承接身份用于权益及已有持仓，不新增为本候选策略买入证券。其他用途与总体范围保留。'}
    plan['strategy'] = {'kind': 'moving_average', 'lookback': 20, 'weights': {SID: '.95'}, 'priority': [SID], 'price_basis': 'raw'}
    plan['allowed_conclusions'] = '本文件是全范围真实输入候选；只有完整编译、账户核对和本机验收后才可授予范围资格。条款组件通过不等于账户通过。'
    plan['pre_freeze_observation'] = {'purpose_selection_preceded_returns': True, 'candidate_returns_calculated': False,
        'prior_other_scope_returns_observed': True, 'known_gaps': ['opening_halt', 'three_unmatched_factors', 'target_IPO_price_rules_not_yet_qualified']}
    plan['execution_assumptions']['share_exchange_cash_election'] = '明确放弃本次可选现金；未行权旧股按0.62转换。不把现金选择权定价当自动补偿。'
    plan['execution_assumptions']['pending_conversion'] = '3月4日起记不可卖待换股请求权；3月13日只是登记完成上界，实际登记日未知；3月17日才转可卖股份。以已知承接证券收盘价作研究估值，非发行人公允价值保证。'
    def stage(phase, date, terms, refs, published):
        return {'date': date, 'known_at': None, 'publication_date_evidence': published,
            'model_available_at': date + ('T15:00:00+08:00' if phase == 'registration' else 'T09:30:00+08:00'),
            'source_refs': refs, 'terms': terms, 'terms_sha256': terms_hash(terms)}
    event = {'schema_version': RESEARCH_VERSION, 'id': SID + '/share_exchange/2025-03-04',
        'security_id': SID, 'kind': 'share_exchange', 'conversion_election': 'decline_cash_option_share_conversion_only',
        'stages': {'registration': stage('registration', '2025-03-03', {}, ['haitong-implementation'], '2025-03-01'),
            'entitlement': stage('entitlement', '2025-03-04', {'target_security_id': TARGET, 'shares_per_old_share': '0.62',
                'cash_per_old_share': '0', 'reference_price': '17.88'}, ['haitong-implementation'], '2025-03-01'),
            'share_listing': stage('share_listing', '2025-03-17', {}, ['haitong-listing'], '2025-03-14')},
        'transition_claim': {'schema_version': CLAIM_VERSION, 'date_role': ROLE, 'recognition_date': '2025-03-04',
            'actual_registration_date': None, 'registration_completed_by': '2025-03-13',
            'completion_date_role': 'confirmation_received_upper_bound', 'completion_publication_date': '2025-03-14',
            'valuation': {'method': VALUATION, 'initial_price_date': '2025-03-03', 'initial_price': '17.88'}}}
    def bind(value, refs, locator): return {'value': value, 'source_refs': refs, 'locator': locator}
    mapped = {'security_id': bind(SID, ['haitong-implementation'], '物理第2页提示2/3、第5页二；旧股代码600837与冻结主表稳定身份对应'),
        'conversion_election': bind(event['conversion_election'], ['haitong-listing'], '物理第31页（四）：未行权剩余股份转换；本计划显式选择不行使现金选择权，政策字符串为研究选择而非公告原句')}
    for phase, item in event['stages'].items():
        refs = item['source_refs']; locator = '实施公告物理第2/5/6页；3/4为过渡请求权研究节点，不是新股实际登记' if phase != 'share_listing' else '上市公告物理第3/4页；公告末页署日3/14与URL3/13分别保留'
        mapped[phase] = {'date': bind(item['date'], refs, locator),
            'publication_date_evidence': bind(item['publication_date_evidence'], refs, '公告末页署日；原始盘中公开时刻未知')}
        for key, value in item['terms'].items():
            if key == 'reference_price': continue
            loc = '实施公告物理第5页二：海通A股按0.62转换国泰君安A股'
            if key == 'cash_per_old_share': loc = '实施公告物理第5页二股数转换条款；本计划不行使现金选择权，0为此明确研究场景的非现金转换，不是自动现金补偿'
            mapped[phase]['terms.' + key] = bind(value, refs, loc)
    mapped['transition_claim'] = {key: bind(event['transition_claim'][key], ['haitong-listing'],
        '物理第4/5页3/13取得变更登记证明，仅作完成上界；公告末页署日3/14')
        for key in ('registration_completed_by', 'completion_publication_date')}
    entries = [{'event': event, 'fractional_allocation_policy': 'integral_or_block', 'field_evidence': mapped}]
    manifest['reviewed_share_exchanges'] = entries
    plan.update(share_exchange_events_sha256=sha(canonical(entries)),
        share_exchange_event_sha256={event['id']: sha(canonical(event))},
        share_exchange_cash_elections={event['id']: event['conversion_election']},
        share_exchange_claim_contract=CLAIM_VERSION, share_exchange_transition_claims={event['id']: event['transition_claim']})
    identities = []
    for code, sid in [('600837.SH', SID), ('601211.SH', TARGET)]:
        master = [r for r in raw['stock_basic'] if r['ts_code'] == code]; assert len(master) == 1
        r = master[0]
        identities.append({'security_id': sid, 'vendor_code': code, 'name': r['name'], 'exchange': 'SSE', 'board': 'SH_MAIN',
            'list_date': day(r['list_date']), 'delist_date': day(r['delist_date']), 'interval_status': 'reviewed',
            'source_refs': ['provenance/purpose-samples-v2.json', 'universe/primary/stock_basic', 'haitong-implementation']})
    return files, inventory, manifest, plan, identities, rules


def main():
    if OUT.exists(): raise ValueError('CANDIDATE_EXISTS_PRESERVE_ORIGINAL')
    files, inventory, manifest, plan, identities, rules = prepare()
    OUT.mkdir(); bundle = OUT / 'input-candidate'; bundle.mkdir()
    original_bytes = sum(item['bytes'] for item in inventory.values())
    bound = original_bytes + 16 * 1024**2
    stage_id, storage_plan = reserve('freeze_haitong_real_candidate_v1', [OUT], bound, bound,
        {key: bound if key == 'temporary' else 0 for key in CATEGORY_KEYS},
        {'source_inventory': inventory, 'source_bytes': original_bytes, 'metadata_and_ledger_margin_bytes': 16 * 1024**2,
         'network_requests': 0, 'purpose': 'real complete candidate plus separately scoped terms component; no account or qualification'},
        ROOT / 'haitong-candidate-storage-preflight-v1.json', registration_path=ROOT / 'resource-storage-registration-v3.json')
    for relative, source in files.items():
        target = bundle / relative; target.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(source, target)
        assert sha(target.read_bytes()) == inventory[relative]['sha256']
    for name, value in [('plan.json', plan), ('identities.json', identities), ('rules.json', rules)]:
        (bundle / name).write_bytes(canonical(value))
    manifest['files'] = [{'path': str(p.relative_to(bundle)), 'bytes': p.stat().st_size, 'sha256': sha(p.read_bytes())}
        for p in sorted(bundle.rglob('*')) if p.is_file()]
    manifest['id'] = sha(canonical(manifest)); (bundle / 'manifest.json').write_bytes(canonical(manifest))
    checked = check_bundle(bundle)
    raw = checked[2]
    calendar = sorted(day(r['cal_date']) for r in raw['trade_cal'] if str(r['is_open']) == '1' and plan['dates']['raw_start'] <= day(r['cal_date']) <= plan['dates']['raw_end'])
    target_rows = [{'security_id': TARGET, 'date': day(r['trade_date']), 'close': str(r['close']), 'known_at': None,
        'model_available_at': day(r['trade_date']) + 'T15:00:00+08:00'} for r in raw['daily'] if r['ts_code'] == '601211.SH']
    events, checks = compile_share_exchanges(bundle, manifest, plan, identities, calendar, target_rows)
    report = {'schema_version': 'lqw-haitong-real-candidate-review-v1', 'created_at': now(), 'manifest_id': manifest['id'],
        'input_candidate': str(bundle.relative_to(BASE)), 'dates': plan['dates'], 'source_inventory': inventory,
        'source_receipts_redecoded': len(manifest['primary']), 'network_requests': 0, 'account_runs': 0,
        'source_bound_share_component': {'events': events, 'checks': checks,
            'scope': 'Real original bytes and complete explicit terms; target initial price only checked against retained source, not whole price-history qualification'},
        'overall_historical_market_goal_complete': False, 'candidate_qualification_granted': False}
    try:
        data, quality = compile_inputs(bundle)
        report['complete_compile'] = {'status': 'passed', 'bars': len(data['bars']), 'events': len(data['corporate_actions'])}
        (OUT / 'compiled-quality.json').write_bytes(canonical(quality))
    except ResearchBlocked as error:
        report['complete_compile'] = {'status': 'blocked', 'code': error.code, 'message': str(error)}
    report_path = OUT / 'review.json'; report_path.write_bytes(canonical(report))
    finish(stage_id, storage_plan, {'candidate_manifest_id': manifest['id'], 'status': report['complete_compile'],
        'review_path': str(report_path.relative_to(ROOT)), 'review_sha256': sha(report_path.read_bytes()),
        'account_runs': 0, 'candidate_qualification_granted': False}, ROOT / 'haitong-candidate-storage-completion-v1.json')
    print(json.dumps({'report': str(report_path), 'sha256': sha(report_path.read_bytes()), 'complete_compile': report['complete_compile']}, ensure_ascii=False))


if __name__ == '__main__': main()
