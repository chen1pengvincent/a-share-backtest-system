"""Independent replay of saved daily results; does not import the trading engine.

Verifies the declared simulation, not broker receipts or auction fill certainty.
All cash comparisons are exact cents, and missing numeric values are errors.
"""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP, ROUND_HALF_EVEN, ROUND_CEILING, ROUND_FLOOR
import hashlib
import json
from pathlib import Path


def number(value):
    if value is None or isinstance(value, bool):
        raise ValueError("核账数值缺失")
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("核账数值不是有限值")
    return result


def cents(value):
    return number(value).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def source_market(data, meta, securities, calendar):
    """Read raw prices directly, independently of the engine and saved marks."""
    import numpy as np
    ordinal = {row['security_id']: i for i, row in enumerate(meta['securities'])}
    reverse = {ordinal[sid]: sid for sid in securities}
    dates = meta['calendar']
    first, last = dates.index(calendar[0]), dates.index(calendar[-1])
    result = defaultdict(dict)
    with np.load(data / 'bars.npz', allow_pickle=False) as arrays:
        sids, days = arrays['sid'], arrays['date']
        rows = np.flatnonzero(np.isin(sids, list(reverse)) & (days >= first) & (days <= last))
        opening, close, suspended = arrays['open'], arrays['close'], arrays['suspended']
        for row in rows:
            result[dates[int(days[row])]][reverse[int(sids[row])]] = {
                'open': number(int(opening[row])).scaleb(-4),
                'close': number(int(close[row])).scaleb(-4), 'suspended': int(suspended[row])}
    return result


def verify(run, data):
    run, data = Path(run), Path(data)
    manifest = json.loads((run / 'run_manifest.json').read_text())
    errors, counts = defaultdict(list), defaultdict(int)

    def check(kind, condition, detail):
        counts[kind] += 1
        if not condition:
            errors[kind].append(detail)

    def read(key):
        entry = manifest['files'][key]
        path = (run / entry['path']).resolve()
        if not path.is_relative_to(run.resolve()):
            raise ValueError('结果路径超出本次运行目录')
        check('artifact_hashes', file_hash(path) == entry['sha256'], entry['path'])
        if key not in {'daily', 'trades', 'final_account', 'execution_config', 'summary', 'corporate_events', 'data_inventory', 'preflight', 'closed_trades', 'open_positions'}:
            return None
        return ([json.loads(line) for line in path.read_text().splitlines() if line.strip()]
                if path.suffix == '.jsonl' else json.loads(path.read_text()))

    payloads = {key: read(key) for key in manifest['files']}
    daily, trades = payloads['daily'], payloads['trades']
    final, config, summary = payloads['final_account'], payloads['execution_config'], payloads['summary']
    corporate = payloads['corporate_events']
    check('complete_calendar', [row['date'] for row in daily] == manifest['calendar'] and bool(daily)
          and summary['run_complete'] is True, '交易日不完整')
    # Bind the original inputs too, so a valid result hash alone is insufficient.
    for item in payloads['data_inventory']:
        check('input_hashes', file_hash(data / item['path']) == item['sha256'], item['path'])
    preflight = payloads.get('preflight')
    check('formal_preflight', bool(preflight and preflight['passed'] is True and preflight['status'] == 'VERIFIED'),
          '缺少通过的数据预检')
    meta = json.loads((data / 'meta.json').read_text())
    terms = json.loads((data / 'corporate.json').read_text())
    events = {event['event_id']: event for event in terms['distributions'] + terms.get('share_transfers', [])}
    check('corporate_event_identity', len(events) == len(terms['distributions']) + len(terms.get('share_transfers', [])),
          '公司行动身份重复')
    rules = {entry['rule']['identity']: entry['rule'] for entry in meta.get('historical_rule_catalog', {}).get('entries', [])}
    rules.update({rule['identity']: rule for rule in meta['rules']})
    from .daily_exchange_verification import ExchangeLedger
    exchanges = ExchangeLedger(terms.get('share_exchanges', []), check)
    traded_ids = {row['security_id'] for row in trades}
    successors = {e['target_security_id'] for e in exchanges.events.values()}
    source = source_market(data, meta, traded_ids | successors, manifest['calendar'])
    ticks = {number(rule['price_tick']) for rule in rules.values()}
    last_prices = {}
    by_day, actions = defaultdict(list), defaultdict(list)
    for trade in trades:
        by_day[trade['date']].append(trade)
    for action in corporate:
        actions[action['date']].append(action)
    records_by_day, ex_by_day, events_by_sid = defaultdict(list), defaultdict(list), defaultdict(list)
    for event in events.values():
        if event.get('kind') != 'share_transfer':
            events_by_sid[event['security_id']].append(event)
        records_by_day[event['record_date']].append(event)
        ex_by_day[event['entitlement_date'] if event.get('kind') == 'share_transfer' else event['ex_date']].append(event)
    dates = set(manifest['calendar'])
    check('complete_calendar', set(by_day) <= dates and set(actions) <= dates, '存在区间外成交或公司行动')
    cash = number(manifest['initial_cash'])
    lots, registrations, receivables, seen, distributed = {}, {}, {}, set(), set()
    cash_profile = config['dividend_tax']
    if cash_profile not in {'none', 'jq'}:
        raise ValueError('独立核账尚不支持该分红税口径')
    for row in daily:
        day = row['date']
        for event in ex_by_day[day]:
            held = registrations.get(event['event_id'], {})
            if held:
                components = ([('bonus', 'shares_per_old_share')] if event.get('kind') == 'share_transfer'
                              else [('cash', 'cash_gross_per_share'), ('bonus', 'bonus_ratio')])
                for kind, field in components:
                    if number(event[field]) > 0:
                        occurrences = sum(item['event_id'] == event['event_id'] for action in actions[day] for item in action.get(kind, []))
                        check('corporate_entitlements', occurrences == 1, event['event_id'] + ':' + kind)
        exchanges.apply(day, lots, actions[day], close=False)
        for action in actions[day]:
            for item in action.get('delisting_settlements', []):
                sid, lot_id = item['security_id'], item['lot_id']
                security = next(s for s in meta['securities'] if s['security_id'] == sid)
                settlement_day = next((d for d in manifest['calendar'] if d >= security['delist_date']), None)
                price_day, price = last_prices.get(sid, (None, None))
                lot = lots.get(lot_id, {})
                preserves_conversion = not any(e['security_id'] == sid and e['share_listing_date'] >= security['delist_date']
                                               for e in exchanges.events.values())
                check('delisting_settlement', preserves_conversion and config.get('delisting_policy') == 'last_close_cash'
                      and item['policy'] == 'last_close_cash' and item['evidence_kind'] == 'simulation_assumption'
                      and settlement_day == day and price_day == item['price_date']
                      and price == number(item['price']) and lot.get('quantity') == item['quantity']
                      and item['quantity'] > 0 and number(item['fees']) == 0
                      and cents(price * item['quantity']) == number(item['amount']), lot_id)
                cash += number(item['amount'])
                lots[lot_id]['quantity'] = 0
            for item in action.get('bonus', []):
                event = events[item['event_id']]
                transfer = event.get('kind') == 'share_transfer'
                ratio = number(event['shares_per_old_share'] if transfer else event['bonus_ratio'])
                entitlement = event['entitlement_date'] if transfer else event['ex_date']
                check('corporate_share_dates', day == entitlement, item['event_id'])
                held = registrations.get(item['event_id'], {})
                created = item['created_lots']
                check('corporate_shares', sum(x['quantity'] for x in created) == item['shares'], item['event_id'])
                allocation = item.get('account_fractional_allocation')
                expected_by_parent = {key: number(v['quantity']) * ratio for key, v in held.items()}
                if allocation and 'simulation:account-nearest-largest-remainder-v1' in allocation.get('source_refs', []):
                    raw = {key: number(v['quantity']) * ratio for key, v in held.items()}
                    expected_total = int(sum(raw.values()).to_integral_value(rounding=ROUND_HALF_UP))
                    allocated = allocation['lot_allocations']
                    floors = {key: int(value.to_integral_value(rounding=ROUND_FLOOR)) for key, value in raw.items()}
                    winners = sorted(raw, key=lambda key: (-(raw[key] - floors[key]), key))[:expected_total - sum(floors.values())]
                    check('fractional_account_allocation', config.get('fractional_shares') == 'account_nearest'
                          and set(allocated) == set(raw) and sum(allocated.values()) == expected_total
                          and all(allocated[key] == floors[key] + (key in winners) for key in raw)
                          and item['shares'] == expected_total, item['event_id'])
                elif allocation:
                    check('fractional_account_allocation', allocation == event.get('fractional_allocation'), item['event_id'])
                if allocation:
                    expected_by_parent = {key: number(value) for key, value in allocation['lot_allocations'].items()}
                expected_parents = {key for key, quantity in expected_by_parent.items() if quantity > 0}
                actual_parents = [part['parent_lot_id'] for part in created]
                check('corporate_share_completeness', len(actual_parents) == len(set(actual_parents))
                      and set(actual_parents) == expected_parents
                      and sum(expected_by_parent.values(), Decimal(0)) == item['shares'], item['event_id'])
                for new in created:
                    parent = held[new['parent_lot_id']]
                    expected = number(parent['quantity']) * ratio
                    allocation = item.get('account_fractional_allocation')
                    if allocation:
                        expected = number(allocation['lot_allocations'][new['parent_lot_id']])
                    check('corporate_shares', expected == new['quantity'] and new['lot_id'] not in lots,
                          new['lot_id'])
                    available = (event['share_available_date'] if transfer else
                                 event['ex_date'] if cash_profile == 'jq' else event['share_available_date'])
                    check('share_availability', item['sellable_date'] == available, new['lot_id'])
                    lots[new['lot_id']] = dict(parent, quantity=new['quantity'], sellable_date=available)
            for item in action.get('cash', []):
                identity = item['event_id']
                event = events[identity]
                held = registrations.get(identity, {})
                quantity = sum(x['quantity'] for x in held.values())
                gross = cents(number(event['cash_gross_per_share']) * quantity)
                tax = cents(number(event['cash_gross_per_share']) * quantity * (Decimal('.2') if cash_profile == 'jq' else 0))
                check('corporate_cash', identity not in distributed and quantity == item['quantity']
                      and gross == number(item['gross']) and tax == number(item['tax'])
                      and gross - tax == number(item['amount']), identity)
                distributed.add(identity)
                receivables[identity] = gross - tax
            for item in action.get('paid', []):
                identity = item['event_id']
                due = events[identity]['ex_date' if cash_profile == 'jq' else 'pay_date']
                expected_day = next((d for d in manifest['calendar'] if d >= due), None)
                amount = number(item['amount'])
                check('corporate_payment', receivables.get(identity) == amount and expected_day == day
                      and item['scheduled_pay_date'] == due, identity)
                cash += amount
                receivables[identity] = Decimal(0)
        for trade in by_day[day]:
            identity, lot_id, side = trade['fill_id'], trade['lot_id'], trade['side']
            quantity, price, notional = trade['quantity'], number(trade['fill_price']), number(trade['notional'])
            check('trade_notional', type(quantity) is int and quantity > 0 and cents(price * quantity) == notional
                  and identity not in seen, identity)
            seen.add(identity)
            rule = dict(rules[trade['execution_rule']['identity']])
            raw = source[day].get(trade['security_id'])
            tick = number(rule['price_tick'])
            slip = number(config['execution']['slippage_bps']) / 10000
            rounding = (ROUND_HALF_EVEN if config['execution'].get('price_rounding') == 'nearest'
                        else ROUND_CEILING if side == 'buy' else ROUND_FLOOR)
            expected_price = ((raw['open'] * (1 + slip if side == 'buy' else 1 - slip) / tick)
                              .quantize(Decimal(1), rounding=rounding) * tick) if raw else None
            check('source_fill_prices', raw is not None and raw['suspended'] == 0 and raw['open'] > 0
                  and number(trade['open_price']) == raw['open'] and price == expected_price, identity)
            if config['cost_profile'] in {'joinquant_fixed', 'zero'}:
                rule.update(stamp_tax_sell='0.0005' if config['cost_profile'] == 'joinquant_fixed' else '0',
                            transfer_fee='0', transfer_minimum='0')
            basis = number(quantity) * number(rule['face_value']) if rule.get('transfer_basis') == 'share_face_value' else notional
            fees = {'commission': cents(max(notional * number(config['execution']['commission_rate']), number(config['execution']['minimum_commission']))),
                    'transfer_fee': cents(max(basis * number(rule['transfer_fee']), number(rule.get('transfer_minimum', '0')))),
                    'stamp_tax': cents(notional * number(rule['stamp_tax_sell'])) if side == 'sell' else Decimal(0)}
            if trade.get('fee_allocation') == 'cumulative_quantity':
                total = trade['order_total_quantity']
                cumulative = trade['allocation_cumulative_quantity']
                group = [v for v in by_day[day] if v['order_id'] == trade['order_id']]
                check('order_fee_allocation', config.get('rebalance_at_open') is True
                      and sum(v['quantity'] for v in group) == total
                      and [v['allocation_cumulative_quantity'] for v in group] == [sum(x['quantity'] for x in group[:i+1]) for i in range(len(group))]
                      and 0 < quantity <= cumulative <= total
                      and all(v['security_id'] == trade['security_id'] and v['side'] == side
                              and v['fill_price'] == trade['fill_price'] for v in group), identity)
                full_notional = cents(price * total)
                full_basis = number(total) * number(rule['face_value']) if rule.get('transfer_basis') == 'share_face_value' else full_notional
                full_fees = {'commission': cents(max(full_notional * number(config['execution']['commission_rate']), number(config['execution']['minimum_commission']))),
                    'transfer_fee': cents(max(full_basis * number(rule['transfer_fee']), number(rule.get('transfer_minimum', '0')))),
                    'stamp_tax': cents(full_notional * number(rule['stamp_tax_sell'])) if side == 'sell' else Decimal(0)}
                fees = {k: cents(v * cumulative / total) - cents(v * (cumulative - quantity) / total) for k, v in full_fees.items()}
            check('per_fill_fees', fees == {k: number(v) for k, v in trade['fees'].items()}, identity)
            if side == 'buy':
                check('share_conservation', lot_id not in lots, identity)
                cash -= notional + sum(fees.values())
                lots[lot_id] = dict(quantity=quantity, security_id=trade['security_id'], buy_date=day, sellable_date=day)
            elif side == 'sell':
                lot = lots[lot_id]
                check('share_availability', lot['buy_date'] < day and lot['sellable_date'] <= day, identity)
                check('share_conservation', lot['quantity'] >= quantity and lot['security_id'] == trade['security_id'], identity)
                cash += notional - sum(fees.values())
                lot['quantity'] -= quantity
            else:
                raise ValueError('未知成交方向')
        for event in records_by_day[day]:
            registrations[event['event_id']] = {k: dict(v) for k, v in lots.items()
                if v['security_id'] == event['security_id'] and v['quantity'] > 0}
        exchanges.apply(day, lots, actions[day], close=True)
        prices = row['valuation_prices']
        for sid, raw in source[day].items():
            if raw['close'] > 0:
                last_prices[sid] = (day, raw['close'])
        held_ids = {lot['security_id'] for lot in lots.values() if lot['quantity']}
        check('source_valuation_prices', set(prices) == held_ids, day + ':持仓估价范围')
        for sid in held_ids:
            raw, mark = source[day].get(sid), prices.get(sid, {})
            price_day, expected_price = last_prices.get(sid, (None, None))
            crossed = sorted((event for event in events_by_sid[sid] if price_day and price_day < event['ex_date'] <= day), key=lambda event: (event['ex_date'], event['event_id']))
            if crossed:
                if len(ticks) != 1:
                    raise ValueError('停牌跨公司行动的独立估价需要唯一的历史价格单位')
                tick = next(iter(ticks))
                for ex in sorted({event['ex_date'] for event in crossed}):
                    for event in (event for event in crossed if event['ex_date'] == ex):
                        expected_price = ((expected_price - number(event.get('price_cash_per_share', event['cash_gross_per_share']))) /
                                          (number(event['retained_ratio']) + number(
                                              event.get('price_share_change_ratio', event['bonus_ratio']))))
                    expected_price = (expected_price / tick).quantize(Decimal(1), rounding=ROUND_HALF_UP) * tick
            check('source_valuation_prices', raw is not None and expected_price is not None
                  and (raw['close'] > 0 or raw['suspended'] == 1) and mark.get('price_date') == price_day
                  and number(mark.get('price')) == expected_price, day + ':' + sid)
        holdings = sum((number(v['quantity']) * number(prices[v['security_id']]['price'])
                       for v in lots.values() if v['quantity']), Decimal(0))
        due = sum(receivables.values(), Decimal(0))
        check('daily_cash', cash == number(row['cash']), day)
        holdings += exchanges.value(row, last_prices)
        check('daily_holdings', cents(holdings) == number(row['holdings_value']), day)
        check('daily_receivables', due == number(row['receivables']), day)
        check('daily_equity', cents(cash + holdings + due) == number(row['equity']), day)
    actual = {x['lot_id']: (x['security_id'], x['quantity']) for x in final['lots']}
    expected = {k: (v['security_id'], v['quantity']) for k, v in lots.items() if v['quantity']}
    check('final_account', cash == number(final['cash']) and actual == expected, '期末现金或股数不一致')
    check('final_account', {k:(v['target_security_id'],v['quantity']) for k,v in final.get('conversion_claims', {}).items()}
          == {k:(v['security_id'],v['quantity']) for k,v in exchanges.claims.items()}, '期末待到账换股权益不一致')
    for position in payloads['closed_trades']:
        value = (number(position['sell_notional']) - number(position['buy_notional']) - number(position['fees'])
                 + number(position['cash_distributions']) - number(position['dividend_tax'])
                 + number(position['exchange_cash_compensation']) + number(position.get('delisting_cash', 0)))
        if position['remaining_quantity'] == 0:
            check('closed_pnl', value == number(position['net_pnl']), position['position_id'])
    return {'schema': 'daily-independent-verification-v1', 'passed': not errors,
            'account_basis': 'simulation_not_broker_certification',
            'checks': [{'check': key, 'ok': not errors.get(key), 'count': count, 'errors': errors.get(key, [])[:10]}
                       for key, count in sorted(counts.items())],
            'days': len(daily), 'fills': len(trades),
            'limits': ['按保存的估值价格核对算术；不证明开盘必然成交或券商实收。',
                       '当前分红按所选税前或固定税率模型；未实现个人持有期差别红利税。']}
