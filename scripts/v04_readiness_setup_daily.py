"""Install the explicitly authorized independent daily simulation preparation.

Uses the real loopback API for definitions, validation, accounts, and scheduling.
The evidence import is an offline file registration, never a fabricated update.
"""
from pathlib import Path, PurePosixPath
import argparse
import hashlib
import json
import shutil
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import httpx
from lqw.store import Store, canonical, digest, utcnow
from lqw.migration import seal_v04_files
from lqw.security import Keychain
from lqw import v04_service as service, multiyear_provider
from lqw.build_info import build_identity


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bundle',type=Path,required=True)
    parser.add_argument('--workspace',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--install-authorized-background',action='store_true')
    args=parser.parse_args()
    bundle=args.bundle.resolve(); store=Store(args.workspace.resolve()); out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=True)
    def saved(name,value=None):
        path=out/(name+'.json')
        if path.exists():
            previous=json.loads(path.read_text())
            if value is not None and previous!=value:raise ValueError('已有准备记录不同，未覆盖：'+name)
            return previous
        if value is not None:
            with path.open('x') as stream:stream.write(canonical(value))
        return value
    manifest=json.loads((bundle/'manifest.json').read_text()); summary=json.loads((bundle/'summary.json').read_text())
    owner='v04-daily-preparation-evidence-'+digest(manifest)
    folder=store.root/'v04-evidence'/owner
    for entry in [*manifest['files'],{'path':'manifest.json','bytes':(bundle/'manifest.json').stat().st_size,
                                    'sha256':hashlib.sha256((bundle/'manifest.json').read_bytes()).hexdigest()}]:
        relative=PurePosixPath(entry['path'])
        if relative.is_absolute() or '..' in relative.parts:raise ValueError('证据包路径无效')
        source=bundle/relative
        if source.is_symlink() or not source.resolve().is_relative_to(bundle):raise ValueError('证据包路径无效')
        raw=source.read_bytes()
        if len(raw)!=entry['bytes'] or hashlib.sha256(raw).hexdigest()!=entry['sha256']:raise ValueError('证据包原件不一致')
        target=folder/relative;target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():
            if target.read_bytes()!=raw:raise ValueError('已封存原件不一致')
        else:
            with target.open('xb') as stream:stream.write(raw)
    store.add_document('v04_independent_evidence',{'schema_version':'v04-daily-preparation-evidence-1',
        'bundle_manifest_sha256':digest(manifest),'preparation_summary':summary,'historical_formal_signal_eligibility':False},owner)
    store.register_files(owner,folder);seal_v04_files(store,owner)
    prior=Store(ROOT/'workspaces/v04-delivery-20261023')
    store.set_meta('credential_tushare',Keychain(prior).current_account())
    # Confirm access without emitting or copying the secret to any file.
    if not Keychain(store).get():raise ValueError('既有钥匙串无法读取')
    store.set_meta('credentials_require_setup',False)
    service_path=store.root/'.service.json'; previous=json.loads(service_path.read_text())
    (store.root/'.reopen-request').touch()
    for _ in range(50):
        info=json.loads(service_path.read_text())
        if info['nonce']!=previous['nonce']:break
        time.sleep(.1)
    else:raise RuntimeError('本机服务未响应会话更新')
    client=httpx.Client(base_url='http://'+info['host'],headers={'Origin':'http://'+info['host']},timeout=120,trust_env=False)
    response=client.post('/api/v1/session',json={'nonce':info['nonce']});response.raise_for_status()
    client.headers['x-csrf-token']=response.json()['csrf']
    def post(name,path,body):
        prior=saved(name)
        if prior is not None:return prior
        response=client.post(path,json=body)
        if response.status_code!=200:raise RuntimeError(path+': '+response.text[:1000])
        value=response.json();saved(name,value)
        print(json.dumps({'step':name,'id':value.get('id'),'status':value.get('status','saved')},ensure_ascii=False),flush=True)
        return value
    seed=json.loads((bundle/'seed.json').read_text());seed.pop('content_sha256',None);seed['source_evidence_id']=owner
    dataset=post('dataset','/api/v1/v04/datasets',{'dataset':seed})
    config=json.loads((bundle/'update-config-template.json').read_text());config['seed_dataset_id']=dataset['id']
    config['provider_budget_programme']=multiyear_provider.PROGRAMME
    update=post('update-config','/api/v1/v04/data-updates/configs',config)
    spec=service.test_strategy('momentum');spec.update(name='单券日常流程验收 · 固定20日动量',family_id='readiness-daily-momentum-20261026',purpose='engineering_test')
    spec['universe']['markets']=['SZSE']
    strategy=post('strategy','/api/v1/v04/strategies',{'definition':spec})
    fixture=service.demo_dataset();fixture['name']='明确合成夹具 · 日常验收版本开户前行为校验'
    demo=post('engineering-fixture','/api/v1/v04/datasets',{'dataset':fixture})
    post('sample-validation','/api/v1/v04/sample',{'strategy_id':strategy['id'],'dataset_id':demo['id'],'date':fixture['calendar'][21]})
    study=service.templates()['study_template'];study.update(end_date=fixture['calendar'][28],
        question='开户前验证固定测试版本能完成候选、严格B提交及连续账户核账',
        conclusion_policy='此为合成工程样例，只验证版本行为；不证明真实市场投资效果或已发生真实T/E周期')
    policy=json.loads((bundle/'corporate-policy-template.json').read_text())
    task=post('engineering-backtest-task','/api/v1/v04/research',{'type':'backtest','dataset_id':demo['id'],
        'strategy_id':strategy['id'],'study':study,'initial_cash':'1000000','corporate_policy':policy})
    for number in range(120):
        current=client.get('/api/v1/tasks/'+task['id']);current.raise_for_status();current=current.json()
        if current['status'] not in {'queued','running'}:break
        time.sleep(1)
    else:raise RuntimeError('开户前工程任务尚未完成')
    if current['status']!='succeeded':raise RuntimeError('工程任务未成功：'+canonical(current.get('error')))
    run=store.get_document('v04-run-'+task['id']);saved('engineering-backtest',run)
    if run['status']!='completed':raise RuntimeError('工程回测未完整完成')
    account_id='readiness-daily-000001-20261026'
    from lqw.v04_execution import get_account
    try:
        existing_account=get_account(store,account_id)
    except KeyError:
        existing_account=None
    if existing_account is None:
        post('account','/api/v1/v04/accounts',{'strategy_id':strategy['id'],'account_id':account_id,'initial_cash':'1000000',
            'mode':'live','micro_mode':'independent','corporate_policy':policy})
    else:
        saved('account',existing_account)
        selected=service.active_version(store,account_id,'2026-10-26')
        if selected['strategy_id']!=strategy['id']:
            post('activation','/api/v1/v04/accounts/'+account_id+'/activation',{'action':'activate','strategy_id':strategy['id'],
                'effective_date':'2026-10-26','reason':'单券验收范围明确为深圳；保存独立测试版本并在首次信号前切换，不改旧版本或旧账户流水'})
    schedule=post('schedule','/api/v1/v04/accounts/'+account_id+'/schedule',{'enabled':True,'source_family':summary['source_family'],
        'start_date':'2026-10-26','update_config_id':update['id'],
        'reason':'用户已授权的独立正式模拟流程验收；固定单券和工程测试策略，不开启实盘，不作为全市场研究完成证据'})
    if args.install_authorized_background:
        installed=post('background-install','/api/v1/v04/schedule/activate',{})
        if installed.get('installed') is not True:raise RuntimeError('后台未实际安装：'+canonical(installed))
    result={'prepared_at':utcnow(),'workspace':str(store.root),'instance_id':store.meta('instance_id'),
        'dataset_id':dataset['id'],'source_evidence_id':owner,'strategy_id':strategy['id'],'account_id':account_id,
        'update_config_id':update['id'],'schedule_id':schedule['id'],'credential_access_confirmed':True,
        'engineering_validation_evidence':'synthetic_explicit','real_cycle_observed':False,'scope':summary,
        'implementation':build_identity(),'background_install_requested':args.install_authorized_background}
    saved('setup-summary',result)
    print(json.dumps({key:result[key] for key in ('account_id','dataset_id','strategy_id','real_cycle_observed')},ensure_ascii=False),flush=True)


if __name__=='__main__':main()
