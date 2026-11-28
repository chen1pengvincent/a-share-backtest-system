"""Independent ledger audit for the fixed-20%-tax JoinQuant acceptance profile.

Uses only Decimal and raw NPZ data; does not import the backtest engine.
Run: python audit/reports/independent-ledger-check.py RUN_DIRECTORY OUTPUT_JSON
"""
import argparse
from pathlib import Path
import json, collections, hashlib
from decimal import Decimal as D, ROUND_HALF_UP
import numpy as np
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('run_directory', type=Path)
parser.add_argument('output', type=Path)
args = parser.parse_args()
P = args.run_directory.resolve()
m = json.loads((P / 'run_manifest.json').read_text())
def J(key):
 return json.loads((P / m['files'][key]['path']).read_text())
def L(key):
 return [json.loads(x) for x in (P / m['files'][key]['path']).read_text().splitlines()]
a=J('final_account');t=L('trades');cs=L('corporate_events');days=L('daily');closed=L('closed_trades');opened=L('open_positions')

issues=[];check_count=collections.Counter()
def ck(test,label,detail=None):
 check_count[label]+=1
 if not test: issues.append({'check':label,'detail':detail})
q=lambda x:D(x).quantize(D('.01'),rounding=ROUND_HALF_UP)
TF=collections.defaultdict(list);CF={x['date']:x for x in cs}
for f in t: TF[f['date']].append(f)
for label,rows in [('trades',t),('daily',days),('corporate',cs)]:ck([x['date'] for x in rows]==sorted(x['date'] for x in rows),label+'_date_order')
ck([x['date'] for x in days]==m['calendar'],'daily_calendar_exact')
ck(len({x['order_id'] for x in t})==len(t),'unique_fill_order_ids')
lotqty={};parents={};lotsec={};cash=D(m['initial_cash']);receivables=D(0);pnl=collections.defaultdict(lambda:D(0));bylot=collections.defaultdict(list);dist_by_root=collections.defaultdict(lambda:D(0));tax_by_root=collections.defaultdict(lambda:D(0));share_history={};cash_history={};recv_history={};independent_closed_dates={}
def root(lot):
 while lot in parents:lot=parents[lot]
 return lot
for day in m['calendar']:
 c=CF.get(day,{})
 for b in c.get('bonus',[]):
  total=0
  for x in b['created_lots']:
   lid=x['lot_id'];par=x['parent_lot_id'];ck(lid not in lotqty,'bonus_lot_unique',lid);ck(par in lotqty,'bonus_parent_known',par)
   parents[lid]=par;lotsec[lid]=b['security_id'];lotqty[lid]=x['quantity'];total+=x['quantity']
  ck(total==b['shares'],'bonus_shares_total',day)
 for e in c.get('cash',[]):
  ck(q(D(e['gross'])-D(e['tax']))==D(e['amount']),'cash_gross_minus_tax',e['event_id'])
  ck(q(D(e['quantity'])*D(e['cash_gross_per_share']))==D(e['gross']),'cash_quantity_rate',e['event_id'])
  ck(q(D(e['gross'])*D('.2'))==D(e['tax']),'declared_fixed20_tax',e['event_id'])
  ck(sum(D(x['amount']) for x in e['entitled_lots'])==D(e['amount']),'cash_entitled_lots_sum',e['event_id'])
  for x in e['entitled_lots']:
   ck(x['lot_id'] in lotqty,'cash_entitled_lot_known',x['lot_id']);r=root(x['lot_id']);pnl[r]+=D(x['amount']);dist_by_root[r]+=D(x['gross']);tax_by_root[r]+=D(x['tax'])
  receivables+=D(e['amount'])
 for e in c.get('paid',[]):cash+=D(e['amount']);receivables-=D(e['amount'])
 for f in TF[day]:
  lid=f['lot_id'];qty=f['quantity'];notional=D(f['notional']);fee=sum(D(v) for v in f['fees'].values())
  ck(q(D(f['fill_price'])*qty)==notional,'fill_notional',f['order_id'])
  ck(max(D('5'),q(notional*D('.0001')))==D(f['fees']['commission']),'declared_commission',f['order_id'])
  ck((q(notional*D('.0005')) if f['side']=='sell' else D(0))==D(f['fees']['stamp_tax']),'declared_stamp_tax',f['order_id'])
  ck(D(f['fees']['transfer_fee'])==0,'declared_transfer_fee',f['order_id'])
  if f['side']=='buy':
   ck(lid not in lotqty,'buy_lot_unique',lid);lotqty[lid]=qty;lotsec[lid]=f['security_id'];cash-=notional+fee;pnl[lid]-=notional+fee
  else:
   ck(lid in lotqty,'sell_lot_known',lid);lotqty[lid]-=qty;cash+=notional-fee;pnl[root(lid)]+=notional-fee
   ck(lotqty[lid]>=0,'no_negative_shares',f['order_id'])
   if sum(n for ll,n in lotqty.items() if root(ll)==root(lid))==0:independent_closed_dates[root(lid)]=day
  bylot[root(lid)].append(f)
  ck(cash>=0,'cash_nonnegative',f['order_id'])
 share_history[day]={lid:qty for lid,qty in lotqty.items() if qty};cash_history[day]=cash;recv_history[day]=receivables
 d=next(x for x in days if x['date']==day)
 ck(cash==D(d['cash']),'daily_cash_exact',day);ck(receivables==D(d['receivables']),'daily_receivables_exact',day)
ck(cash==D(a['cash']),'final_cash_exact');ck({k:v for k,v in lotqty.items() if v}=={l['lot_id']:l['quantity'] for l in a['lots']},'final_lot_quantities_exact')
ck(not any(x['quantity'] for x in a['rebuild_corporate']['registrations'].values()),'no_pending_registered_rights')
roots=set(bylot);rem={r:sum(qty for l,qty in lotqty.items() if root(l)==r) for r in roots};cids={r for r in roots if rem[r]==0};oids=roots-cids
ck(cids=={r['position_id'] for r in closed},'closed_position_membership_exact');ck(oids=={r['position_id'] for r in opened},'open_position_membership_exact')
ck(len(cids)==len(closed),'no_duplicate_closed_position');ck(len(oids)==len(opened),'no_duplicate_open_position')
for row in closed+opened:
 r=row['position_id'];fs=bylot[r];buy=[f for f in fs if f['side']=='buy'];sell=[f for f in fs if f['side']=='sell']
 ck(pnl[r]==D(row['net_pnl']),'position_net_pnl_exact',r)
 ck(sorted(f['order_id'] for f in fs)==sorted(row['fill_ids']),'position_fill_membership_exact',r)
 ck(sum(f['quantity'] for f in buy)==row['bought_quantity'],'position_bought_qty',r)
 ck(sum(f['quantity'] for f in sell)==row['sold_quantity'],'position_sold_qty',r)
 ck(dist_by_root[r]==D(row['cash_distributions']),'position_distribution',r)
 ck(tax_by_root[r]==D(row['dividend_tax']),'position_dividend_tax',r)
 if r in cids:ck(independent_closed_dates[r]==row['close_date'],'closed_date',r)
# Price every held share from underlying NPZ, without importing any run-result or engine code.
data=Path(m['parameters']['data']);meta=json.loads((data/'meta.json').read_text());secidx={s['security_id']:i for i,s in enumerate(meta['securities'])};di={s:i for i,s in enumerate(meta['calendar'])};needed={secidx[s] for s in lotsec.values()};z=np.load(data/'bars.npz');sids=z['sid'];dates=z['date'];cl=z['close'];pick=np.flatnonzero(np.isin(sids,list(needed)) & (dates>=di[m['start']]) & (dates<=di[m['end']]));prices={(int(sids[i]),int(dates[i])):D(int(cl[i]))/D(10000) for i in pick};equities=[]
for d in days:
 day=d['date'];mv=D(0)
 for lid,qty in share_history[day].items():
  px=prices.get((secidx[lotsec[lid]],di[day]));ck(px is not None,'held_daily_price_exists',(day,lid))
  if px is not None:mv+=px*qty
 eq=cash_history[day]+recv_history[day]+mv;equities.append(eq)
 ck(mv==D(d['holdings_value']),'daily_holdings_value_exact',day);ck(eq==D(d['equity']),'daily_equity_exact',day)
# Ensure all source distributions owed to recorded holdings were emitted, including zero or delayed amounts.
source_events=json.loads((data/'corporate.json').read_text())['distributions'];actual_cash={e['event_id']:e for c in cs for e in c['cash']};actual_bonus={e['event_id']:e for c in cs for e in c['bonus']};expected_cash={};expected_bonus={}
for e in source_events:
 rd=e.get('record_date');xd=e.get('ex_date')
 if rd not in share_history or not(m['start']<=xd<=m['end']):continue
 eligible={lid:qty for lid,qty in share_history[rd].items() if lotsec[lid]==e['security_id']}
 qty=sum(eligible.values())
 if not qty:continue
 if D(e.get('cash_gross_per_share') or '0')>0:expected_cash[e['event_id']]=qty;ck(e['event_id'] in actual_cash,'owed_source_cash_emitted',e['event_id'])
 if D(e.get('bonus_ratio') or '0')>0:expected_bonus[e['event_id']]=qty;ck(e['event_id'] in actual_bonus,'owed_source_bonus_emitted',e['event_id'])
 if e['event_id'] in actual_cash:ck(qty==actual_cash[e['event_id']]['quantity'],'record_day_cash_qty',e['event_id'])
 if e['event_id'] in actual_bonus:ck(sum(int(D(qty)*D(e['bonus_ratio'])) for qty in eligible.values())==actual_bonus[e['event_id']]['shares'],'record_day_bonus_qty',e['event_id'])
ck(set(expected_cash)==set(actual_cash),'cash_source_event_set');ck(set(expected_bonus)==set(actual_bonus),'bonus_source_event_set')
peak=D(m['initial_cash']);mdd=D(0)
for e in equities:peak=max(peak,e);mdd=max(mdd,(peak-e)/peak)
output={'method':'Standalone Decimal arithmetic and raw NPZ prices; no application imports and no run_results.position_results reuse','source':str(P),'run_id':m['run_id'],'checks':dict(check_count),'issue_count':len(issues),'issues':issues,'facts':{'sessions':len(days),'fills':len(t),'buys':sum(f['side']=='buy' for f in t),'sells':sum(f['side']=='sell' for f in t),'initial_cash':m['initial_cash'],'final_cash':str(cash),'final_market_value':str(equities[-1]-cash-receivables),'final_receivables':str(receivables),'final_equity':str(equities[-1]),'return':str(equities[-1]/D(m['initial_cash'])-1),'max_drawdown':str(mdd),'closed_positions':len(cids),'winning_positions':sum(pnl[r]>0 for r in cids),'win_rate':str(D(sum(pnl[r]>0 for r in cids))/len(cids)),'open_positions':len(oids),'closed_net_pnl':str(sum(pnl[r] for r in cids)),'open_cash_cost':str(-sum(pnl[r] for r in oids)),'cash_distribution_gross':str(sum(dist_by_root.values())),'cash_distribution_tax':str(sum(tax_by_root.values())),'cash_distribution_net':str(sum(dist_by_root.values())-sum(tax_by_root.values())),'actual_cash_events':len(actual_cash),'actual_bonus_events':len(actual_bonus)}}
args.output.write_text(json.dumps(output,ensure_ascii=False,indent=2))
print(json.dumps(output,ensure_ascii=False,indent=2))
raise SystemExit(0 if not issues else 2)
