"""Finite, predeclared final-code delivery studies; no online fetch or winner adoption."""
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
import json,hashlib,shutil,time,resource,argparse,re
from copy import deepcopy
from lqw.store import Store,canonical,digest,utcnow
from lqw.build_info import build_identity
from lqw import v04_service as service
from lqw.migration import seal_v04_files

parser=argparse.ArgumentParser();parser.add_argument('--stage',default='v4');args=parser.parse_args()
if not re.fullmatch(r'v[0-9]+',args.stage):raise SystemExit('stage须为v加数字')
STAGE=args.stage
STORE=Store(ROOT/'workspaces/v04-delivery-20261023')
OUT=ROOT/'evidence/v04'/('final-studies-'+STAGE);OUT.mkdir(parents=True,exist_ok=True)
BUILD=build_identity()


def run(payload,name):
    payload=deepcopy(payload)
    payload['study']['software_revision']='v04-final-studies-'+STAGE+'-'+BUILD['source_sha256']
    task=STORE.enqueue('v04_research',payload,'v04-final-'+name+'-'+digest(payload))
    start=time.monotonic()
    if task['status']!='succeeded':
        STORE.update_task(task['id'],status='running',message='执行已预登记的最终有限研究')
        service.research_task(STORE,STORE.task(task['id']))
    record=STORE.get_document('v04-run-'+task['id'])
    (OUT/(name+'.json')).write_text(canonical(record))
    print(json.dumps({'name':name,'run_id':record['id'],'status':record['status'],'elapsed_seconds':round(time.monotonic()-start,3),'fills':len(record['result'].get('fills',[]))},ensure_ascii=False),flush=True)
    return record


def benchmark_dataset():
    old=json.loads((ROOT/'evidence/v04/bbi-real-limited.json').read_text())
    data=deepcopy(service.load_dataset(STORE,old['dataset_id']).data)
    source=ROOT/'evidence/v04/benchmark-originals'
    benchmarks={}
    for label,series,code in [('csi300','CSI300','000300.SH'),('csi-all','CSI_ALL','000985.CSI')]:
        meta=json.loads((source/(label+'-2025.wire.json')).read_text())
        path=source/meta['body_path'];assert hashlib.sha256(path.read_bytes()).hexdigest()==meta['sha256']
        wire=json.loads(path.read_text())['data'];rows=[dict(zip(wire['fields'],r,strict=True)) for r in wire['items']]
        assert len(rows)==92 and len({r['trade_date'] for r in rows})==92 and {r['ts_code'] for r in rows}=={code}
        benchmarks[series]={'kind':'price_index','version':'tushare-'+meta['sha256'],'source_refs':[meta['sha256'],'https://tushare.pro/document/2?doc_id=95'],
            'acquired_at':meta['acquired_at'],'evidence_kind':'latest_series',
            'rows':[{'date':r['trade_date'][:4]+'-'+r['trade_date'][4:6]+'-'+r['trade_date'][6:],'close':str(r['close'])} for r in rows]}
    data['benchmarks']=benchmarks;data['name']='平安银行2025有限真实研究 · 双价格指数基准 · v0.4最终口径'
    data['warnings'].append('沪深300与中证全指均为价格指数；未取得全收益版本，不能把价格指数替代含股息再投资基准。')
    data['source_manifest'] += [{'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for p in sorted(source.iterdir()) if p.is_file()]
    record=service.save_dataset(STORE,data)
    folder=STORE.root/'v04-originals'/record['id']/'benchmarks';folder.mkdir(parents=True,exist_ok=True)
    for p in source.iterdir():
        if p.is_file():shutil.copy2(p,folder/p.name)
    STORE.register_files(record['id'],folder);seal_v04_files(STORE,record['id'])
    return record,old


def main():
    start=time.monotonic();dataset,old=benchmark_dataset();ids={}
    study=deepcopy(old['request']['study'])
    study['split']={'train_end':'2025-06-30','validation_start':'2025-07-01'}
    study['seen_history']='整个区间已用于本次工程与历史探索，不能称未见验证；时间分段只用于稳定性诊断。'
    study['primary_metrics']=['fixed_plan_and_ledger_consistency','net_return','max_drawdown','fees','turnover']
    request=deepcopy(old['request']);request.update(dataset_id=dataset['id'],study=study)
    bbi=run(request,'bbi-real-limited-final');ids['bbi']=bbi['id']
    native=service.save_strategy(STORE,service.test_strategy())
    python=service.save_strategy(STORE,service.templates()['python_strategy'])
    study.update(question='相同非BBI20日动量定义的声明式与Python是否逐笔一致；相邻参数和成本改变会怎样',
        hypothesis='同规则同输入应该产生相同现金股份路径；相邻参数和费用未必改善，任何差异都保存',
        control='20日动量基线，其他限定维度单独改变，不自动采用最佳者',
        selection_process='先登记全部7种敏感性配置：基线、18日、22日、零滑点、30bp滑点、万三佣金、发布前资金不足整单跳过；不追加搜索')
    specs=[native]
    for name,key,value in [('18日','entry.window',18),('22日','entry.window',22),('零滑点','execution.slippage_bps','0'),('30bp滑点','execution.slippage_bps','30'),('万三佣金','execution.commission_rate','0.0003'),('资金不足跳过','execution.cash_policy','skip')]:
        spec=deepcopy(native['definition']);spec['name']='有限敏感性 · '+name
        section,field=key.split('.');spec[section][field]=value;specs.append(service.save_strategy(STORE,spec))
    STORE.add_document('v04_research_registration',{'name':'最终有限敏感性预登记','dataset_id':dataset['id'],'study':study,
        'strategy_ids':[r['id'] for r in specs],'registered_at':utcnow()},'v04-final-sensitivity-'+BUILD['source_sha256'])
    request={'type':'backtest','dataset_id':dataset['id'],'strategy_id':native['id'],'study':study,'initial_cash':'1000000'}
    a=run(request,'native-real-final');ids['native']=a['id']
    b=run({**request,'strategy_id':python['id']},'python-real-final');ids['python']=b['id']
    essential=lambda result:[(f['date'],f['security_id'],f['side'],f['quantity'],f['notional'],f['fees']) for f in result['fills']]
    assert essential(a['result'])==essential(b['result']) and a['result']['account']['cash']==b['result']['account']['cash']
    sensitivity=run({**request,'type':'compare','variant_strategy_ids':[r['id'] for r in specs[1:]]},'parameter-cost-sensitivity');ids['sensitivity']=sensitivity['id']
    for entry in sensitivity['result']['attribution']:
        if 'execution' in entry['changed_dimensions']:entry['cost_comparison_note']='通过引擎重跑固定计划及账户；包含资金与成交路径变化，非固定成交序列扣费。'
    (OUT/'sensitivity-readable.json').write_text(canonical({'run_id':sensitivity['id'],'strategies':[r['name'] for r in specs],
        'metrics':[{'name':s['name'],'net_return':r['metrics']['net_return'],'max_drawdown':r['metrics']['max_drawdown'],
                    'fees':r['metrics']['total_fees'],'fills':len(r['fills'])} for s,r in zip(specs,sensitivity['result']['results'])],
        'attribution':sensitivity['result']['attribution'],'scope':'一只股票、一个已看历史区间，有限敏感性探索；不支持泛化或择优启用。'}))
    for path,name in [('evidence/v04/factor-effects-comparison.json','factor-effects-final')]:
        original=json.loads((ROOT/path).read_text());ids[name]=run(original['request'],name)['id']
    for identity,name in [('v04-run-task-3103e1877f224d99b48d177146269e79','fullmarket-factor-final'),('v04-run-task-d3fb064392c941f98af492eb100a451e','macro-final')]:
        original=STORE.get_document(identity);ids[name]=run(original['request'],name)['id']
    final=build_identity();summary={'build_before':BUILD,'build_after':final,'source_stable':BUILD['source_sha256']==final['source_sha256'],
        'run_ids':ids,'native_python_same_fills':True,'elapsed_seconds':time.monotonic()-start,'peak_rss_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'workspace_bytes':sum(p.stat().st_size for p in STORE.root.rglob('*') if p.is_file()),'completed_at':utcnow(),
        'limits':['主动限定真实单股区间，非全历史BBI效果验收','全市场研究保留历史资格未知，不能报完整','无真实前瞻发布成交证据','无真实宏观投资放行规则']}
    (OUT/'summary.json').write_text(canonical(summary));print(json.dumps({k:v for k,v in summary.items() if k not in {'build_before','build_after'}},ensure_ascii=False),flush=True)
    assert summary['source_stable'],'研究期间代码变化，不能充当最终固定版本证据'

if __name__=='__main__':main()
