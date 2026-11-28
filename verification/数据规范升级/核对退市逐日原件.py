from pathlib import Path
from collections import defaultdict,Counter
from decimal import Decimal
import json,sys,numpy as np
here=Path(__file__).resolve().parent;root=here.parents[1]
sys.path.insert(0,str(root/'股票系统交接包-v3.1.1/source/scripts'))
from enrich_research_dataset import Archive
from collect_release_increment import credential,collect
a=Archive(here/'delisted');known=set();basic_by={};symbols=set()
for req,rows,h in a.observations('daily_basic'):
    for v in rows:known.add((v['ts_code'],v['trade_date']))
gaps=defaultdict(list);market={}
for req,rows,h in a.observations('daily'):
    for v in rows:
        code,day=v['ts_code'],v['trade_date'];symbols.add(code)
        if (code,day) not in known and v['close'] and v['vol'] and v['vol']>0:
            gaps[code].append(dict(date=day,close=v['close'],volume_shares=str(Decimal(str(v['vol']))*100),daily_sha256=h))
for rows in gaps.values():rows.sort(key=lambda v:v['date'])
(here/'退市逐日两个接口差集.json').write_text(json.dumps(gaps,ensure_ascii=False,indent=2));print('gap',len(gaps),sum(map(len,gaps.values())),flush=True)
if gaps:
 fields={'bak_daily':'ts_code,trade_date,close,total_share,float_share','bak_basic':'ts_code,trade_date,total_share,float_share','stk_premarket':'ts_code,trade_date,total_share,float_share'}
 work=[]
 for code,rows in gaps.items():
    for api in ('bak_daily','bak_basic'):
        params={'ts_code':code}
        if api=='bak_daily':params.update(start_date=rows[0]['date'],end_date=rows[-1]['date'])
        work.append((api,params,6000))
 if not collect(here/'delisted-shares',fields,credential(),work):raise SystemExit('备用股本存在未完成请求')
