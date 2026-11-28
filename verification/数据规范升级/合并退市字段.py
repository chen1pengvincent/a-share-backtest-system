from collections import Counter,defaultdict
from pathlib import Path
import json,sys
p=Path(__file__).resolve().parent;sys.path.insert(0,str(p.parents[1]/'股票系统交接包-v3.1.1/source/scripts'))
from enrich_research_dataset import Archive
from itertools import chain
archives=[Archive(p/f) for f in ('delisted','delisted-extra')]
plan=[q for a in archives for q in a.plan]
assert len(plan)==678 and len({(q['api'],q['params']['ts_code']) for q in plan})==678
quotes={};fields={};coverage=Counter();seen=set();extras=defaultdict(set)
for req,rows,h in chain.from_iterable(a.observations('daily') for a in archives):
    for r in rows:
        if not(r['vol'] and r['vol']>0 and r['close'] and r['close']>0):continue
        k=r['ts_code'],r['trade_date'];quotes[k]=(r['close'],h);seen.add(k[0])
for req,rows,h in chain.from_iterable(a.observations('daily_basic') for a in archives):
    for r in rows:
        k=r['ts_code'],r['trade_date']
        if k not in quotes:continue
        coverage['joined']+=1
        if r['close']!=quotes[k][0]:coverage['source_close_disagreements']+=1;extras['source_close_disagreements'].add(k[0])
        for f in ('total_share','float_share','total_mv','circ_mv','turnover_rate','pb','pe_ttm'):
            if r[f] is None:coverage[f+'_null']+=1;extras[f].add(k[0])
            elif r[f]<=0:coverage[f+'_nonpositive']+=1
        fields[k]=h
coverage['unmatched_active_daily']=len(quotes.keys()-fields.keys());coverage['real_positive_quotes']=len(quotes)
out=dict(queries=len(plan),requested_codes=len({r['params']['ts_code'] for r in plan}),traded_codes=len(seen),counts=coverage,missing_basic_codes={f:sorted(ids) for f,ids in extras.items()})
(p/'退市合并核验.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print(out['counts'])

if not coverage['unmatched_active_daily'] and not any(coverage[k+'_null'] for k in ('total_share','float_share','total_mv','circ_mv','turnover_rate')):
    (p/'退市股回填事实.json').write_text('{}\n')
