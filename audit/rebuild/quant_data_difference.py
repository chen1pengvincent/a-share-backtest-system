from pathlib import Path
import sys,json,copy,collections,csv
import numpy as np
import os
ROOT=Path(os.environ.get('ASHARE_AUDIT_ROOT', str(Path(__file__).resolve().parents[1])))
sys.path.insert(0,str(ROOT/'rebuild'))
import indicators as I
import signals as S
I.CACHE=Path('/tmp/quant-indicators-no-write')
START='2022-06-01'; END='2026-09-30'; EVAL='2023-06-01'; EVALEND='2026-09-29'
jm=json.loads((ROOT/'rebuild/data_jq100/meta.json').read_text())
tm=json.loads((ROOT/'rebuild/data2/meta.json').read_text())
codes=sorted({s['code'] for s in jm['securities']}&{s['code'] for s in tm['securities']})
calendar=sorted(set(jm['calendar'])&set(tm['calendar']))
calendar=[d for d in calendar if START<=d<=END]
def subset(name,meta):
 z=np.load(ROOT/'rebuild'/name/'bars.npz')
 cs={s['code']:i for i,s in enumerate(meta['securities'])}
 smap=np.full(len(meta['securities']),-1,dtype=np.int32)
 for i,c in enumerate(codes):smap[cs[c]]=i
 dm={d:i for i,d in enumerate(calendar)}
 dmap=np.array([dm.get(d,-1) for d in meta['calendar']],dtype=np.int32)
 sid=z['sid'];date=z['date'];sel=(smap[sid]>=0)&(dmap[date]>=0)
 a={n:z[n][sel] for n in z.files};a['sid']=smap[sid[sel]];a['date']=dmap[date[sel]]
 order=np.lexsort((a['date'],a['sid']));a={n:v[order] for n,v in a.items()}
 secs=[copy.deepcopy(meta['securities'][cs[c]]) for c in codes]
 ptr=np.r_[0,np.cumsum(np.bincount(a['date'],minlength=len(calendar)))];rows=np.argsort(a['date'],kind='stable')
 m=copy.copy(meta);m.update(calendar=calendar,securities=secs,row_count=len(a['sid']),dataset_identity='diagnostic-'+name)
 return I.Panel(m,calendar,secs,a,ptr,rows,str(ROOT/'rebuild'/name))
T=subset('data2',tm);J=subset('data_jq100',jm)
ta,ja=T.arrays,J.arrays
tk=ta['sid'].astype(np.int64)*len(calendar)+ta['date'];jk=ja['sid'].astype(np.int64)*len(calendar)+ja['date']
common,ti,ji=np.intersect1d(tk,jk,return_indices=True)
focus=(np.array(calendar)[ta['date'][ti]]>=EVAL)&(np.array(calendar)[ta['date'][ti]]<=EVALEND)
live=focus&(ta['suspended'][ti]==0)&(ja['suspended'][ji]==0)
def samples(mask,values=None,limit=15):
 inds=np.flatnonzero(mask)
 inds=sorted(inds,key=lambda x:(calendar[int(ta['date'][ti[x]])],codes[int(ta['sid'][ti[x]])]))
 out=[]
 for x in inds[:limit]:
  r={'date':calendar[int(ta['date'][ti[x]])],'code':codes[int(ta['sid'][ti[x]])]}
  if values:
   for n,v in values.items():
    val=v[x];r[n]=val.item() if hasattr(val,'item') else val
  out.append(r)
 return out
def diffs(x,y,scale=1):
 x=x[ti]/scale;y=y[ji]/scale
 finite=np.isfinite(x)&np.isfinite(y);delta=np.abs(x-y);m=focus&finite&(delta>1e-8)
 return {'comparable_focus':int((focus&finite).sum()),'different_focus':int(m.sum()),'different_live':int((m&live).sum()),'max_abs_focus':float(delta[focus&finite].max()) if (focus&finite).any() else None,'missing_t_only':int((focus&~np.isfinite(x)&np.isfinite(y)).sum()),'missing_j_only':int((focus&np.isfinite(x)&~np.isfinite(y)).sum()),'samples':samples(m,{'tushare':x,'jq':y})}
result={'windows':{'warmup_start':START,'evaluation_start':EVAL,'evaluation_end':EVALEND,'data_end':END},'rows':{'tushare_subset':T.rows,'jq_subset':J.rows,'matched':len(common),'tushare_only':len(tk)-len(common),'jq_only':len(jk)-len(common),'focus_matched':int(focus.sum()),'focus_live_both':int(live.sum())},'fields':{}}
for n in ['open','high','low','close','limit_up','limit_down','provider_reference_price']:
 result['fields'][n]=diffs(ta[n],ja[n],10000)
for n in ['st','suspended','delisting','corporate_action_pending','opening_blocked']:
 result['fields'][n]=diffs(ta[n],ja[n])
mult=np.array([1e4,1e8,1,0])
tcap=ta['circ_mv']*mult[ta['circ_mv_unit']];jcap=ja['circ_mv']*mult[ja['circ_mv_unit']]
result['fields']['circ_mv_yuan']=diffs(tcap,jcap)
rel=np.abs(tcap[ti]-jcap[ji])/np.maximum(np.abs(jcap[ji]),1)
result['fields']['circ_mv_yuan']['relative_quantiles_live']=np.nanquantile(rel[live],[.5,.9,.99,1]).tolist()
capflip=focus&((tcap[ti]>=5e9)!=(jcap[ji]>=5e9))
result['cap_50e8_gate_flips']={'count':int(capflip.sum()),'samples':samples(capflip,{'tushare':tcap[ti],'jq':jcap[ji]})}
print('input compared',flush=True)
tables={'tushare':I.compute(T,cache=False),'jq':I.compute(J,cache=False)}
spec=json.loads((ROOT/'rebuild/strategy.json').read_text())
def all_hits(panel,table):
 f=S.Funnel(panel,table,spec);hits=np.zeros(panel.rows,dtype=bool);eligible=np.zeros(panel.rows,dtype=bool)
 for d,day in enumerate(calendar):
  if day<EVAL or day>EVALEND:continue
  scan=f.scan(d);rows=scan[0];hits[rows]=scan[5];eligible[rows]=scan[2]
 return hits,eligible
th,te=all_hits(T,tables['tushare']);jh,je=all_hits(J,tables['jq'])
tt=tables['tushare'];jt=tables['jq']
known=focus&(tt['status'][ti]==I.STATUS_KNOWN)&(jt['status'][ji]==I.STATUS_KNOWN)
buyt=(tt['bbi'][ti]>tt['ma60'][ti])&(tt['j'][ti]<-13)
buyj=(jt['bbi'][ji]>jt['ma60'][ji])&(jt['j'][ji]<-13)
exit_t=tt['bbi'][ti]<tt['ma60'][ti];exit_j=jt['bbi'][ji]<jt['ma60'][ji]
values={'t_j':tt['j'][ti],'jq_j':jt['j'][ji],'t_bbi_over_ma60':tt['bbi'][ti]/tt['ma60'][ti],'jq_bbi_over_ma60':jt['bbi'][ji]/jt['ma60'][ji],'t_eligible':te[ti],'jq_eligible':je[ji],'t_hit':th[ti],'jq_hit':jh[ji]}
result['signals']={'known_comparable':int(known.sum()),'entry_formula_flips':int((known&(buyt!=buyj)).sum()),'trend_exit_flips':int((known&(exit_t!=exit_j)).sum()),'funnel_hit_flips':int((focus&(th[ti]!=jh[ji])).sum()),'t_hits':int(th.sum()),'jq_hits':int(jh.sum()),'first_entry_formula_flips':samples(known&(buyt!=buyj),values),'first_funnel_flips':samples(focus&(th[ti]!=jh[ji]),values),'first_trend_exit_flips':samples(known&(exit_t!=exit_j),values)}
print('signals compared',flush=True)
# Use JoinQuant factors on Tushare raw data ONLY as a diagnostic isolation; do not save derived data.
cross=copy.copy(T);cross.arrays=dict(ta);cross.arrays['adj_factor']=ta['adj_factor'].copy();cross.arrays['adj_factor'][ti]=ja['adj_factor'][ji]
cross.meta=dict(T.meta,dataset_identity='diagnostic-counterfactual-jq-factor')
ct=I.compute(cross,cache=False);ch,ce=all_hits(cross,ct)
result['diagnostic_jq_factor_on_tushare']={'purpose':'仅隔离因子影响，不能作为Tushare纯源交付数据','funnel_hit_flips_vs_jq':int((focus&(ch[ti]!=jh[ji])).sum()),'entry_formula_flips_vs_jq':int((known&(((ct['bbi'][ti]>ct['ma60'][ti])&(ct['j'][ti]<-13))!=buyj)).sum()),'trend_exit_flips_vs_jq':int((known&((ct['bbi'][ti]<ct['ma60'][ti])!=exit_j)).sum())}
# Factor stability within intervals with no Tushare corporate-factor change.
same_sec=(ta['sid'][ti][1:]==ta['sid'][ti][:-1]);tstep=np.abs(np.diff(ta['adj_factor'][ti]))>1e-10;jstep=np.abs(np.diff(ja['adj_factor'][ji]))>1e-10
mask=same_sec&focus[1:]&live[1:]&live[:-1]
qprice=ja['close'][ji]/10000*ja['adj_factor'][ji]
result['factor_noise']={'paired_daily_intervals':int(mask.sum()),'t_factor_changes':int((mask&tstep).sum()),'jq_derived_factor_changes':int((mask&jstep).sum()),'jq_changes_when_t_constant':int((mask&jstep&~tstep).sum()),'export_qfq_close_on_cent_fraction':float(np.mean(np.abs(qprice*100-np.rint(qprice*100))<1e-6))}
# Pure Tushare corporate-event reconstructions: affine cash/split vs multiplicative ex-reference factor.
tc=json.loads((ROOT/'rebuild/data2/corporate.json').read_text())['distributions'];t_byid=collections.defaultdict(list)
for e in tc:t_byid[e['security_id']].append(e)
affine=np.empty(T.rows);mul=np.empty(T.rows);corp_stats=[];affine_prices={n:np.empty(T.rows) for n in ['open','high','low','close']}
for s,sec in enumerate(T.securities):
 ids=np.flatnonzero(ta['sid']==s);ds=np.array(calendar)[ta['date'][ids]];raw=ta['close'][ids]/10000
 ev=sorted([e for e in t_byid[sec['security_id']] if START<e.get('ex_date','')<=END],key=lambda e:e['ex_date'])
 a=np.ones(len(ids));b=np.zeros(len(ids));m=np.ones(len(ids))
 for e in ev:
  day=e['ex_date'];cash=float(e.get('cash_gross_per_share') or 0);bonus=float(e.get('bonus_ratio') or 0);before=ds<day
  a[before]/=1+bonus;b[before]=(b[before]-cash)/(1+bonus)
  prev=np.flatnonzero(before&(raw>0))
  if len(prev):m[before]*=(raw[prev[-1]]-cash)/(raw[prev[-1]]*(1+bonus))
 ac=raw*a+b;affine[ids]=np.divide(ac,raw,out=np.ones_like(raw),where=raw!=0);mul[ids]=m
 for n in affine_prices:affine_prices[n][ids]=ta[n][ids]/10000*a+b
 corp_stats.append({'code':sec['code'],'events':len(ev)})
afp=copy.copy(T);afp.arrays=dict(ta,adj_factor=affine);afp.meta=dict(T.meta,dataset_identity='diagnostic-tushare-affine-closefactor')
aft=I.compute(afp,cache=False);afh,afe=all_hits(afp,aft)
mp=copy.copy(T);mp.arrays=dict(ta,adj_factor=mul);mp.meta=dict(T.meta,dataset_identity='diagnostic-tushare-multiplicative')
mt=I.compute(mp,cache=False);mh,me=all_hits(mp,mt)
qraw=ja['close'][ji]/10000;ta_raw=ta['close'][ti]/10000
for label,fac,tab,hit in [('affine_close_factor',affine,aft,afh),('multiplicative_ex_reference',mul,mt,mh)]:
 price=ta_raw*fac[ti];delta=np.abs(price-qprice)
 result[label]={'formula':'各未来除权事件逐次 P <- (P-cash)/(1+bonus)' if label.startswith('affine') else 'P * product((prev_close-cash)/(prev_close*(1+bonus)))','qfq_close_abs_error_live_quantiles':np.quantile(delta[live],[.5,.9,.99,1]).tolist(),'qfq_close_within_half_cent_live':int((live&(delta<=.00500001)).sum()),'qfq_close_within_cent_live':int((live&(delta<=.01000001)).sum()),'funnel_hit_flips_vs_jq':int((focus&(hit[ti]!=jh[ji])).sum()),'entry_formula_flips_vs_jq':int((known&(((tab['bbi'][ti]>tab['ma60'][ti])&(tab['j'][ti]<-13))!=buyj)).sum()),'trend_exit_flips_vs_jq':int((known&((tab['bbi'][ti]<tab['ma60'][ti])!=exit_j)).sum()),'largest_errors':samples(live&(delta>.1),{'constructed':price,'jq_export':qprice,'abs_error':delta})}
# True affine OHLC, stored in temporary float fixed-point arrays with factor one.
ap=copy.copy(T);ap.arrays=dict(ta,adj_factor=np.ones(T.rows));ap.arrays.update({n:v*10000 for n,v in affine_prices.items()});ap.meta=dict(T.meta,dataset_identity='diagnostic-affine-ohlc')
at=I.compute(ap,cache=False);ah,ae=all_hits(ap,at)
result['affine_ohlc']={'funnel_hit_flips_vs_jq':int((focus&(ah[ti]!=jh[ji])).sum()),'entry_formula_flips_vs_jq':int((known&(((at['bbi'][ti]>at['ma60'][ti])&(at['j'][ti]<-13))!=buyj)).sum()),'trend_exit_flips_vs_jq':int((known&((at['bbi'][ti]<at['ma60'][ti])!=exit_j)).sum())}
result['corporate_subset']={'events':sum(r['events'] for r in corp_stats),'securities_no_events':[r['code'] for r in corp_stats if r['events']==0]}
result['example_000001']=[]
for day in ['2022-06-01','2023-06-01','2023-06-14','2024-06-14','2026-09-29']:
 mask=(ta['sid'][ti]==codes.index('000001.SZ'))&(np.array(calendar)[ta['date'][ti]]==day)
 result['example_000001']+=samples(mask,{'raw_tushare':ta_raw,'raw_jq':qraw,'jq_qfq_close':qprice,'t_affine_close':ta_raw*affine[ti],'t_mul_close':ta_raw*mul[ti]})
out=Path('/tmp/quant-data-difference.json');out.write_text(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=True))
np.savez_compressed('/tmp/quant-data-difference-tables.npz',common_keys=common,tushare_rows=ti,jq_rows=ji,t_hits=th,jq_hits=jh,t_j=tt['j'],jq_j=jt['j'],t_bbi=tt['bbi'],jq_bbi=jt['bbi'],t_ma60=tt['ma60'],jq_ma60=jt['ma60'])
print(json.dumps({k:v for k,v in result.items() if k not in ['fields']},ensure_ascii=False,indent=2))
