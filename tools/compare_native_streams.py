"""Compare actual native journals to a local run using the release grading rules."""
from collections import Counter, defaultdict
from decimal import Decimal as D
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'source'))
from lqw.parity_streams import position_quantities as positions


def records(path, live=False):
    with path.open('rb') as stream:
        for line in stream:
            if live and not line.endswith(b'\n'):
                break
            yield json.loads(line)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()



def compare(args, compare_curves, grade_of):
    native = args.native_prefix
    source_receipt = json.loads(args.native_checksums.read_bytes())
    sid_by_symbol = {}
    for sec in json.loads(args.security_meta.read_bytes())['securities']:
        symbol = sec['code'].replace('.SH','.XSHG').replace('.SZ','.XSHE').replace('.BJ','.XBSE')
        if symbol in sid_by_symbol:
            raise ValueError('重复证券身份 '+symbol)
        sid_by_symbol[symbol] = sec['security_id']
    paths = {kind:native.with_name(native.name+'_'+kind+ext) for kind,ext in
             [('daily','.jsonl'),('orders','.jsonl'),('trades','.jsonl'),('signal_trace','.jsonl'),('done','.json')]}
    for path in paths.values():
        entry = source_receipt[path.name]
        if digest(path) != entry['sha256'] or path.stat().st_size != entry['bytes']:
            raise ValueError('聚宽研究原件摘要不符 '+path.name)
    done = json.loads(paths['done'].read_bytes())
    if done['case'] != native.name:
        raise ValueError('完成回执与原件不符')
    run = args.local_run
    manifest_path = run/'run_manifest.json'
    manifest = json.loads(manifest_path.read_bytes()) if manifest_path.exists() else None
    if not manifest and not args.quick:
        raise ValueError('本地完整运行回执尚未生成')
    local = {k:run/(name+'-run.jsonl') for k,name in [('daily','daily'),('decisions','decisions'),('orders','execution-outcomes'),('trades','trades')]}
    if manifest:
        for kind,path in local.items():
            item = manifest['files'][{'orders':'execution_outcomes'}.get(kind,kind)]
            if item['path'] != path.name or digest(path) != item['sha256']:
                raise ValueError('本地原件摘要不符 '+path.name)
    native_days = list(records(paths['daily']))
    cal = [r['date'] for r in native_days]
    expected = [d for d in json.loads(args.security_meta.read_bytes())['calendar'] if args.compare_start<=d<=args.compare_end]
    if cal != expected or cal[-1] != done['last'] or sorted(set(cal)) != cal:
        raise ValueError('聚宽日历缺失、重复或乱序')
    local_days = list(records(local['daily'], live=not manifest))
    dates = [r['date'] for r in local_days]
    if not dates or dates != (cal[:len(dates)] if args.quick else cal):
        raise ValueError('本地日历缺失、重复、乱序或尚无完整日记录')
    def curve(rows):
        return [dict(date=r['date'],equity=D(r['equity']),cash=D(r['cash']),holdings=D(r['holdings_value'])) for r in rows]
    metrics = compare_curves(curve(local_days),curve(native_days[:len(dates)]),args.initial_cash,
                             rel_denominator='new',terminal_sign='base_minus_new')
    metrics['scope'] = 'prefix' if args.quick else 'full'
    eligible = set(dates)
    differences = {}
    def count(name, key, left, right):
        rec = differences.setdefault(name,{'compared':0,'different':0,'first_difference':None})
        rec['compared'] += 1
        if left != right:
            rec['different'] += 1
            if rec['first_difference'] is None:
                rec['first_difference'] = dict(key=key,local=left,joinquant=right)
    for left,right in zip(local_days,native_days):
        count('closing_quantities',left['date'],positions(left),
              {sid_by_symbol[s]:int(p['quantity']) for s,p in right['positions'].items() if int(p['quantity'])})
    jq_signals = {}
    for row in records(paths['signal_trace']):
        if row['date'] not in eligible:
            continue
        if row['date'] in jq_signals:
            raise ValueError('聚宽重复信号日 '+row['date'])
        jq_signals[row['date']] = row
    signals = {}
    for row in records(local['decisions'],live=not manifest):
        if row['date'] not in eligible: continue
        ev = row['evaluation']
        state = ev['state']['entry_by_version'].get(ev['strategy_version'],{})
        if state.get('rebalance'):
            if row['date'] in signals:
                raise ValueError('本地重复信号日 '+row['date'])
            signals[row['date']] = state
    for d in sorted(jq_signals.keys() | signals.keys()):
        l,r = signals.get(d,{}),jq_signals.get(d,{})
        count('signal_selection_ranked',d,l.get('selected'),r.get('security_ids'))
        def scored(values):
            return [(sid,str(D(str(score)).quantize(D('0.0000000001')))) for score,sid in values]
        count('signal_scores_1e_10',d,scored(l.get('scores',[])),scored(r.get('scores',[])))
        count('signal_rejections',d,l.get('rejected'),r.get('rejected'))
    native_orders = [r for r in records(paths['orders']) if r['date'] in eligible]
    sides = {(r['date'],str(r['order_id'])):('buy' if r['is_buy'] else 'sell') for r in native_orders if r.get('order_id') is not None}
    left_orders,right_orders = defaultdict(list),defaultdict(list)
    for row in records(local['orders'],live=not manifest):
        if row['date'] not in eligible: continue
        for item in row['outcomes']:
            left_orders[(row['date'],item['security_id'])].append(item)
    for item in native_orders:
        right_orders[(item['date'],sid_by_symbol[item['code']])].append(item)
    for key in sorted(left_orders.keys()|right_orders.keys()):
        l,r=left_orders[key],right_orders[key]
        def targets(items):
            return sorted(str(D(str(i['target_value'])).quantize(D('0.01'))) for i in items if i.get('target_value') is not None)
        count('target_order_values_cent',key,targets(l),targets(r))
        def fills(items):
            return sum(int(i.get('filled') or 0) for i in items)
        count('order_filled_quantity',key,fills(l),fills(r))
        count('target_call_count',key,len(l),len(r))
        # A native target call returning None supplies no order side or amount.
        left_requests=sorted((i['side'],int(i['requested'])) for i in l if i.get('requested') is not None)
        right_requests=sorted(('buy' if i['is_buy'] else 'sell',int(i['amount'])) for i in r if i.get('amount') is not None)
        count('order_side_and_observed_requested_quantity',key,left_requests,right_requests)
        def local_outcomes(items):
            return sorted((i.get('status'),int(i.get('filled') or 0)) for i in items)
        def native_outcomes(items):
            outcomes=[]
            for i in items:
                filled=i.get('filled')
                if i.get('order_id') is None: status='no_order_returned'
                elif filled == i['amount'] and filled: status='filled'
                elif filled: status='partial'
                elif i.get('status')=='canceled': status='rejected'
                else: status='unknown'
                outcomes.append((status,int(filled or 0)))
            return sorted(outcomes)
        count('order_status_and_filled_quantity',key,local_outcomes(l),native_outcomes(r))
    def trade_tickets(rows, native_feed):
        tickets = defaultdict(list)
        order_totals = defaultdict(Counter)
        seen = set()
        for item in rows:
            day = item['date']
            if day not in eligible:
                continue
            ticket_id = (day,item['trade_id' if native_feed else 'fill_id'])
            if ticket_id in seen:
                raise ValueError(f'重复的逐笔成交编号 {ticket_id}')
            seen.add(ticket_id)
            order = str(item['order_id'])
            if native_feed:
                key = (day,sid_by_symbol[item['code']],sides[(day,order)],D(item['price']))
            else:
                key = (day,item['security_id'],item['side'],D(item['fill_price']))
            quantity = int(item['quantity'])
            if quantity <= 0:
                raise ValueError(f'成交股数须为正 {ticket_id}')
            tickets[key].append(quantity)
            order_totals[key][order] += quantity
        return tickets, order_totals

    left_fills,left_parent = trade_tickets(records(local['trades'],live=not manifest),False)
    right_fills,right_parent = trade_tickets(records(paths['trades']),True)
    for key in sorted(left_fills.keys() | right_fills.keys()):
        left,right = left_fills[key],right_fills[key]
        count('trade_quantity_by_day_security_side_price',key,sum(left),sum(right))
        count('individual_fill_quantities',key,sorted(left),sorted(right))
        # A local fill can be allocated to several inventory lots under one order.
        count('fill_quantities_by_parent_order_at_price',key,
              sorted(left_parent[key].values()),sorted(right_parent[key].values()))
    formal = bool(manifest and 'preflight' in manifest['files'])
    if formal:
        item=manifest['files']['preflight']; pf=run/item['path']
        formal=(digest(pf)==item['sha256'] and json.loads(pf.read_bytes()).get('passed') is True)
    grade = grade_of(D(metrics['max_daily_rel_pct']),D(metrics['terminal_pp']),False) if not args.quick else None
    return {'case':native.name,'native_calendar_days':len(cal),'local_compared_days':len(dates),
            'first':dates[0],'last':dates[-1],'numeric_grade':grade,'formal_preflight_passed':formal,
            'series':metrics,'structural_comparison':differences,
            'native_source':{p.name:source_receipt[p.name] for p in paths.values()},
            'local_manifest_sha256':digest(manifest_path) if manifest else None}
