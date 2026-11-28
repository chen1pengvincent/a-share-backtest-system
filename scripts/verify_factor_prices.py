"""Independent raw-array factor/label audit, without production evaluator imports."""
import argparse
from collections import Counter
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import numpy as np


def verify(root, data):
    manifest=json.loads((root/'run_manifest.json').read_text())
    for name,expected in manifest['input_sha256'].items():
        with (data/name).open('rb') as stream:assert hashlib.file_digest(stream,'sha256').hexdigest()==expected,name
    meta=json.loads((data/'meta.json').read_text());factor=json.loads((root/'factor.json').read_text());study=json.loads((root/'study.json').read_text())
    assert factor['kind']=='momentum' and factor['price_basis']=='adjusted'
    assert study['label']['definition']=='next_open_adjusted_close'
    calendar=meta['calendar'];day_ord={d:i for i,d in enumerate(calendar)};sid_ord={s['security_id']:i for i,s in enumerate(meta['securities'])}
    with np.load(data/'bars.npz',allow_pickle=False) as source:
        a={name:source[name] for name in ('date','sid','open','close','adj_factor','suspended')}
    n=len(a['date']);positions=np.full((len(sid_ord),len(calendar)),-1,dtype=np.int32)
    positions[a['sid'],a['date']]=np.arange(n,dtype=np.int32)
    previous=np.full(n,-1,dtype=np.int32);ordered=np.lexsort((a['date'],a['sid']));counts=np.bincount(a['sid'],minlength=len(sid_ord));starts=np.r_[0,np.cumsum(counts)]
    for i in range(len(sid_ord)):
        selected=ordered[starts[i]:starts[i+1]];effective=selected[a['suspended'][selected]!=1];window=int(factor['window'])
        previous[effective[window:]]=effective[:-window]
    counts=Counter();factor_difference=Decimal(0);label_difference=Decimal(0)
    def adjusted(index,field):return Decimal(int(a[field][index]))*Decimal(str(float(a['adj_factor'][index])))
    with (root/'factor-rows.jsonl').open() as stream:
        for line in stream:
            r=json.loads(line);s=sid_ord[r['security_id']];d=day_ord[r['date']];i=int(positions[s,d]);counts['rows']+=1
            if r['factor_status']=='known':
                j=int(previous[i]);assert i>=0 and j>=0 and a['suspended'][i]==0 and a['date'][j]<d
                assert np.all(positions[s,int(a['date'][j]):d+1]>=0),(r,'unexplained history gap')
                value=adjusted(i,'close')/adjusted(j,'close')-1
                factor_difference=max(factor_difference,abs(value-Decimal(r['factor_value'])));counts['known_factors']+=1
            elif r['factor_status']=='warmup':
                assert i>=0 and a['suspended'][i]==0 and previous[i]<0,r
                counts['factor_warmup']+=1
            else:
                assert i>=0 and a['suspended'][i]==1 and r['factor_value'] is None,r
                counts['factor_suspended']+=1
            entry=d+1;end=d+int(study['label']['horizon']);assert r['label_start']==calendar[entry] and r['label_end']==calendar[end]
            x,y=int(positions[s,entry]),int(positions[s,end])
            if r['label_status']=='mature':
                assert x>=0 and y>=0 and a['suspended'][x]==a['suspended'][y]==0
                assert a['open'][x]>0 and a['close'][y]>0
                value=adjusted(y,'close')/adjusted(x,'open')-1
                label_difference=max(label_difference,abs(value-Decimal(r['label_value'])));counts['mature_labels']+=1
            elif x<0 or y<0:
                delisted=meta['securities'][s].get('delist_date');assert delisted and any(calendar[k]>=delisted for k in (entry,end) if positions[s,k]<0),r
                assert r['label_value'] is None;counts['label_after_delisting_missing']+=1
            else:
                assert a['suspended'][x]==1 or a['suspended'][y]==1,r
                assert r['label_value'] is None;counts['label_endpoint_suspended']+=1
    assert factor_difference<Decimal('1e-20') and label_difference<Decimal('1e-20'),(factor_difference,label_difference)
    return {'passed':True,'counts':dict(counts),'max_factor_difference':str(factor_difference),'max_label_difference':str(label_difference),'tolerance':'1e-20','scope':'Every exported factor and label checked against frozen raw prices, adjustment ratios, effective-day history and exchange-calendar label dates. All unavailable values classified using raw suspension/listing data. No production evaluator imports.','input_manifest_sha256':hashlib.sha256((root/'run_manifest.json').read_bytes()).hexdigest()}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,required=True);parser.add_argument('--data',type=Path,required=True);args=parser.parse_args()
    result=verify(args.root,args.data);(args.root/'independent-price-verification.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');print(json.dumps(result,ensure_ascii=False))
