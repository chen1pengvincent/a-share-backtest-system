"""按期获取报告每股净资产，用于遮蔽负控；该字段本身不决定是否补零。"""
import json,sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
w=Path(__file__).resolve().parent;p=w.parent
src=p.parents[1]/'股票系统交接包-v3.1.1/source'
sys.path[:0]=[str(src),str(src/'scripts')]
from collect_release_increment import credential,save
from collect_market_inputs import Collector
out=w/'每股净资产原件';out.mkdir(exist_ok=True)
fields={'fina_indicator_vip':'ts_code,ann_date,end_date,update_flag,bps'}
periods=[r['params']['period'] for r in json.loads((p/'balance/plan.json').read_bytes())]
plan=[dict(api='fina_indicator_vip',params=dict(period=period),limit=2000,fields=fields['fina_indicator_vip']) for period in periods]
save(out/'plan.json',plan)
c=Collector(credential(),fields,out,retry_failed=True,interval=.5)
first=c.collect(plan[-1])
if not first['complete']:raise RuntimeError('每股净资产接口未完整返回')
with ThreadPoolExecutor(max_workers=3) as t:results=list(t.map(c.collect,plan))
save(out/'summary.json',dict(requests=len(plan),complete=sum(r['complete'] for r in results),results=results))
