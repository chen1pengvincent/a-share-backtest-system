"""Freeze preregistered shared-cash input scopes; no returns and no networking."""
import argparse,copy,json,shutil
from datetime import date,timedelta
from pathlib import Path
from lqw.data import canonical
from lqw.multiyear_provider import digest
from lqw.multiyear_inputs import check_bundle
BASE=Path(__file__).resolve().parents[1];ROOT=BASE/'evidence/multiyear-research-20261011'
SID='CN_A_SH_600000_19991110'


def main():
    p=argparse.ArgumentParser();p.add_argument('--trading-catalog',required=True);p.add_argument('--minimum-zero',action='store_true');args=p.parse_args()
    out=ROOT/('frozen-inputs-shsz-min0-v1' if args.minimum_zero else 'frozen-inputs-shsz-v1')
    if (out/'manifest.json').exists():print(check_bundle(out)[0]['id']);return
    if out.exists():raise ValueError('INCOMPLETE_DESTINATION_RETAIN_FOR_REVIEW')
    shutil.copytree(ROOT/'frozen-inputs-pingan-v2',out)
    manifest=json.loads((out/'manifest.json').read_bytes());(out/'manifest.json').unlink();manifest.pop('id');manifest['files']=[]
    shutil.copy2(ROOT/'research-plan-v1-shsz.json',out/'plan.json')
    def add_primary(directory,predicate,destination):
        dest=out/destination;dest.mkdir(parents=True,exist_ok=True)
        for path in sorted(directory.glob('*.json')):
            value=json.loads(path.read_bytes())
            if not predicate(value.get('call',{})):continue
            shutil.copy2(path,dest/path.name)
            body=value['body_path'];(dest/body).parent.mkdir(parents=True,exist_ok=True);shutil.copy2(directory/body,dest/body)
            manifest['primary'].append({'path':destination+'/'+path.name,'body_root':destination})
    add_primary(ROOT/'purpose/primary',lambda c:c.get('params',{}).get('ts_code')=='600000.SH','sh-primary')
    add_primary(ROOT/'universe/primary',lambda c:c.get('api')=='stock_basic' and c['params']=={'exchange':'SSE','list_status':'L'},'sh-master')
    shutil.copytree(ROOT/'purpose/secondary',out/'sh-secondary')
    for path in sorted((out/'sh-secondary').glob('*.receipt.json')):
        value=json.loads(path.read_bytes());call=value['call']
        if call['params'].get('symbol') not in {'600000','sh600000'}:continue
        purpose={'stock_zh_a_daily':'prices/','stock_fhps_detail_em':'dividends/'}[call['function']]+SID
        manifest['secondary'].append({'path':'sh-secondary/'+path.name,'body_root':'sh-secondary','format':'multiyear_akshare','function':call['function'],'params':call['params'],'purpose':purpose})
    identities=json.loads((out/'identities.json').read_bytes())
    identities.append({'security_id':SID,'vendor_code':'600000.SH','name':'浦发银行','exchange':'SSE','board':'SH_MAIN','list_date':'1999-11-10','delist_date':None,
        'interval_status':'reviewed','identity_basis':'预登记用途样本；Tushare当前全身份主表与历史名称及SSE实际上市资料核对。','source_refs':['sh-master/stock_basic','sh-primary/namechange','purpose-sample-listing-intervals-v1']})
    (out/'identities.json').write_bytes(canonical(identities))
    def add_proof(proof,root):
        source=root/proof['path']
        if digest(source.read_bytes())!=proof['sha256']:raise ValueError('PROOF_CHANGED')
        existing=[q for q in manifest['proofs'] if q['id']==proof['id']]
        if existing:
            if existing[0]['sha256']!=proof['sha256']:raise ValueError('PROOF_ID_COLLISION')
            return
        dest='proofs/'+source.name;shutil.copy2(source,out/dest)
        manifest['proofs'].append({**proof,'path':dest})
    for stamp in ('20180816','20180828','20230601'):
        path=ROOT/'review'/('spdb-factor-anomaly-'+stamp+'-audit-v1.json');audit=json.loads(path.read_bytes());dest='reviews/'+path.name;shutil.copy2(path,out/dest)
        for proof in audit['official_document_sources']:
            add_proof({**proof,'meaning':'发行人报告事后核对普通股权益；未证明因子变化原因，不进入策略决策信息集。'},ROOT/'review')
        d=audit['anomaly_date'];daily=audit['primary_window']['daily'];current=next(r for r in daily if r['trade_date']==d.replace('-',''));prior=max((r for r in daily if r['trade_date']<d.replace('-','')),key=lambda r:r['trade_date'])
        manifest['reviewed_factor_dispositions'].append({'security_id':SID,'date':d,'observed':{'factor_before':audit['checks']['factor_previous'],'factor_after':audit['checks']['factor_current'],
            'prior_close':str(prior['close']),'current_pre_close':str(current['pre_close'])},'factor_cause':'unresolved','capability':'raw_price_account_only_factor_not_qualified',
            'source_refs':[r['id'] for r in audit['official_document_sources']],'audit_file':dest,'audit_sha256':digest(path.read_bytes()),'evidence_boundary':'逐项保留原因未知的因子变化；发行人报告及原价/权益核对只授原价账户能力。'})
    fee_root=ROOT/'independent-account/fee-model-shanghai-v1';fee=json.loads((fee_root/'fee-model.json').read_bytes());shutil.copy2(fee_root/'fee-model.json',out/'shanghai-fee-model.json')
    for proof in fee['proofs']:add_proof(proof,fee_root)
    cat_path=Path(args.trading_catalog);catalog=json.loads(cat_path.read_bytes());shutil.copy2(cat_path,out/'shanghai-trading-catalog.json')
    for proof in catalog['proofs']:add_proof(proof,cat_path.parent)
    schedule=fee['preregistered_alternative' if args.minimum_zero else 'baseline']['transfer_schedule']
    rules=json.loads((out/'rules.json').read_bytes())
    # Intersect source trading, transfer and stamp intervals; no newer rule is
    # applied before its effective date and no day is silently omitted.
    for trading in catalog['segments']:
        for transfer in schedule:
            for stamp in fee['stamp_tax_sell_schedule']:
                first=max('2012-01-01',trading['effective_from'],transfer['effective_from'],stamp['effective_from'])
                last=min('2026-10-09',trading.get('effective_to') or '9999-12-31',transfer.get('effective_to') or '9999-12-31',stamp.get('effective_to') or '9999-12-31')
                if first>last:continue
                rule={k:v for k,v in trading.items() if k not in {'id','effective_from','effective_to','source_refs'}}
                rule.update({k:v for k,v in transfer.items() if k in {'transfer_basis','transfer_fee','transfer_minimum','face_value','evidence_classification'}})
                rule.update(id='sh-main-'+first,board='SH_MAIN',state='normal',effective_from=first,effective_to=last,stamp_tax_sell=stamp['stamp_tax_sell'],known_at=None,
                    source=fee['report_required_disclosure'],source_refs=sorted(set(trading['source_refs']+transfer['source_refs']+stamp['source_refs'])))
                rules.append(rule)
    manifest['fee_scenario']=fee['preregistered_alternative' if args.minimum_zero else 'baseline']['scenario_id']
    (out/'rules.json').write_bytes(canonical(rules))
    for file in sorted(out.rglob('*')):
        if file.is_file():manifest['files'].append({'path':file.relative_to(out).as_posix(),'bytes':file.stat().st_size,'sha256':digest(file.read_bytes())})
    manifest['id']=digest(canonical(manifest));(out/'manifest.json').write_bytes(canonical(manifest))
    print(check_bundle(out)[0]['id'])

if __name__=='__main__':main()
