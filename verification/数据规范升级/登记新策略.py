from pathlib import Path
import json,hashlib,ast
from datetime import date
base=Path(__file__).resolve().parents[2];e=base/'核验记录/数据规范升级';release=base/'股票系统交接包-v3.1.1';repo=release/'joinquant-strategies/indicator-validation';repo.mkdir(exist_ok=True)
read=lambda p:json.loads(p.read_bytes())
securities={}
for loc in ('share-transfer-v35-scope30','share-transfer-v36-seasonal10'):
    m=read(release/'data/market-repaired-20261120'/loc/'meta.json')
    for s in m['securities']:securities[s['code']]=s['security_id']
assert len(securities)==39
universe={k.replace('.SH','.XSHG').replace('.SZ','.XSHE'):v for k,v in securities.items()}
cal=m['calendar'];week=lambda d:date.fromisoformat(d).isocalendar()[:2]
weekends=[d for d,n in zip(cal,cal[1:]) if '2012-01-04'<=d<'2026-10-08' and week(d)!=week(n)]
lp=read(base/'核验记录/市场实验/PXVOL10.json');local=(release/'source/lqw/indicator_selection.py').read_text()
template=(base/'核验记录/市场实验/PXVOL10-聚宽.py').read_text()
stream=(release/'source/lqw/technical_bars.py').read_text()
# JQ's Python 3.6 lacks date.fromisoformat and datetime.isocalendar named fields.
stream=stream.replace('from datetime import date','from datetime import date, datetime').replace('date.fromisoformat(day)','datetime.strptime(day,"%Y-%m-%d").date()')
common=template[template.index('def clean(value):'):template.index('def price_batch(day):')]
common=common.replace("g.history={sid:[] for sid in CASE['security_ids'].values()}","g.tech={sid:TechnicalStream() for sid in CASE['security_ids'].values()}")
native=(e/'聚宽指标收盘模板.py').read_text()
for family,freq in [('IND_01_KDJ_DAILY','daily'),('IND_02_KDJ_WEEKLY','weekly'),('IND_03_MACD_KDJ_RESONANCE','weekly')]:
    case=dict(id=family,frequency=freq,holdings=5,window=1)
    parms=dict(case=case,week_ends=weekends if freq=='weekly' else [],signal_start='2012-01-04',last_signal='2026-10-07')
    spec=dict(lp,name=family,family_id=family,purpose='日周指标全窗复验；上周已完成周线，次日开盘等权',source=local,parameters=parms)
    (repo/(family+'.json')).write_text(json.dumps(spec,ensure_ascii=False,indent=2))
    cfg=dict(id=family,security_ids=universe,codes=sorted(universe),end='2026-10-08',last_signal='2026-10-07',case=case,output_prefix='indicator_check_20261127_'+family)
    runtime_native=native if family=='IND_01_KDJ_DAILY' else native.replace('check_date=day','check_date=str(context.previous_date)[:10]')
    src='from jqdata import *\nfrom builtins import min,max,sum,any,all\nimport json,math,hashlib,zlib,base64\nCASE='+repr(cfg)+'\n'+stream+'\n'+common+'\n'+runtime_native
    (repo/(family+'.py')).write_text(src)
    ast.parse(src)
(e/'指标39股名单.txt').write_text('\n'.join(sorted(securities))+'\n')
(e/'三组事前登记.json').write_text(json.dumps({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(repo.iterdir()) if p.suffix in ('.json','.py')},indent=2))
