"""按报告版本归并可补证的股票日，给出触及覆盖目标所需版本数的乐观下界。"""
from collections import Counter
from decimal import Decimal as D,ROUND_CEILING
from pathlib import Path
import hashlib,json,numpy as np
v=Path(__file__).resolve().parent
cov=json.loads((v/'七套底座分母及输入差异.json').read_bytes())
targets={'发布窗5562':['98','98.40','98.49'],'日常至1126':['98.48'],'样本300':['98.58'],'指标39':['98.55'],'share-transfer-v35-scope30':['99.78']}
out={}
for ds,goals in targets.items():
    base=v/'底座'/ds;m=json.loads((base/'meta.json').read_bytes());man=json.loads((base/'manifest.json').read_bytes())
    with np.load(base/'bars.npz') as z:
        sid=z['sid'];dates=z['date'];mask=(dates>=m['calendar'].index('2012-01-04'))&(z['close']>0)&(z['volume']>0)&(z['total_mv']>0)&(z['parent_equity']>0)&~np.isfinite(z['other_equity_instruments'])
        if 'projection' in man:
            membership=set(man['projection']['universe'])
            mask&=np.isin(sid,[i for i,s in enumerate(m['securities']) if s['code'] in membership])
        keys=np.column_stack([sid[mask],z['equity_report_period'][mask],z['equity_published_date'][mask]])
    count=Counter(map(tuple,keys.tolist()));rank=sorted(count.items(),key=lambda pair:(-pair[1],pair[0]))
    assert sum(count.values())==cov[ds]['missing_causes']['其他权益未知']
    versions=[dict(code=m['securities'][s]['code'],security_id=m['securities'][s]['security_id'],end_date=end,published=pub,eligible_days=n) for (s,end,pub),n in rank]
    goals_out={}
    cumulative=np.cumsum([x[1] for x in rank])
    for goal in goals:
        need=int((D(goal)*cov[ds]['denominator']/100).to_integral_value(rounding=ROUND_CEILING))-cov[ds]['current']
        count_min=int(np.searchsorted(cumulative,need)+1) if need>0 and len(cumulative) and cumulative[-1]>=need else (0 if need<=0 else None)
        goals_out[goal]=dict(additional_positive_days_required=need,minimum_versions_if_each_certifies_positive=count_min)
    out[ds]=dict(base_manifest_sha256=hashlib.sha256((base/'manifest.json').read_bytes()).hexdigest(),unknown_positive_parent_days=sum(count.values()),distinct_versions=len(count),targets=goals_out,versions=versions)
(v/'剩余财报补证清单.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print({k:r['targets'] for k,r in out.items()})
