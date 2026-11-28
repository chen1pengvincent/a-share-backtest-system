"""Freeze the registered STAR purpose sample before observing its returns."""
import argparse
import copy
import json
from pathlib import Path
import shutil

from lqw.data import canonical
from lqw.multiyear_inputs import VERSION, check_bundle
from lqw.multiyear_provider import digest, now

ROOT = Path(__file__).resolve().parents[1] / 'evidence/multiyear-research-20261011'
SID = 'CN_A_SH_688001_20190722'
CODE = '688001.SH'


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--trading-catalog', required=True)
    args = parser.parse_args()
    out = ROOT / 'frozen-inputs-star-v1'
    if (out / 'manifest.json').exists():
        print(check_bundle(out)[0]['id'])
        return
    if out.exists():
        raise ValueError('INCOMPLETE_DESTINATION_RETAIN_FOR_REVIEW')
    catalog_path = Path(args.trading_catalog).resolve()
    catalog = json.loads(catalog_path.read_bytes())
    audit_path = ROOT / 'review/688001-rule-derived-limit-review-v1.json'
    audit = json.loads(audit_path.read_bytes())
    disposition = {'security_id': SID, 'code': CODE, 'date': '2019-10-28',
                   'audit_file': 'reviews/' + audit_path.name,
                   'audit_sha256': digest(audit_path.read_bytes()),
                   'source_refs': [p['id'] for p in audit['official_document_sources']]}
    parent = ROOT / 'research-plan-v1-shsz.json'
    plan = json.loads(parent.read_bytes())
    plan.update(id='star-listing-purpose-2012-v1', frozen_at=now(),
                parent_plan_sha256=digest(parent.read_bytes()),
                market_rule_contract='dated-normal-price-limit-v1',
                intraday_halt_policy='explicit_interval_after_open_with_complete_daily_prices',
                reviewed_model_limit_policy=[disposition])
    plan.pop('historical_shanghai_fee_model', None)
    plan['question'] = '2012起现金账户在科创证券真实上市后运行固定MA20，能否正确处理板块限制、上市初期、日内临停、税费与权益，并逐日独立核对？'
    plan['selection'] = {'scope_kind': 'registered_star_listing_purpose',
        'security_ids': [SID], 'vendor_codes': [CODE], 'current_label': '华兴源创历史身份',
        'no_substitution': True,
        'rule': '沿用收益观察前purpose-samples-v2登记的科创用途身份；不删首5日、不改变2012评价起点，上市前保留现金。'}
    plan['strategy'] = {'kind': 'moving_average', 'lookback': 20, 'price_basis': 'raw',
                        'weights': {SID: '.95'}, 'priority': [SID]}
    plan['signal_contract']['formula'] = '真实上市后累积20个有效日线收盘价，收盘高于含当日的20日均价时目标95%，否则0；不足20日不买入。'
    plan['account']['scope'] = '科创板普通状态日频研究；按日期适用规则和税费。全佣及最低佣金为研究假设，股息税前。'
    plan['account']['execution_limits'] += '科创数量遵循限价申报上限10万股的开盘价代理模型；不代表真实限价委托已送达或撮合。'
    plan['execution_assumptions']['STAR_order_proxy'] = '限价申报数量边界：买卖至少200股，超过按1股递增，余额不足200股须全卖；每笔不超过100000股。成交仍为下一交易日开盘加滑点代理。'
    plan['execution_assumptions']['reviewed_limit_anomaly'] = '仅2019-10-28按冻结官方规则与已核前收推导51.42/34.28，供应商100000/0.01原冲突保留；该字段不是已验证的供应商报价。'
    plan['execution_assumptions']['STAR_intraday_halt'] = '完整日线及明确09:30后起止临停可用于开盘价代理；保留临停原记录，未知原始发布时刻为空。'
    plan['allowed_conclusions'] = '单一已登记科创身份的研究计算验收；不得代表14用途、整个科创板或沪深北历史范围完成。'
    plan['pre_freeze_observation'] = {'pingan_and_shsz_returns_observed': True,
        'STAR_returns_calculated': False, 'purpose_selection_preceded_all_multiyear_returns': True,
        'data_and_rule_findings_observed': '1749价格日、7次现金分配、IPO首日盘中临停、20191028供应商限价冲突；专项审查先于策略收益。'}
    plan['derivations']['prefix_checks'] = ['2019-07-26', '2019-07-29', '2019-10-28',
        '2022-04-29', '2023-08-28', '2025-12-31']
    plan['source_priority_policy']['single_reviewed_limit_exception'] = disposition
    plan_file = ROOT / 'research-plan-v1-star.json'
    if plan_file.exists():
        raise ValueError('STAR_PLAN_ALREADY_EXISTS_REVIEW_INCOMPLETE_FREEZE')
    plan_file.write_bytes(canonical(plan))
    out.mkdir()
    manifest = {'schema_version': VERSION, 'plan_file': 'plan.json',
        'identities_file': 'identities.json', 'rules_file': 'rules.json',
        'primary': [], 'secondary': [], 'proofs': [], 'files': [],
        'reviewed_limit_dispositions': [disposition]}

    def copy_file(source, relative):
        destination = out / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() and destination.read_bytes() != source.read_bytes():
            raise ValueError('DESTINATION_COLLISION')
        shutil.copy2(source, destination)

    def primary(directory, predicate):
        for path in sorted((ROOT / directory).glob('*.json')):
            value = json.loads(path.read_bytes())
            if not predicate(value.get('call', {})):
                continue
            copy_file(path, path.relative_to(ROOT))
            body = ROOT / directory / value['body_path']
            copy_file(body, body.relative_to(ROOT))
            manifest['primary'].append({'path': path.relative_to(ROOT).as_posix(), 'body_root': directory})

    primary('primary', lambda c: c.get('api') == 'index_daily' or
            (c.get('api') == 'trade_cal' and c['params']['exchange'] == 'SSE'))
    primary('purpose/primary', lambda c: c.get('params', {}).get('ts_code') == CODE)
    primary('universe/primary', lambda c: c.get('api') == 'stock_basic' and c['params'] == {'exchange': 'SSE', 'list_status': 'L'})
    narrow = audit['recommended_disposition_proposal']['mandatory_binding_refs']['narrow']
    for key in ('receipt', 'body'):
        copy_file(ROOT / narrow[key]['path'], narrow[key]['path'])
    old = ROOT / 'frozen-inputs-pingan-v2'
    old_manifest = json.loads((old / 'manifest.json').read_bytes())
    shutil.copytree(old / 'legacy-secondary', out / 'legacy-secondary')
    manifest['secondary'] = [p for p in old_manifest['secondary'] if p['purpose'] in {'calendar', 'benchmark'}]
    copy_file(audit_path, disposition['audit_file'])
    copy_file(plan_file, 'plan.json')
    copy_file(catalog_path, 'star-trading-catalog.json')

    def add_proof(proof, source):
        if digest(source.read_bytes()) != proof['sha256']:
            raise ValueError('PROOF_CHANGED')
        existing = next((p for p in manifest['proofs'] if p['id'] == proof['id']), None)
        if existing:
            if existing['sha256'] != proof['sha256'] or existing['url'] != proof['url']:
                raise ValueError('PROOF_ID_COLLISION')
            return
        relative = 'proofs/' + proof['id'] + source.suffix
        copy_file(source, relative)
        manifest['proofs'].append({**proof, 'path': relative})

    for proof in audit['official_document_sources']:
        add_proof({'id': proof['id'], 'sha256': proof['source']['sha256'], 'url': proof['url'],
                   'meaning': '科创历史交易限制、上市日期、数量及盘中临停核对；原始发布时刻未知。'}, ROOT / proof['source']['path'])
    for proof in catalog['proofs']:
        source = Path(proof['path'])
        if not source.is_absolute():
            source = catalog_path.parent / source
        add_proof(proof, source)
    fee_root = ROOT / 'independent-account/fee-model-shanghai-v1'
    fee = json.loads((fee_root / 'fee-model.json').read_bytes())
    rules = []
    for trading in catalog['segments']:
        for transfer in fee['baseline']['transfer_schedule']:
            for stamp in fee['stamp_tax_sell_schedule']:
                first = max('2019-07-22', trading['effective_from'], transfer['effective_from'], stamp['effective_from'])
                last = min('2026-10-09', trading.get('effective_to') or '9999-12-31',
                    transfer.get('effective_to') or '9999-12-31', stamp.get('effective_to') or '9999-12-31')
                if first > last:
                    continue
                rule = copy.deepcopy(trading)
                rule.update({k: v for k, v in transfer.items() if k in {'transfer_basis', 'transfer_fee', 'transfer_minimum', 'evidence_classification'}})
                rule.update(id='star-' + first, board='STAR', state='normal', effective_from=first,
                    effective_to=last, stamp_tax_sell=stamp['stamp_tax_sell'], known_at=None,
                    price_limit_contract='dated-normal-price-limit-v1', normal_price_limit_rate='.20',
                    initial_unrestricted_sessions=5,
                    source='冻结官方日期规则；全佣与开盘成交为明确研究假设。',
                    source_refs=sorted(set(trading['source_refs'] + transfer['source_refs'] + stamp['source_refs'])))
                rules.append(rule)
    needed = {p for rule in rules for p in rule['source_refs']}
    for proof in fee['proofs']:
        if proof['id'] in needed:
            add_proof(proof, fee_root / proof['path'])
    identities = [{'security_id': SID, 'vendor_code': CODE, 'name': '华兴源创', 'exchange': 'SSE',
        'board': 'STAR', 'list_date': '2019-07-22', 'delist_date': None, 'interval_status': 'reviewed',
        'source_refs': ['sse-688001-listing-notice-20190716', 'Tushare/stock_basic', 'Tushare/namechange'],
        'identity_basis': '收益观察前登记用途身份；上交所上市公告与冻结主表/名称记录相符。'}]
    (out / 'identities.json').write_bytes(canonical(identities))
    (out / 'rules.json').write_bytes(canonical(rules))
    for path in sorted(out.rglob('*')):
        if path.is_file():
            manifest['files'].append({'path': path.relative_to(out).as_posix(),
                'bytes': path.stat().st_size, 'sha256': digest(path.read_bytes())})
    manifest['id'] = digest(canonical(manifest))
    (out / 'manifest.json').write_bytes(canonical(manifest))
    print(check_bundle(out)[0]['id'])


if __name__ == '__main__':
    main()
