"""Freeze acquired source files for reproducible research; no network or returns."""
from pathlib import Path
import json
import shutil

from lqw.data import canonical
from lqw.multiyear_provider import digest
from lqw.multiyear_inputs import check_bundle, VERSION

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE / 'evidence/multiyear-research-20261011'
SID = 'CN_A_SZ_SDB_1991'


def main():
    out = ROOT / 'frozen-inputs-pingan-v2'
    if (out / 'manifest.json').is_file():
        print(check_bundle(out)[0]['id'])
        return
    out.mkdir(exist_ok=True)
    shutil.copy2(ROOT / 'research-plan-v5-pingan.json', out / 'plan.json')
    manifest = {'schema_version': VERSION, 'plan_file': 'plan.json', 'identities_file': 'identities.json',
                'rules_file': 'rules.json', 'primary': [], 'legacy_primary': [], 'secondary': [], 'proofs': [], 'files': [],
                'source_alternatives': [
                    {'purpose':'price_comparison', 'first':'AKShare stock_zh_a_hist Eastmoney', 'outcome':'two ProxyError receipts retained',
                     'selected':'AKShare stock_zh_a_daily Sina', 'reason':'unadjusted complete date rows; verify raw decoded data to exclude library forward fill/dedup side effects'}]}
    shutil.copytree(ROOT / 'primary', out / 'primary', dirs_exist_ok=True)
    for file in sorted((out / 'primary').glob('*.json')):
        manifest['primary'].append({'path':file.relative_to(out).as_posix(), 'body_root':'primary'})
    shutil.copytree(ROOT / 'secondary', out / 'secondary', dirs_exist_ok=True)
    secondary = [p for p in (out / 'secondary').glob('*.receipt.json') if json.loads(p.read_bytes()).get('status')=='success']
    if len(secondary) != 1:
        raise ValueError('SECONDARY_SELECTION_MUST_BE_EXPLICIT')
    value=json.loads(secondary[0].read_bytes())
    manifest['secondary'].append({'path':secondary[0].relative_to(out).as_posix(), 'body_root':'secondary',
        'format':'multiyear_akshare', 'function':value['call']['function'], 'params':value['call']['params'], 'purpose':'prices/'+SID})
    legacy = BASE / 'evidence/daily-research-20261011/frozen-inputs-v1'
    shutil.copytree(legacy, out / 'legacy-secondary', dirs_exist_ok=True)
    purposes = {'tool_trade_date_hist_sina':'calendar', 'stock_zh_index_daily':'benchmark',
        'stock_fhps_detail_em':'dividends/'+SID, 'stock_info_sz_name_code':'identity/master', 'stock_info_sz_change_name':'identity/names'}
    for file in sorted((out / 'legacy-secondary/results').glob('*.json')):
        value=json.loads(file.read_bytes())
        function=value['call']['function']
        if value['status']=='success' and function in purposes:
            manifest['secondary'].append({'path':file.relative_to(out).as_posix(), 'body_root':'legacy-secondary/http',
                'format':'legacy_akshare', 'function':function, 'params':value['call']['params'], 'purpose':purposes[function]})
    collection='980ec931e3ddc85cc91e8860939025d3f13097a587c8cc5314ff3a6d22ebcbaa'
    dest=out/'legacy-primary/collections'/collection
    shutil.copytree(BASE/'workspaces/real-pilot-cn-first-bank-2025/collections'/collection, dest, dirs_exist_ok=True)
    manifest['legacy_primary'].append({'workspace':'legacy-primary','collection_id':collection,'tables':['stock_basic','namechange','dividend']})
    identity={'security_id':SID,'vendor_code':'000001.SZ','name':'平安银行（原深圳发展银行）','exchange':'SZSE','board':'SZ_MAIN',
        'list_date':'1991-04-03','delist_date':None,'interval_status':'reviewed',
        'identity_basis':'两渠道上市日一致，2012-08-02更名两渠道日期及简称一致；此前深发展A，同一稳定身份。',
        'source_refs':['legacy-primary/stock_basic','legacy-primary/namechange','legacy-secondary/stock_info_sz_name_code','legacy-secondary/stock_info_sz_change_name']}
    (out/'identities.json').write_bytes(canonical([identity]))
    rulesroot=ROOT/'independent-account/rule-sources'
    proofs={}
    feereview=json.loads((ROOT/'independent-account/historical-fee-review-v1.json').read_bytes())
    for value in feereview['sources']:
        if value.get('content_qualified'):
            proofs[value['file']] = value
    for version in ('v4', 'v5'):
        for value in json.loads((rulesroot/('fetch-manifest-'+version+'.json')).read_bytes()):
            if value['curl_exit']==0 and value['response'].startswith('200 '):
                proofs[value['filename']] = value
    (out/'proofs').mkdir(exist_ok=True)
    for name, value in sorted(proofs.items()):
        path=rulesroot/name
        if digest(path.read_bytes())!=value['sha256']:
            raise ValueError('RULE_SOURCE_HASH')
        shutil.copy2(path,out/'proofs'/name)
        manifest['proofs'].append({'id':name,'path':'proofs/'+name,'sha256':value['sha256'],'url':value['url'],
            'meaning':'公开规则原件；交易数量/价格单位/普通股限价与按日期适用的税费，具体应用见rules.json，佣金为研究假设。'})
    # Preserve the already reviewed 2023 source instead of refetching it.
    oldmanifest=json.loads((legacy/'manifest.json').read_bytes())
    oldproof=oldmanifest['proofs']['trading_rules']
    path=legacy/oldproof['path']; name='szse-2023-rules.pdf'
    shutil.copy2(path,out/'proofs'/name)
    manifest['proofs'].append({'id':name,'path':'proofs/'+name,'sha256':digest(path.read_bytes()),
        'url':oldproof['url'],'meaning':'2023正式深市交易规则普通A股数量、价格单位与非回转约束；与2011、2012、2013及2026原版衔接。'})
    audit_path=ROOT/'review/pingan-factor-anomaly-audit-v1.json'
    audit=json.loads(audit_path.read_bytes())
    (out/'reviews').mkdir(exist_ok=True)
    shutil.copy2(audit_path,out/'reviews/factor-anomaly.json')
    issuer=audit['official_document_sources'][0]
    issuer_path=ROOT/'review'/issuer['path']
    if digest(issuer_path.read_bytes())!=issuer['sha256']:
        raise ValueError('ISSUER_SOURCE_HASH')
    shutil.copy2(issuer_path,out/'proofs/pingan-2024-halfyear-report.pdf')
    manifest['proofs'].append({'id':issuer['id'],'path':'proofs/pingan-2024-halfyear-report.pdf','sha256':issuer['sha256'],
        'url':issuer['url'],'meaning':'2024半年报普通股分配及总股本变化的事后核对；8月发布，不能供6月决策使用；不能解释因子变化原因。'})
    manifest['reviewed_factor_dispositions']=[{'security_id':SID,'date':'2024-06-25',
        'observed':{'factor_before':'125.05','factor_after':'125.049','prior_close':'9.98','current_pre_close':'9.98'},
        'factor_cause':'unresolved','capability':'raw_price_account_only_factor_not_qualified',
        'source_refs':[issuer['id']],'audit_file':'reviews/factor-anomaly.json','audit_sha256':digest(audit_path.read_bytes()),
        'evidence_boundary':'发行人半年报和两渠道分配/未复权价格核对普通股权益；事后审查资料不进入策略信息集。'}]
    trading=['szse-2011-rules.pdf','szse-2011-notice.html','szse-2012-rules.pdf','szse-2013-11-rules.pdf',name,'szse-2026-notice.html','szse-2026-rules.pdf']
    periods=[('2012-01-01','2015-07-31','0','0.001'),('2015-08-01','2022-04-28','0.00002','0.001'),
             ('2022-04-29','2023-08-27','0.00001','0.001'),('2023-08-28','2026-10-09','0.00001','0.0005')]
    rules=[]
    for start,end,transfer,stamp in periods:
        rules.append({'id':'sz-main-normal-'+start,'board':'SZ_MAIN','state':'normal','effective_from':start,'effective_to':end,
            'buy_min':100,'buy_step':100,'sell_step':100,'sell_odd_lot':True,'t_plus':1,'price_tick':'0.01','max_order_quantity':1000000,
            'stamp_tax_sell':stamp,'transfer_fee':transfer,'known_at':None,
            'source':'对应历史规则普通A股条款；税费生效日分段。佣金参数是含经手监管费的研究假设，2015年8月前深市不重复另收过户费。',
            'source_refs':trading+['csrc-20120518-tplus1.html','csdc-20120430.pdf','sse-20150701.html','hkex-20220428.pdf','mof-20080919.html','sta-20230827.html']})
    (out/'rules.json').write_bytes(canonical(rules))
    for file in sorted(out.rglob('*')):
        if file.is_file():
            manifest['files'].append({'path':file.relative_to(out).as_posix(),'bytes':file.stat().st_size,'sha256':digest(file.read_bytes())})
    manifest['id']=digest(canonical(manifest))
    (out/'manifest.json').write_bytes(canonical(manifest))
    print(check_bundle(out)[0]['id'])


if __name__=='__main__':
    main()
