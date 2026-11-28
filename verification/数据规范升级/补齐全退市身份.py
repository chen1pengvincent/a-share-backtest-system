from pathlib import Path
import sys,json,os
p=Path(__file__).resolve().parent;root=p.parents[1];sys.path.insert(0,str(root/'股票系统交接包-v3.1.1/source/scripts'))
from enrich_research_dataset import Archive
from collect_precision_inputs import FIELDS
from collect_release_increment import credential,collect
c=Archive(p/'contract');codes=set()
for q,rows,h in c.observations('stock_basic'):
    if q['params']['list_status']=='D':codes.update(v['ts_code'] for v in rows if v['exchange'] in ('SSE','SZSE'))
old=Archive(p/'delisted');used={q['params']['ts_code'] for q in old.plan}
more=codes-used
requests=[(api,dict(ts_code=code,start_date='20101101',end_date='20261126'),6000) for code in sorted(more) for api in ('daily','daily_basic')]
print(len(codes),len(used),len(more),flush=True)
if requests and not collect(p/'delisted-extra',FIELDS,credential(),requests):raise SystemExit(2)
