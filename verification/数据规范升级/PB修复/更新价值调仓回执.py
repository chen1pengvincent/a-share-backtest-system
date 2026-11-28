from pathlib import Path
import json,sys,time
w=Path(__file__).resolve().parent;p=w.parent;sys.path.insert(0,str(p))
from 核验全市场候选覆盖 import check,sha,read,exp
from 复核历史价值选股 import inspect
from 复核已登记持仓与选股 import check as holdings
reg=read(p.parent/'34组及新增实测.json')
for k in ['R4_04_VALUE_BLEND-100000','全市场-R4_04_VALUE_BLEND']:
    while not (w/'实测'/k/'结果.json').is_file():time.sleep(10)
    if k.startswith('全市场'):
        result=check(w/'底座/发布窗5562',w/'实测'/k/'run')
        result['eligible_source']='修复后实际决策'
        result['previous']=read(exp/'独立估值排名.json')['availability_totals']
        result['before_repair']=read(w/'修复前/全市场候选PB核验.json')['totals']
        (w/'全市场候选PB核验.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    else:inspect(w)
for group in ['historical','full_market','sample300']:
    for row in reg[group]:
        k=row['key'].replace(':','-') if group=='historical' else ('全市场' if group=='full_market' else '样本300')+'-'+row['case']
        if row['case'] not in ('R4_04_VALUE_BLEND','F01_BP','S05_VALUE'):continue
        folder=w/'实测'/k
        while not (folder/'结果.json').is_file():time.sleep(8)
        holdings(row['case'],row,folder,read(folder/'结果.json')['manifest'])
