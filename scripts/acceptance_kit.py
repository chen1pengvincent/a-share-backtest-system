"""Offline A/B/C/D acceptance from exported evidence, with no production imports.

Input: a frozen manifest listing every strategy/capital case, expected dates,
local exported journals and independent reference results. Missing cases remain
in the denominator. This command never runs strategies or downloads market data.
"""
import argparse
from collections import Counter, defaultdict
from decimal import Decimal as D, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path

ZERO=D(0); CENT=D('0.01')
THRESHOLDS={'A':(D('.05'),D('.05')), 'B':(D('.3'),D('.2'))}

def read_json(path):return json.loads(Path(path).read_text())
def read_lines(path):return [json.loads(s) for s in Path(path).read_text().splitlines() if s.strip()]
def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def save(path,value):
    Path(path).parent.mkdir(parents=True,exist_ok=True)
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n')

def audit_records(daily,trades,corporate,config):
    """Rebuild cash, quantities, receivables and NAV from individual movements."""
    cash=D(config['initial_cash']);qty=defaultdict(int);receivables=ZERO
    by_day=defaultdict(list);events=defaultdict(list);orders=defaultdict(list)
    errors=[];checks=Counter();states=[];minimum_cash=cash
    def equal(day,field,actual,expected,tolerance=ZERO):
        checks[field]+=1
        if actual is None or abs(D(str(actual))-D(str(expected)))>tolerance:
            errors.append(dict(date=day,field=field,actual=str(actual),independent=str(expected)))
    for i,t in enumerate(trades,1):
        by_day[t['date']].append((i,t));orders[(t['date'],t['order_id'])].append(t)
    for e in corporate:events[e['date']].append(e)
    for row in daily:
        day=row['date']
        for e in events[day]:
            supported={'date','cash','bonus','paid','order_adjustments','delisting_settlements','deferred_sells','liquidity_caps'}
            unknown=[k for k in e if k not in supported and e[k]]
            if unknown:errors.append(dict(date=day,field='unsupported_corporate_type',keys=unknown))
            for v in e.get('cash',[]):
                receivables+=D(v['amount'])
                equal(day,'dividend_gross',v['gross'],D(v['cash_gross_per_share'])*v['quantity'],CENT)
                equal(day,'dividend_net',v['amount'],D(v['gross'])-D(v['tax']),CENT)
            for v in e.get('paid',[]):cash+=D(v['amount']);receivables-=D(v['amount'])
            for v in e.get('bonus',[]):
                qty[v['security_id']]+=int(v['shares'])
                equal(day,'bonus_allocations',v['shares'],sum(t['quantity'] for t in v['created_lots']))
            for v in e.get('delisting_settlements',[]):
                cash+=D(v['amount'])-D(v['fees']);qty[v['security_id']]-=int(v['quantity'])
                equal(day,'delisting_arithmetic',v['amount'],D(v['price'])*v['quantity'])
        for line,t in by_day[day]:
            quantity=int(t['quantity']);notional=D(t['fill_price'])*quantity
            if t['side'] not in ('buy','sell') or quantity<=0:errors.append(dict(date=day,field='invalid_trade',line=line))
            equal(day,'trade_notional',t['notional'],notional)
            fee=sum((D(v) for v in t['fees'].values()),ZERO)
            cash+=-notional-fee if t['side']=='buy' else notional-fee
            qty[t['security_id']]+=quantity*(1 if t['side']=='buy' else -1)
            minimum_cash=min(minimum_cash,cash);checks['nonnegative_cash_after_fill']+=1
            if cash<0:errors.append(dict(date=day,field='negative_cash',line=line,cash=str(cash)))
        holdings=ZERO
        for sid,quantity in qty.items():
            if quantity<0:errors.append(dict(date=day,field='negative_position',security_id=sid))
            if not quantity:continue
            mark=row.get('valuation_prices',{}).get(sid)
            if not mark:errors.append(dict(date=day,field='missing_mark',security_id=sid));continue
            holdings+=quantity*D(mark['price'])
        equal(day,'cash',row['cash'],cash)
        equal(day,'receivables',row['receivables'],receivables)
        equal(day,'holdings_value',row['holdings_value'],holdings)
        equal(day,'unsupported_conversion_claims',row['conversion_claims_value'],ZERO)
        equal(day,'equity',row['equity'],cash+receivables+holdings)
        states.append(dict(date=day,cash=str(cash),positions={k:v for k,v in qty.items() if v},equity=str(cash+receivables+holdings)))
    # Per-order fees are checked after aggregating acquisition-lot allocations.
    fee_checks=Counter()
    for (day,oid),group in orders.items():
        first=group[0];quantity=sum(int(t['quantity']) for t in group)
        value=sum((D(t['notional']) for t in group),ZERO)
        fees={k:sum((D(t['fees'][k]) for t in group),ZERO) for k in first['fees']}
        expected=max(D(config['execution']['minimum_commission']),value*D(config['execution']['commission_rate'])).quantize(CENT,rounding=ROUND_HALF_UP)
        equal(day,'order_commission',fees['commission'],expected)
        tax=(value*D(config['stamp_tax_sell']) if first['side']=='sell' else ZERO).quantize(CENT,rounding=ROUND_HALF_UP)
        equal(day,'order_stamp_tax',fees['stamp_tax'],tax)
        if D(config['transfer_fee'])==0:equal(day,'order_transfer_fee',fees['transfer_fee'],ZERO)
        if first['side']=='buy':equal(day,'buy_board_lot_remainder',quantity%100,0)
        fee_checks['minimum_commission_orders']+=expected==D(config['execution']['minimum_commission'])
        fee_checks['odd_lot_sell_orders']+=first['side']=='sell' and quantity%100!=0
        fee_checks['orders']+=1
    return dict(passed=not errors,checks=dict(checks),errors=errors,account_days=len(daily),trades=len(trades),
                minimum_cash=str(minimum_cash),lot_fee_coverage=dict(fee_checks),
                scope='Exported journal arithmetic only. Source truth and corporate terms require separate evidence.'),states

def audit_directory(path):
    daily=read_lines(path/'daily-run.jsonl');trades=read_lines(path/'trades-run.jsonl')
    config=read_json(path/'execution-config-run.json')
    if (path/'corporate-run.jsonl').exists():corp=read_lines(path/'corporate-run.jsonl')
    elif (path/'summary-run.json').exists():corp=read_json(path/'summary-run.json')['corporate_events']
    else:raise ValueError('Corporate journal missing; no zero-event assumption allowed')
    audit,states=audit_records(daily,trades,corp,config)
    return daily,trades,corp,config,audit,states

def numeric_grade(terminal_pp,max_daily_pct):
    for grade,(terminal,daily) in THRESHOLDS.items():
        if abs(D(terminal_pp))<=terminal and abs(D(max_daily_pct))<=daily:return grade
    return None

def contract_errors(config,strategy,case,registered):
    """Check the actual run against the predeclared comparison convention."""
    errors=[];execution=registered['execution']
    for key in ('commission_rate','minimum_commission','slippage_bps'):
        if D(config['execution'][key])!=D(execution[key]):errors.append('EXECUTION_CONTRACT_MISMATCH:'+key)
    for key in ('stamp_tax_sell','transfer_fee'):
        if D(config[key])!=D(execution[key]):errors.append('EXECUTION_CONTRACT_MISMATCH:'+key)
    expected=dict(cash_policy=execution['cash_policy'],quantity_mode=execution['quantity'].split(';')[0],
        fractional_shares=execution['fractional_shares'].split(' ')[0],delisting_policy=execution['delisting'].split(' ')[0],
        signal_time='session_close',execution_time='next_session_open',corporate_profile='joinquant_fixed20',rebalance_at_open=True)
    for key,value in expected.items():
        actual=config['execution'].get(key) if key=='cash_policy' else config.get(key)
        if actual!=value:errors.append('EXECUTION_CONTRACT_MISMATCH:'+key)
    declared=next(c for c in registered['cases'] if c['id']==case['id'])
    parameters=strategy.get('parameters',{})
    if parameters.get('case')!=declared:errors.append('STRATEGY_PARAMETERS_CHANGED')
    if parameters.get('signal_start')!=registered['period']['start'] or parameters.get('last_signal')!=registered['period']['last_signal']:
        errors.append('SIGNAL_PERIOD_CHANGED')
    if strategy.get('universe',{}).get('include_codes')!=registered['universe']['codes']:errors.append('STRATEGY_UNIVERSE_CHANGED')
    if hashlib.sha256(strategy.get('source','').encode()).hexdigest()!=case.get('source_sha256'):errors.append('STRATEGY_SOURCE_CHANGED')
    return errors

def overdraft_proofs(native):
    """A filled buy with negative cash violates the registered no-borrow rule.

    This proves a semantic mismatch, NOT a lower bound on full-period NAV error.
    """
    groups=defaultdict(list)
    for i,t in enumerate(native.get('trades',[])):
        groups[(t['date'],str(t['order_id']))].append((i,t))
    proofs=[]
    for i,o in enumerate(native.get('orders',[])):
        if not o.get('order_id') or not o.get('filled') or o.get('is_buy') is not True:continue
        before,after=D(o['cash_before']),D(o['cash_after'])
        rows=groups[(o['date'],str(o['order_id']))]
        # Sub-cent binary float noise is not economic evidence for a C verdict.
        if after>=-CENT or after>=before or not rows:continue
        amount=sum(int(t['quantity']) for _,t in rows)
        notional=sum((D(t['price'])*int(t['quantity']) for _,t in rows),ZERO)
        fees=before-after-notional
        if amount!=int(o['filled']) or fees<0:continue
        proofs.append(dict(kind='native_filled_buy_overdraft',date=o['date'],code=o['code'],quantity=amount,
            cash_before=str(before),notional=str(notional),fees=str(fees),cash_after=str(after),
            equation='cash_before - notional - fees = cash_after < 0',
            order_pointer='/orders/'+str(i),trade_pointers=['/trades/'+str(n) for n,_ in rows],
            global_B_unreachability_proved=False,scope='This filled order cannot be copied by a non-borrowing cash account.'))
    return proofs

def compare_curves(local,native,cash):
    diffs=[]
    for l,n in zip(local,native):
        if l['date']!=n['date']:raise ValueError('Date mismatch')
        if D(n['equity'])<=0:raise ValueError('Nonpositive reference equity')
        gap=D(l['equity'])-D(n['equity'])
        diffs.append(dict(date=l['date'],local_equity=l['equity'],native_equity=n['equity'],
            difference_yuan=str(gap),difference_relative_pct=str(gap/D(n['equity'])*100)))
    maxrow=max(diffs,key=lambda r:abs(D(r['difference_relative_pct'])))
    metrics=dict(terminal_pp=str(D(diffs[-1]['difference_yuan'])/D(str(cash))*100),
        max_daily_relative_pct=str(abs(D(maxrow['difference_relative_pct']))),max_daily=maxrow)
    segments=[]
    for start,end in [('2012-01-04','2018-12-31'),('2019-01-01','2026-10-08')]:
        rows=[r for r in diffs if start<=r['date']<=end]
        if not rows:continue
        segments.append(dict(start=rows[0]['date'],end=rows[-1]['date'],days=len(rows),
            max_daily_relative_pct=str(max(abs(D(r['difference_relative_pct'])) for r in rows)),
            end_gap_pp_of_original_capital=str(D(rows[-1]['difference_yuan'])/D(str(cash))*100),
            prospective_holdout=False))
    metrics['segments']=segments
    return metrics,diffs

def evaluate_case(case,root,expected_dates,registered=None):
    result=dict(case=case['id'],initial_cash=case['initial_cash'],grade='D',reasons=[],evidence={},metrics=None,semantic_proofs=[])
    root=Path(root);path=root/case['local'];local=[]
    for name in ('daily-run.jsonl','trades-run.jsonl','corporate-run.jsonl','execution-config-run.json','receipt.json','run_failure.json'):
        if (path/name).is_file():result['evidence'][name]=dict(path=str((path/name).relative_to(root)),sha256=sha(path/name))
    try:
        local,trades,corp,config,audit,states=audit_directory(path);result['accounting']=audit
        if not audit['passed']:result['reasons'].append('LOCAL_ACCOUNTING_FAILED')
        if D(config['initial_cash'])!=D(str(case['initial_cash'])):result['reasons'].append('INITIAL_CASH_MISMATCH')
        if [r['date'] for r in local]!=expected_dates:result['reasons'].append('LOCAL_INCOMPLETE_DATE_COVERAGE')
        if not trades:result['reasons'].append('NO_TRADES_NO_NUMERICAL_ACCEPTANCE')
        if (path/'run_failure.json').exists():result['reasons'].append('LOCAL_RUN_FAILED')
        if registered is not None:
            result['reasons'].extend(contract_errors(config,read_json(path/'resolved-strategy-run.json'),case,registered))
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError) as e:
        result['reasons'].append('LOCAL_EVIDENCE_UNAVAILABLE: '+str(e))
    if case.get('protocol_violation'):
        result['reasons'].append('PROTOCOL_VIOLATION: '+case['protocol_violation'])
    if 'pb_financial' in case.get('input_fields',[]):
        data_meta=read_json(root/case['data_path']/'meta.json')
        if data_meta.get('financial_valuation',{}).get('blank_other_equity')=='zero_with_flag':
            result['reasons'].append('LEGACY_PB_ZERO_FILL_POLICY_INADMISSIBLE')
    native_path=root/case['native'] if case.get('native') else None
    if not native_path or not native_path.is_file():result['reasons'].append('NATIVE_REFERENCE_MISSING');return result,None
    try:
        native=read_json(native_path)
        result['evidence']['native']=dict(path=str(native_path.relative_to(root)),sha256=sha(native_path))
        if [r['date'] for r in native['daily']]!=expected_dates or not native.get('run_complete'):
            result['reasons'].append('NATIVE_INCOMPLETE_DATE_COVERAGE')
        if D(str(native['metadata']['initial_cash']))!=D(str(case['initial_cash'])):result['reasons'].append('NATIVE_INITIAL_CASH_MISMATCH')
        if case.get('native_run_token')!=native['metadata'].get('run_token'):result['reasons'].append('NATIVE_SOURCE_TOKEN_MISMATCH')
        result['semantic_proofs']=overdraft_proofs(native)
        result['c_admission']='INADMISSIBLE_LOCAL_OR_REFERENCE_FAILURE' if result['reasons'] else 'ELIGIBLE_FOR_REVIEW'
        if result['reasons']:
            # A visible prefix is a diagnostic, never a replacement denominator.
            nd={r['date']:r for r in native['daily']}
            common=[r for r in local if r['date'] in nd]
            if common:
                partial,_=compare_curves(common,[nd[r['date']] for r in common],case['initial_cash'])
                partial.update(full_period=False,observed_days=len(common),end=common[-1]['date'])
                result['partial_metrics']=partial
            return result,None
        metrics,diffs=compare_curves(local,native['daily'],case['initial_cash']);result['metrics']=metrics
        grade=numeric_grade(metrics['terminal_pp'],metrics['max_daily_relative_pct'])
        if grade:result['grade']=grade
        elif result['semantic_proofs']:
            result['grade']='C';result['reasons'].append('VERIFIED_REFERENCE_OVERDRAFT_SEMANTICS')
        else:result['reasons'].append('NUMERIC_GAP_WITHOUT_ADMISSIBLE_C_PROOF')
        return result,diffs
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError) as e:
        result['reasons'].append('NATIVE_EVIDENCE_INVALID: '+str(e));return result,None

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--manifest',type=Path,required=True);p.add_argument('--out',type=Path,required=True)
    a=p.parse_args();manifest=read_json(a.manifest);root=(a.manifest.parent/manifest['root']).resolve()
    if a.out.exists():raise FileExistsError('Use a new output directory')
    prereg=root/manifest['preregistration']['path']
    if sha(prereg)!=manifest['preregistration']['sha256']:raise ValueError('Frozen registration changed')
    registered=read_json(prereg)
    if sha(root/registered['data']['path']/'manifest.json')!=registered['data']['manifest_sha256']:
        raise ValueError('Frozen data manifest changed')
    if registered['threshold']!={'A':{'terminal_abs_pp':'0.05','max_daily_relative_pct':'0.05'},'B':{'terminal_abs_pp':'0.3','max_daily_relative_pct':'0.2'}}:
        raise ValueError('Unexpected thresholds')
    expected={(c['id'],n) for c in registered['cases'] for n in registered['capital_yuan']}
    if {(c['id'],c['initial_cash']) for c in manifest['cases']}!=expected or len(manifest['cases'])!=len(expected):
        raise ValueError('Case denominator changed or duplicated')
    calendar=read_json(root/manifest['calendar'])['calendar']
    dates=[d for d in calendar if registered['period']['start']<=d<=registered['period']['end']]
    if len(dates)!=registered['period']['expected_sessions']:raise ValueError('Calendar coverage mismatch')
    a.out.mkdir(parents=True);results=[]
    for case in manifest['cases']:
        result,diffs=evaluate_case(case,root,dates,registered);results.append(result)
        if diffs:
            path=a.out/'daily-differences'/(case['id']+'-'+str(case['initial_cash'])+'.jsonl');path.parent.mkdir(exist_ok=True)
            path.write_text(''.join(json.dumps(r,ensure_ascii=False)+'\n' for r in diffs))
    counts=Counter(r['grade'] for r in results);worst={}
    for r in results:
        prior=worst.get(r['case'],'A');worst[r['case']]=max(prior,r['grade'])
    summary=dict(status='PASS' if not counts['D'] else 'FAIL',capital_cases=len(results),strategies=len(worst),
        grades={g:counts[g] for g in 'ABCD'},D_capital_cases=counts['D'],D_strategies=sum(v=='D' for v in worst.values()),
        AB_capital_coverage=(counts['A']+counts['B'])/len(results),AB_strategy_coverage=sum(g in 'AB' for g in worst.values())/len(worst),
        strategy_worst_grades=worst,full_period_max_daily_residual_pct=max((D(r['metrics']['max_daily_relative_pct']) for r in results if r['metrics']),default=None),
        missing_residuals_are_unknown_not_zero=True,manifest_sha256=sha(a.manifest),tool_sha256=sha(__file__))
    if summary['full_period_max_daily_residual_pct'] is not None:summary['full_period_max_daily_residual_pct']=str(summary['full_period_max_daily_residual_pct'])
    save(a.out/'results.json',results);save(a.out/'summary.json',summary)
    print(json.dumps(summary,ensure_ascii=False))
    return 0 if summary['status']=='PASS' else 2

if __name__=='__main__':raise SystemExit(main())
