#!/usr/bin/env python3
"""Independently reconcile one native JoinQuant result without application code.

Usage: python joinquant-independent-ledger-check.py --result RESULT.json --output REPORT.json
Original monetary values stay unchanged. Binary-float display residuals up to
0.000001 yuan are checked separately; share and position attribution is exact.
Native corporate actions differing from published terms are preserved in the
report rather than substituted with theoretical quantities or payments.
"""
import argparse
from pathlib import Path
import json,collections,hashlib
from decimal import Decimal as D
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--result", type=Path, required=True, help="Native JoinQuant result JSON")
parser.add_argument("--output", type=Path, required=True, help="Independent reconciliation report JSON")
args = parser.parse_args()
P = args.result
raw=P.read_bytes();b=json.loads(raw);cal=b['calendar'];meta=b['metadata'];tf=collections.defaultdict(list);cf=collections.defaultdict(list)
for f in b['trades']:tf[f['date']].append(f)
for c in b['corporate']:cf[c['date']].append(c)
snap={x['date']:x for x in b['position_snapshots']};daily={x['date']:x for x in b['daily']}
issues=[];nchecks=collections.Counter();residuals=collections.defaultdict(lambda:D(0));native_differences=[]
def check(ok,label,detail=None):
 nchecks[label]+=1
 if not ok:issues.append({'check':label,'detail':detail})
def near(x,y,label,detail=None):
 e=abs(D(x)-D(y));residuals[label]=max(e,residuals[label]);check(e<=D('0.000001'),label,{'difference':str(e),'where':detail})
check(cal==sorted(set(cal)),'calendar_unique_ordered');check([x['date'] for x in b['daily']]==cal,'daily_full_calendar');check([x['date'] for x in b['position_snapshots']]==cal,'snapshots_full_calendar')
check(len({x['trade_id'] for x in b['trades']})==len(b['trades']),'fill_unique')
lotqty={};lotcode={};parent={};groups={};cash=D(meta['initial_cash']);share_history={};lastsold={}
def root(lid):
 while lid in parent:lid=parent[lid]
 return lid
def codequant():
 q=collections.Counter()
 for lid,qty in lotqty.items():
  if qty:q[lotcode[lid]]+=qty
 return dict(q)
for day in cal:
 for c in cf[day]:
  check(codequant()=={k:x['quantity'] for k,x in c['positions_before'].items()},'corporate_before_native_shares',day)
  near(cash,c['cash_before'],'corporate_before_cash',day)
  alloccash=D(0)
  for x in c['allocations']:
   lid=x['lot_id']
   if x['kind']=='bonus':
    par=x['parent_lot_id'];check(par in lotqty,'bonus_parent_exists',day);check(lid not in lotqty,'bonus_unique_child',day);parent[lid]=par;lotqty[lid]=x['quantity'];lotcode[lid]=lotcode[par];g=groups[root(par)];g['bonus_quantity']+=x['quantity'];g['lot_ids'].append(lid);g['distribution_event_ids'].add(x['event_id'])
    if D(x.get('expected_quantity',x['quantity']))!=x['quantity']:native_differences.append({'date':day,'event_id':x['event_id'],'code':lotcode[lid],'kind':'bonus','expected_quantity':x['expected_quantity'],'native_quantity':x['quantity']})
   elif x['kind']=='cash':
    check(lid in lotqty,'cash_lot_exists',day);check(root(lid)==x['root_id'],'cash_root_matches_ancestry',day);g=groups[root(lid)];g['cash_distributions']+=D(x['gross']);g['dividend_tax']+=D(x['tax']);g['distribution_event_ids'].add(x['event_id']);alloccash+=D(x['amount']);check(D(x['gross'])-D(x['tax'])==D(x['amount']),'distribution_components_exact',day)
   else:check(False,'known_allocation_kind',x['kind'])
  check(alloccash==D(c['cash_delta']),'cash_allocation_native_delta_exact',day);near(D(c['cash_after'])-D(c['cash_before']),c['cash_delta'],'corporate_native_cash_delta',day);cash+=D(c['cash_delta']);near(cash,c['cash_after'],'corporate_after_cash',day)
  check(codequant()=={k:x['quantity'] for k,x in c['positions_after'].items()},'corporate_after_native_shares',day)
 for f in tf[day]:
  lid=f['lot_id'];q=f['quantity'];code=f['code'];fees=D(f['fees']);notional=D(f['notional'])
  check(type(q) is int and q>0,'positive_integer_fill_quantity',f['trade_id']);check(notional==D(f['price'])*q,'fill_notional_exact',f['trade_id'])
  check(fees>=0,'nonnegative_native_fee',f['trade_id'])
  if f['side']=='buy':
   check(lid not in lotqty,'unique_buy_root',lid);lotqty[lid]=q;lotcode[lid]=code;cash-=notional+fees
   groups[lid]={'code':code,'buy_notional':notional,'sell_notional':D(0),'fees':fees,'cash_distributions':D(0),'dividend_tax':D(0),'bought_quantity':q,'sold_quantity':0,'bonus_quantity':0,'open_date':day,'lot_ids':[lid],'fill_ids':[f['trade_id']],'distribution_event_ids':set()}
  elif f['side']=='sell':
   check(lid in lotqty,'sell_lot_exists',lid);check(code==lotcode[lid],'sell_code_matches_lot',lid);lotqty[lid]-=q;check(lotqty[lid]>=0,'no_negative_shares',lid);g=groups[root(lid)];g['sell_notional']+=notional;g['fees']+=fees;g['sold_quantity']+=q;g['fill_ids'].append(f['trade_id']);lastsold[root(lid)]=day;cash+=notional-fees
  else:check(False,'known_side',f['side'])
  check(root(lid)==f['root_id'],'trade_root_matches_ancestry',f['trade_id']);check(cash>=0,'cash_nonnegative',f['trade_id'])
 actual={x['lot_id']:x['quantity'] for x in snap[day]['lots']};expected={lid:q for lid,q in lotqty.items() if q};check(actual==expected,'daily_lot_quantities_exact',day)
 for x in snap[day]['lots']:check(x['root_id']==root(x['lot_id']),'snapshot_root_matches_ancestry',day)
 check(codequant()=={k:x['quantity'] for k,x in snap[day]['positions'].items()},'daily_native_positions_exact',day);check(snap[day]['positions']==daily[day]['positions'],'daily_snapshot_native_positions_identical',day)
 near(cash,snap[day]['cash'],'daily_snapshot_cash',day);near(cash,daily[day]['cash'],'daily_cash',day)
 mv=D(0)
 for code,x in daily[day]['positions'].items():
  value=D(x['price'])*x['quantity'];near(value,x['value'],'native_position_value',day);mv+=value
 near(mv,daily[day]['holdings_value'],'daily_holdings_value',day);near(cash+mv,daily[day]['equity'],'daily_equity',day)
 share_history[day]={lid:q for lid,q in lotqty.items() if q}
# Re-derive expected corporate allocations from record-date holdings, not from closed-position records.
expected_cash=set();expected_bonus=set();actual_cash=set();actual_bonus=set()
for c in b['corporate']:
 allocations=c['allocations']
 for e in c['events']:
  eligible={lid:q for lid,q in share_history.get(e['record_date'],{}).items() if lotcode[lid]==e['code']};total=sum(eligible.values());cash_alloc=[x for x in allocations if x['event_id']==e['event_id'] and x['kind']=='cash'];bonus_alloc=[x for x in allocations if x['event_id']==e['event_id'] and x['kind']=='bonus']
  if total and D(e['cash_gross_per_share'])>0:
   for lid in eligible:expected_cash.add((e['event_id'],lid))
   expected_gross=D(e['cash_gross_per_share'])*total;actual_gross=sum((D(x['gross']) for x in cash_alloc),D(0))
   if abs(expected_gross-actual_gross)>D('0.000001'):native_differences.append({'date':c['date'],'event_id':e['event_id'],'code':e['code'],'kind':'cash_gross','terms_quantity':total,'terms_gross':str(expected_gross),'native_implied_gross':str(actual_gross)})
  if total and D(e['bonus_ratio'])>0:
   for lid in eligible:expected_bonus.add((e['event_id'],lid))
  for x in cash_alloc:actual_cash.add((e['event_id'],x['lot_id']))
  for x in bonus_alloc:actual_bonus.add((e['event_id'],x['parent_lot_id']))
check(expected_cash==actual_cash,'record_date_entitled_cash_coverage',{'missing':list(expected_cash-actual_cash),'extra':list(actual_cash-expected_cash)});check(expected_bonus==actual_bonus,'record_date_entitled_bonus_coverage',{'missing':list(expected_bonus-actual_bonus),'extra':list(actual_bonus-expected_bonus)})
closed={r for r,g in groups.items() if not sum(lotqty[lid] for lid in g['lot_ids'])};opened=set(groups)-closed
check(len({x['position_id'] for x in b['closed_trades']})==len(b['closed_trades']),'unique_exported_closed_positions');check(len({x['position_id'] for x in b['open_positions']})==len(b['open_positions']),'unique_exported_open_positions')
check(closed=={x['position_id'] for x in b['closed_trades']},'closed_group_membership_exact');check(opened=={x['position_id'] for x in b['open_positions']},'open_group_membership_exact')
pnls={}
for r,g in groups.items():pnls[r]=g['sell_notional']-g['buy_notional']-g['fees']+g['cash_distributions']-g['dividend_tax']
for row in b['closed_trades']+b['open_positions']:
 r=row['position_id'];g=groups[r]
 for key in ['buy_notional','sell_notional','fees','cash_distributions','dividend_tax']:check(g[key]==D(row[key]),'position_'+key+'_exact',r)
 for key in ['bought_quantity','sold_quantity','bonus_quantity','open_date','code']:check(g[key]==row[key],'position_'+key+'_exact',r)
 for key in ['fill_ids','lot_ids','distribution_event_ids']:check(sorted(g[key])==sorted(row[key]),'position_'+key+'_exact',r)
 check(pnls[r]==D(row['net_pnl'] if r in closed else row['net_cash_flow']),'position_pnl_exact',r);check(sum(lotqty[lid] for lid in g['lot_ids'])==row['remaining_quantity'],'position_remaining_exact',r);check(not row['pending_registered_rights'],'no_pending_registered_rights',r)
 if r in closed:check(lastsold[r]==row['close_date'],'position_close_date_exact',r)
 else:check(lastsold.get(r)==row['last_sell_date'],'position_last_sell_date_exact',r)
problem_code='300125.XSHE';problem_trades=[f for f in b['trades'] if f['code']==problem_code];problem_snaps=[x['date'] for x in b['position_snapshots'] if x['positions'].get(problem_code,{}).get('quantity',0)];problem_lots=[lid for lid,code in lotcode.items() if code==problem_code];check(not problem_trades and not problem_snaps and not problem_lots,'300125_never_held_or_traded')
peak=D(meta['initial_cash']);mdd=D(0);peak_day='initial';mdd_dates=None
for row in b['daily']:
 eq=D(row['equity'])
 if eq>peak:peak=eq;peak_day=row['date']
 dd=(peak-eq)/peak
 if dd>mdd:mdd=dd;mdd_dates=[peak_day,row['date']]
finaleq=D(b['daily'][-1]['equity']);wins=sum(pnls[r]>0 for r in closed)
out={'method':'Standalone Decimal reconstruction from native fills and corporate allocations; raw daily native positions verify shares and values; no importer/run_results calls','input':str(P),'input_sha256':hashlib.sha256(raw).hexdigest(),'run_token':meta['run_token'],'checks':dict(nchecks),'issue_count':len(issues),'issues':issues,'floating_point_max_residual_yuan':{k:str(v) for k,v in residuals.items()},'native_vs_finance_terms_differences_preserved':native_differences,'facts':{'sessions':len(cal),'fills':len(b['trades']),'buy_roots':len(groups),'closed_positions':len(closed),'winning_positions':wins,'win_rate':str(D(wins)/len(closed)),'open_positions':len(opened),'gross_distributions':str(sum(g['cash_distributions'] for g in groups.values())),'dividend_tax':str(sum(g['dividend_tax'] for g in groups.values())),'net_distributions':str(sum(g['cash_distributions']-g['dividend_tax'] for g in groups.values())),'bonus_children':len(parent),'final_cash_rebuilt':str(cash),'final_cash_native':b['daily'][-1]['cash'],'final_equity_native':str(finaleq),'total_return':str(finaleq/D(meta['initial_cash'])-1),'max_drawdown':str(mdd),'max_drawdown_dates':mdd_dates,'300125_trade_count':len(problem_trades),'300125_held_days':len(problem_snaps)}}
args.output.parent.mkdir(parents=True, exist_ok=True)
args.output.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(out, ensure_ascii=False, indent=2))
raise SystemExit(1 if issues else 0)
