from collections import Counter,defaultdict
from pathlib import Path
import hashlib,json,sys
import numpy as np
p=Path(__file__).resolve().parent;sys.path.insert(0,str(p.parents[1]/'股票系统交接包-v3.1.1/source/scripts'))
from enrich_research_dataset import Archive
meta=json.loads((p/'底座/日常至1126/meta.json').read_bytes())
addresses=defaultdict(list)
for i,s in enumerate(meta['securities']):
    addresses[s['code']].append(i)
    for a in s.get('provider_addresses',[]):
        if i not in addresses[a['code']]:addresses[a['code']].append(i)
cnt=Counter();facts=defaultdict(dict);examples=[]
keys=('total_share','float_share','total_mv','circ_mv','turnover_rate','pe_ttm')
with np.load(p/'底座/日常至1126/bars.npz') as bars:
    arr={k:bars[k] for k in (*keys,'date','sid','close','volume')}
cal={v.replace('-',''):i for i,v in enumerate(meta['calendar'])}
seen=np.zeros(len(arr['sid']),dtype=bool);retired_ids=set()
for name in ('delisted','delisted-extra'):
    archive=Archive(p/name)
    quotes={}
    for req,rs,h in archive.observations('daily'):
        for r in rs:
            if r['vol'] and r['vol']>0 and r['close']>0:quotes[r['ts_code'],r['trade_date']]=r['close']
    for req,rs,h in archive.observations('daily_basic'):
        code=req['params']['ts_code'];indices=addresses.get(code,[])
        if not indices:cnt['outside_panel_codes']+=1;continue
        retired_ids.update(indices)
        spans=[np.searchsorted(arr['sid'],[i,i+1]) for i in indices]
        for row in rs:
            day=row['trade_date']
            if (code,day) not in quotes or day not in cal:continue
            active=[]
            for l,r in spans:
                n=l+np.searchsorted(arr['date'][l:r],cal[day])
                if n<r and arr['date'][n]==cal[day] and arr['volume'][n]>0 and arr['close'][n]>0:active.append(n)
            if len(active)!=1:cnt['absent_or_ambiguous_runtime_days']+=1;continue
            cnt['unique_real_volume_runtime_and_provider_days']+=1;n=active[0];seen[n]=True
            for k in keys:
                if np.isfinite(arr[k][n]):continue
                cnt['local_missing_'+k]+=1
                if row[k] is None:continue
                cnt['source_can_restore_'+k]+=1
                # The share-facts interface stores both market caps in yuan and share counts in shares.
                scale=10000 if k in ('total_share','float_share','total_mv','circ_mv') else 1
                actual=meta['securities'][int(arr['sid'][n])]['code'];d=meta['calendar'][cal[day]]
                item=facts[actual].setdefault(d,dict(date=d,daily_basic_sha256=h))
                item[k]=row[k]*scale
                if len(examples)<8:examples.append((actual,d,k))
eligible=np.isin(arr['sid'],list(retired_ids))&(arr['close']>0)&(arr['volume']>0)
reverse=np.flatnonzero(eligible&~seen)
cnt['eligible_runtime_positive_volume_days']=int(eligible.sum())
cnt['runtime_positive_volume_not_matched_to_source']=len(reverse)
reverse_by_code=Counter(meta['securities'][int(arr['sid'][i])]['code'] for i in reverse)
result={k:list(v.values()) for k,v in facts.items()}
(p/'退市运行字段核验.json').write_text(json.dumps(dict(counts=cnt,fillable_rows=sum(map(len,result.values())),reverse_unmatched=reverse_by_code,examples=examples),ensure_ascii=False,indent=2))
(p/'退市运行字段可回填.json').write_text(json.dumps(result,ensure_ascii=False))
print(cnt,len(result),sum(map(len,result.values())))
