import ast,json,re,sys,hashlib
from pathlib import Path
import numpy as np
p=Path(__file__).resolve().parent;sys.path.insert(0,str(p.parents[1]/'股票系统交接包-v3.1.1/source'))
from lqw.technical_bars import TechnicalStream
base=p/'底座/指标39';meta=json.loads((base/'meta.json').read_bytes());cal=meta['calendar']
prev=cal[cal.index('2012-01-04')-1];assert prev=='2011-12-30'
code='000001.XSHE';sid=next(i for i,s in enumerate(meta['securities']) if s['code']=='000001.SZ')
with np.load(base/'bars.npz') as f:
    idx=np.flatnonzero((f['sid']==sid)&(f['date']<=cal.index(prev))&(f['suspended']==0))
    a={k:f[k][idx] for k in ('date','open','high','low','close','volume','amount','adj_factor')}
stream=TechnicalStream();closes=[];ema=None;up=down=None
for i in range(len(idx)):
    factor=float(a['adj_factor'][i])
    if not np.isfinite(factor) or factor<=0:continue
    bar={k:float(a[k][i])/10000 for k in ('open','high','low','close','volume','amount')};bar.update(date=cal[a['date'][i]],adj_factor=factor)
    result=stream.add(bar);c=bar['close']*factor
    ema=c if ema is None else ema+(c-ema)*2/31
    if closes:
        diff=c-closes[-1];gain=max(diff,0);loss=max(-diff,0)
        up=gain if up is None else (up*5+gain)/6
        down=loss if down is None else (down*5+loss)/6
    closes.append(c)
local=dict(KDJ=[result['k'],result['d'],result['j']],KD=[result['k'],result['d']],MACD=[result['dif']/factor,result['dea']/factor,2*(result['dif']-result['dea'])/factor],MA=[sum(closes[-5:])/5/factor],EMA=[ema/factor],RSI=[100*up/(up+down)])
src=p/'聚宽免费流水/IND_02_KDJ_WEEKLY/log-页面.jsonl';verified=json.loads((src.parent/'log-回执.json').read_bytes())
assert hashlib.sha256(src.read_bytes()).hexdigest()==verified['sha256']
observed={}
for line in src.open():
    entry=json.loads(line);m=re.search(r'INDICATOR_LIBRARY (\w+) \(.*?\) (.+)$',entry)
    if not m:continue
    key,tail=m.groups();val=ast.literal_eval(tail);components=val if isinstance(val,tuple) else (val,)
    native=[r[code] for r in components]
    observed[key]=dict(native=native,local=local[key],abs_error=[abs(a-b) for a,b in zip(native,local[key],strict=True)])
report=dict(symbol=code,observation_date=prev,emitted='2012-01-04',bars=len(closes),original_log_sha256=verified['sha256'],series=observed,
    context='聚宽内置技术库和本地 Tushare 输入的单日核对。RSI 使用 Wilder(6)；登记策略 RSI2 采用源码中两期涨跌和。')
(p/'官方指标单点对账.json').write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(prev,{k:max(v['abs_error']) for k,v in observed.items()})
