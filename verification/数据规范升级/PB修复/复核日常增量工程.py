"""复读隔离的 11-27 增量、短窗回测、正式预检和原件绑定，生成工程验收回执。"""
from pathlib import Path
from decimal import Decimal
import json
import sqlite3
import subprocess
import sys

v=Path(__file__).resolve().parent
p=v.parent
pkg=p.parents[1]/'股票系统交接包-v3.1.1'
sys.path.insert(0,str(pkg/'source/scripts'))
import update_daily_precision as ops
from prepare_settlement_view import prepare
from stage_release_increment import visible_in_window

read=ops.read
sha=ops.sha256
w=v/'日常隔离验收'
data,roots=ops.active(w,ops.checked_seed(p))
seed=ops.checked_seed(p)
assert len(roots)==1 and roots[0].name=='2026-11-27_2026-11-27'
release=data.parent;receipt=read(release/'receipt.json')
assert receipt['parent_manifest']==receipt['seed_manifest']==sha(seed/'manifest.json')
audit=ops.verify_data(seed,data,['2026-11-27'])
assert audit==receipt['coverage']
published_before=sha(release/'receipt.json')
subprocess.run([sys.executable,str(ops.SCRIPTS/'update_daily_precision.py'),'--work',str(w),
                '--end','2026-11-27'],check=True)
assert (w/'current').resolve()==release and sha(release/'receipt.json')==published_before
balance=read(release/'index/balance_index.json')
same_timeline=balance['timeline_sha256']==read(p/'索引/balance_index.json')['timeline_sha256']
neg=read(release/'index/权益负控.json')
assert balance['negative_controls_sha256']==sha(release/'index/权益负控.json') and neg==receipt['negative_controls']
assert neg['known_positive']>=24453 and neg['accepted_false_positives']==0
factor=read(release/'index/factor_index.json')
assert len(factor['days'])==3907 and factor['days'][-1]=='2026-11-27'
root=roots[0]
ledger=next(root/n for n in ('normalized-factor-halts','normalized-factor-overlap','normalized-complete') if (root/n/'manifest.json').is_file())
with sqlite3.connect((ledger/'observations.sqlite').resolve().as_uri()+'?mode=ro',uri=True) as db:
    raw_rows=dict(db.execute("select api,count(*) from observations where day='20261127' and api in ('daily','daily_basic','adj_factor') group by api"))
    financial_rows=dict(db.execute("select api,count(*) from observations where api in ('income_vip','balancesheet_vip','fina_indicator_vip') group by api"))
    for api in ('income_vip','balancesheet_vip','fina_indicator_vip'):financial_rows.setdefault(api,0)
financial=ops.Archive(root/'financial')
financial.plan=[r for r in financial.plan if r['api']=='balancesheet_vip' and r['params']['period']=='20221231']
example=next((row,digest) for _,rows,digest in financial.observations('balancesheet_vip') for row in rows
             if row['ts_code']=='000520.SZ' and row['ann_date']=='20230428' and row['f_ann_date']=='20261121')
r,digest=example
assert visible_in_window(r,{'start_date':'20261121','end_date':'20261121'})
assert not visible_in_window(r,{'start_date':'20261127','end_date':'20261127'})
delayed_example={k:r[k] for k in ('ts_code','end_date','ann_date','f_ann_date')}
delayed_example.update(source_sha256=digest,admitted_on_actual_announcement=True,repeated_on_1127=False)
def bind(file):
    return {'path':str(file.relative_to(v)), 'sha256':sha(file)}

view=prepare(data,w/'正式结算视图')
view_proof=read(view/'settlement-calendar.json')
assert view_proof['parent_manifest_sha256']==sha(data/'manifest.json') and view_proof['last_market_session']=='2026-11-27'
assert view_proof['next_settlement_session']=='2026-11-30' and not view_proof['market_rows_on_settlement_session']
with ops.np.load(view/'day_index.npz') as ix:
    assert ix['day_ptr'][-1]==ix['day_ptr'][-2]
settlement=dict(view_proof,manifest=bind(view/'manifest.json'),day_ptr_terminal_equal=True)
preflight=w/'预检1126/preflight-daily.json'
pf=read(preflight)
assert not pf['passed'] and pf['status']=='CONFLICT'
short={}
for family in ('R4_04_VALUE_BLEND','R4_03_REV5','R4_08_RANGE20'):
    batch=w/'最终五日回测'
    d=batch/family
    old_spec=pkg/'示例策略_18策略对照'/(family+'.json')
    new_spec=batch/'specs'/(family+'.json')
    expected=read(old_spec);previous_end=expected['parameters']['last_signal']
    expected['parameters']['last_signal']='2026-11-27'
    assert previous_end=='2026-09-30' and read(new_spec)==expected
    m=read(d/'run_manifest.json')
    assert Path(m['parameters']['data']).resolve()==view.resolve()
    assert Path(m['parameters']['strategy']).resolve()==new_spec.resolve()
    assert m['calendar']==['2026-11-23','2026-11-24','2026-11-25','2026-11-26','2026-11-27']
    for item in m['files'].values():assert sha(d/item['path'])==item['sha256']
    s=read(d/'summary-daily.json')
    assert s['run_complete'] and s['sessions']==5
    equity=[json.loads(l) for l in (d/'daily-daily.jsonl').read_bytes().splitlines()]
    trades=(d/'trades-daily.jsonl').read_bytes().splitlines()
    assert [e['date'] for e in equity]==m['calendar'] and len(trades)==s['fills']
    short[family]=dict(run=bind(d/'run_manifest.json'),report=bind(d/'report-daily.json'),
                       difference='parameters.last_signal',previous_end=previous_end,current_end='2026-11-27',
                       registered_strategy_sha256=sha(old_spec),local_spec=bind(new_spec),
                       sessions=5,fills=len(trades),end_equity=equity[-1]['equity'],
                       min_cash=str(min(Decimal(str(e['cash'])) for e in equity)))
assert sum(info['fills'] for info in short.values())>0
unchanged_file=w/'跨周五成交示例/run_manifest.json'
unchanged=read(unchanged_file)
cross_summary=read(unchanged_file.parent/'summary-daily.json')
assert cross_summary['run_complete'] and cross_summary['fills']==0 and unchanged['calendar'][0]=='2026-11-19' and unchanged['calendar'][-1]=='2026-11-27'
expired=dict(run=bind(unchanged_file),case='R4_03_REV5',from_date=unchanged['calendar'][0],end=unchanged['calendar'][-1],
             sessions=len(unchanged['calendar']),fills=0,last_signal='2026-09-30',scope='原版登记策略信号已截止')
files=('scripts/update_daily_precision.py','scripts/prepare_settlement_view.py','scripts/collect_release_increment.py','scripts/stage_release_increment.py',
       'scripts/extend_release_runtime.py','scripts/build_precision_runtime.py','scripts/precision_equity.py')
out=dict(verification_scope='11月27日真实订阅增量与11月23至27日三个普通研究回测，隔离目录签发',data_date='2026-11-27',
         official_seed=receipt['seed_manifest'],release=bind(release/'receipt.json'),data=bind(data/'manifest.json'),
         raw_archive=receipt['archives'],scope='沪深运行面板；市场原件含北交所',raw_market_rows=raw_rows,
         full_quarter_requests=read(root/'financial/summary.json')['complete'],newly_visible_rows=financial_rows,delayed_example=delayed_example,
         financial_quarters=len(balance['partitions']),unchanged_equity_timeline=same_timeline,factor_calendar_days=len(factor['days']),
         known_positive_controls=neg['known_positive'],false_positives=neg['accepted_false_positives'],panel=audit,
         same_cutoff_retry_unchanged=True,settlement_view=settlement,short_window_runs=short,unchanged_strategy_crossweek_control=expired,portable_formal_preflight=dict(receipt=bind(preflight),status=pf['status'],
         passed=pf['passed'],blocking_units=pf['blocking_units'],scope='11月26日签发基准的价值策略预检'),
         daily_source_sha256={f:sha(pkg/'source'/f) for f in files},manual_sha256=sha(pkg/'docs/DAILY_OPERATIONS.md'),
         jq_credits=0)
ops.save(v/'日常增量工程验收.json',out);print(json.dumps(out['panel'],ensure_ascii=False))
