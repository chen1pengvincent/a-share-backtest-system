from pathlib import Path
exec(Path(__file__).with_name('quant_data_difference.py').read_text().split('T=subset')[0])
T=subset('data2',tm);J=subset('data_jq100',jm);ta,ja=T.arrays,J.arrays
tk=ta['sid'].astype(np.int64)*len(calendar)+ta['date'];jk=ja['sid'].astype(np.int64)*len(calendar)+ja['date'];common,ti,ji=np.intersect1d(tk,jk,return_indices=True)
dates=np.array(calendar)[ta['date'][ti]];mask=(dates>=EVAL)&(dates<=EVALEND)&(ta['suspended'][ti]==0)&(ja['suspended'][ji]==0)
tc=json.loads((ROOT/'rebuild/data2/corporate.json').read_text())['distributions'];byid=collections.defaultdict(list)
for e in tc:byid[e['security_id']].append(e)
formulas={k:np.ones(T.rows) for k in ['normalized_factor','cash_exact','cash_round_cent','provider_reference']}
for s,sec in enumerate(T.securities):
 ids=np.flatnonzero(ta['sid']==s);ds=np.array(calendar)[ta['date'][ids]];raw=ta['close'][ids]/10000;tf=ta['adj_factor'][ids]
 good=np.flatnonzero(np.isfinite(tf)&(raw>0))
 if not len(good):continue
 formulas['normalized_factor'][ids]=tf/tf[good[-1]]
 for e in sorted([e for e in byid[sec['security_id']] if START<e.get('ex_date','')<=END],key=lambda e:e['ex_date']):
  day=e['ex_date'];cash=float(e.get('cash_gross_per_share') or 0);bonus=float(e.get('bonus_ratio') or 0);before=ds<day;prev=np.flatnonzero(before&(raw>0));cur=np.flatnonzero(ds==day)
  if not len(prev):continue
  pc=raw[prev[-1]];ex=(pc-cash)/(1+bonus);ref=ta['provider_reference_price'][ids[cur[0]]]/10000 if len(cur) else ex
  formulas['cash_exact'][ids[before]]*=ex/pc
  formulas['cash_round_cent'][ids[before]]*=np.floor(ex*100+.5)/100/pc
  formulas['provider_reference'][ids[before]]*=ref/pc if ref>0 else ex/pc
q=ja['close'][ji]/10000*ja['adj_factor'][ji];raw=ta['close'][ti]/10000
out={}
for name,f in formulas.items():
 p=raw*f[ti];delta=np.abs(p-q)
 out[name]={'quantiles':np.nanquantile(delta[mask],[.5,.9,.99,1]).tolist(),'within_halfcent':int((mask&(delta<=.0050001)).sum()),'matches_rounded':int((mask&(np.abs(np.floor(p*100+.5)/100-q)<1e-6)).sum()),'matches_truncated':int((mask&(np.abs(np.floor(p*100+1e-8)/100-q)<1e-6)).sum()),'max_relative':float(np.nanmax(delta[mask]/q[mask]))}
 for mode,price in [('full',p),('rounded',np.floor(p*100+.5)/100)]:
  pp=copy.copy(T);aa=dict(ta);aa['adj_factor']=np.divide((ta['close']/10000*f if mode=='full' else np.floor(ta['close']/10000*f*100+.5)/100),ta['close']/10000,out=np.ones(T.rows),where=ta['close']>0);pp.arrays=aa
  tt=I.compute(pp,cache=False);jt=I.compute(J,cache=False)
  valid=mask&(tt['status'][ti]==1)&(jt['status'][ji]==1)
  buy=(tt['bbi'][ti]>tt['ma60'][ti])&(tt['j'][ti]<-13);jbuy=(jt['bbi'][ji]>jt['ma60'][ji])&(jt['j'][ji]<-13)
  out[name][mode+'_entry_flips']=int((valid&(buy!=jbuy)).sum());out[name][mode+'_trend_flips']=int((valid&((tt['bbi'][ti]<tt['ma60'][ti])!=(jt['bbi'][ji]<jt['ma60'][ji]))).sum())
print(json.dumps(out,ensure_ascii=False,indent=2))
out['example_000001']=[]
for d in ['2022-06-01','2023-06-01','2023-06-14','2024-06-14']:
 k=np.flatnonzero((ta['sid'][ti]==codes.index('000001.SZ'))&(dates==d))[0];out['example_000001'].append({'date':d,'jq':q[k],**{name:raw[k]*f[ti[k]] for name,f in formulas.items()}})
json.dump(out,open('/tmp/quant-factor-probe.json','w'),ensure_ascii=False,indent=2)
