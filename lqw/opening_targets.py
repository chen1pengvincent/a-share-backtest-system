"""Next-open portfolio targets, with actual sale proceeds and per-order fees.

The close fixes securities/weights, not future prices or quantities. This is a
historical simulator contract; rejected rebalances expire at that opening.
"""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from dataclasses import asdict

from . import v04_execution as X
from .store import digest

D = Decimal


def execute_targets(store, account_id, intent, market, config, marks, *, participation=None, joinquant_target_shares=False, joinquant_reference_fees=False):
    day = intent['execute_date']
    if intent['signal_date'] >= day:
        raise ValueError('开盘目标必须来自前一交易日或更早')
    weights = {sid: D(str(w)) for sid, w in intent['weights'].items()}
    if any(not w.is_finite() or w < 0 for w in weights.values()) or sum(weights.values()) > D('1.000000000001'):
        raise ValueError('目标权重无效')
    now = datetime.fromisoformat(day + 'T09:30:00+08:00')
    key = 'opening-target:' + day
    request = X._plain(dict(intent=intent, market=market, marks=marks, config=config, participation=participation))
    if joinquant_target_shares:
        request['target_quantity_basis'] = 'whole_target_shares_before_lot'
    if joinquant_reference_fees:
        request['target_fee_basis'] = 'unrounded_reference_fees'
    with store.freeze(), store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        old = X._operation(db, account_id, key, 'opening_targets', request)
        if old:
            return old['result']
        account = X._account(db, account_id)
        if account['mode'] != 'historical_replay' or account['active_plans'] or account['pending_sells']:
            raise ValueError('开盘目标模式需要历史模拟账户，且不能混合固定股数计划')
        if (account.get('latest_balance_date') or '') > day or day in account.get('tax_days', {}):
            raise ValueError('不能逆序执行开盘目标')
        cash = X.money(account['cash'])
        fee_difference = D(account.get('joinquant_reference_fee_difference', '0')) if joinquant_reference_fees else D(0)
        fills, outcomes, used = [], [], {}

        def holdings(sid):
            return [v for v in account['lots'] if v['security_id'] == sid and v['quantity']]

        def price(sid, reference=None):
            row = market.get(sid, {})
            value = row.get('open') if not row.get('suspended') else None
            value = value or marks.get(sid) or reference
            if value is None or D(str(value)) <= 0:
                raise ValueError('开盘目标缺少持仓估价: ' + sid)
            return D(str(value))

        def value(sid):
            return sum(v['quantity'] for v in holdings(sid)) * price(sid)

        # A registered conversion is economic exposure until listing. It
        # cannot fund another order or be delivered against a sell order.
        locked = {}
        for claim in account.get('conversion_claims', {}).values():
            sid = claim['target_security_id']
            if not claim['entitlement_date'] <= day < claim['share_listing_date']:
                raise ValueError('换股权益缺少当日有效的登记或上市日期')
            mark = price(sid, claim['reference_price'])
            locked[sid] = locked.get(sid, D(0)) + X.money(mark * claim['quantity'])

        def order(sid, target):
            nonlocal cash, fee_difference
            row = market.get(sid)
            current = holdings(sid)
            holding = sum(v['quantity'] for v in current)
            gross_target = target
            target = max(D(0), target - locked.get(sid, D(0)))
            delta = target - (value(sid) if holding else 0)
            if delta == 0:
                return
            side = 'buy' if delta > 0 else 'sell'
            oid = 'open-target-' + digest([account_id, day, sid, side])
            outcome = dict(order_id=oid, security_id=sid, side=side, target_value=str(gross_target))
            if sid in locked:
                outcome.update(nontradable_claim_value=str(locked[sid]), tradable_target_value=str(target))
            if not row or row.get('date') != day or not row.get('rule'):
                outcomes.append(dict(outcome, status='unknown', reason='opening_market_or_rule_missing'))
                return
            rule = X._rule(row['rule'])
            template = dict(order_id=oid, security_id=sid, side=side, execute_date=day,
                signal_date=intent['signal_date'], rule=row['rule'], quantity=1)
            status, reason, calculation = X._execution_market(template, row, config, target_at_open=True)
            if any(b['security_id'] == sid and 'execution' in b.get('operations', [])
                   for b in account.get('corporate_blocks', {}).values()):
                status, reason = 'unknown', 'corporate_action_review_required'
            # The registered target-value strategy calls the default market order without a limit.
            if joinquant_target_shares and row.get('requires_market_order_protection') and status == 'filled':
                status, reason = 'rejected', 'market_order_protection_price_missing'
            if status != 'filled':
                outcomes.append(dict(outcome, status=status, reason=reason))
                return
            fill_price = calculation['price']
            # Target value uses the observable opening mark; fills include slippage.
            if joinquant_target_shares:
                target_shares = int(target / calculation['open_price'])
                maximum = abs(target_shares - holding)
            else:
                maximum = int(abs(delta) / calculation['open_price'])
            if side == 'buy':
                quantity = X._affordable(rule, maximum, cash, fill_price, config)
                if rule.daily_buy_limit is not None:
                    quantity = min(quantity, rule.buy_quantity(max(0, rule.daily_buy_limit - used.get(sid, 0))))
            else:
                available = sum(v['quantity'] for v in current if v['sellable_date'] <= day and v['buy_date'] < day)
                quantity = rule.sell_quantity(min(holding if target == 0 else maximum, available), holding)
            requested = quantity
            if participation is not None:
                cap = max(0, int(D(str(row.get('volume') or 0)) * D(str(participation))) - used.get(sid, 0))
                quantity = rule.buy_quantity(min(quantity, cap)) if side == 'buy' else rule.sell_quantity(min(quantity, cap), holding)
            if quantity <= 0:
                outcomes.append(dict(outcome, status='rejected', reason='cash_share_unit_or_liquidity', requested=requested))
                return
            if side == 'buy':
                sellable = day if rule.t_plus == 0 else row.get('sellable_date')
                if not sellable or (rule.t_plus > 0 and sellable <= day):
                    outcomes.append(dict(outcome, status='unknown', reason='sellable_calendar_date_missing'))
                    return
            if side == 'sell':
                pieces = rule.split_sell(quantity, holding)
            else:
                pieces, remaining = [], quantity
                while remaining:
                    part = rule.buy_quantity(min(remaining, rule.max_order_quantity or remaining))
                    if not part:
                        break
                    pieces.append(part)
                    remaining -= part
            for split_index, amount in enumerate(pieces):
                parent = oid + ':' + str(split_index)
                notional, fees, debit = X._fees(rule, side, fill_price, amount, config)
                if side == 'buy' and debit > cash:
                    amount = X._affordable(rule, amount, cash, fill_price, config)
                    if not amount:
                        continue
                    notional, fees, debit = X._fees(rule, side, fill_price, amount, config)
                if side == 'buy':
                    cash -= debit
                    new = dict(lot_id='v04-lot-' + digest(parent), security_id=sid, quantity=amount,
                        buy_date=day, sellable_date=sellable, fill_price=str(fill_price), cost=str(debit),
                        strategy_version=intent['strategy_version'], exit_version=intent['strategy_version'],
                        anchors=dict(intent.get('anchors', {}).get(sid, {}), buy_adj_factor=row.get('adj_factor'),
                                     buy_adj_factor_known_at=None), entry_order_id=parent, signal_date=intent['signal_date'])
                    account['lots'].append(new)
                    allocations = [(new, amount, None)]
                else:
                    if cash + notional < sum(fees.values()):
                        outcomes.append(dict(outcome, status='rejected', reason='fee_cash_insufficient'))
                        break
                    cash += notional - sum(fees.values())
                    remaining, allocations = amount, []
                    for lot in sorted(current, key=lambda v: (v['buy_date'], v['lot_id'])):
                        if not remaining:
                            break
                        if lot['buy_date'] >= day or lot['sellable_date'] > day:
                            continue
                        taken = min(remaining, lot['quantity'])
                        if not taken:
                            continue
                        released = X.money(D(lot['cost']) * taken / lot['quantity']) if taken < lot['quantity'] else D(lot['cost'])
                        lot['cost'] = str(D(lot['cost']) - released)
                        lot['quantity'] -= taken
                        allocations.append((lot, taken, released))
                        remaining -= taken
                    if remaining:
                        raise ValueError('开盘卖出股数分配不守恒')
                if joinquant_reference_fees:
                    if rule.transfer_fee != 0:
                        raise ValueError('聚宽参考费用要求零过户费')
                    ref_fees = max(D(str(config['minimum_commission'])), notional * D(str(config['commission_rate'])))
                    if side == 'sell':
                        ref_fees += notional * rule.stamp_tax_sell
                    fee_difference += sum(fees.values()) - ref_fees
                cumulative = 0
                for lot, taken, released in allocations:
                    allocated_fees = {k: X.money(v * (cumulative + taken) / amount) - X.money(v * cumulative / amount) for k, v in fees.items()}
                    cumulative += taken
                    fill = dict(fill_id='v04-fill-' + digest([parent, lot['lot_id']]), order_id=parent,
                        security_id=sid, side=side, quantity=taken, date=day, open_price=calculation['open_price'],
                        fill_price=fill_price, notional=X.money(fill_price * taken), fees=allocated_fees,
                        execution_rule=asdict(rule), rule_evidence=deepcopy(row.get('rule_evidence')),
                        lot_id=lot['lot_id'], strategy_version=intent['strategy_version'], exit_version=intent['strategy_version'],
                        order_total_quantity=amount, fee_allocation='cumulative_quantity', allocation_cumulative_quantity=cumulative)
                    if side == 'sell':
                        fill.update(cost_basis_released=str(released), buy_date=lot['buy_date'],
                                    realized_price_pnl=str(fill['notional'] - sum(allocated_fees.values()) - released))
                    fills.append(X._plain(fill))
                used[sid] = used.get(sid, 0) + amount
            filled = sum(v['quantity'] for v in fills if v['order_id'].startswith(oid + ':'))
            outcomes.append(dict(outcome, status='filled' if filled else 'rejected',
                reason=None if filled else 'cash_or_order_unit', requested=requested, filled=filled))
            account['lots'] = [v for v in account['lots'] if v['quantity']]

        # Exits first; only their actual net proceeds enter the new target NAV.
        held = {v['security_id'] for v in account['lots']}
        sort_key = lambda sid: intent.get('codes', {}).get(sid, sid)
        for sid in sorted(held - set(weights), key=sort_key):
            order(sid, D(0))
        receivables = sum((D(v['remaining_amount']) for v in account.get('receivables', {}).values()), D(0))
        nav = cash + receivables + sum(value(sid) for sid in {v['security_id'] for v in account['lots']})
        nav += fee_difference + sum(locked.values(), D(0))
        targets = {sid: nav * weight for sid, weight in weights.items()}
        for sid in sorted(weights, key=lambda sid: (value(sid) + locked.get(sid,D(0)) <= targets[sid] if holdings(sid) else True, sort_key(sid))):
            order(sid, targets[sid])
        if any(v['status'] == 'unknown' for v in outcomes):
            raise ValueError('开盘目标执行数据不完整: ' + str([v for v in outcomes if v['status'] == 'unknown']))
        if joinquant_reference_fees:
            account['joinquant_reference_fee_difference'] = str(fee_difference)
        account.update(cash=str(cash), last_execute_date=day, latest_balance_date=day)
        account = X._append(db, account, 'opening_targets', key,
                            X._plain(dict(intent=intent, fills=fills, outcomes=outcomes, target_nav=nav)), now)
        result = X._plain(dict(status='completed', fills=fills, outcomes=outcomes, account=account, target_nav=nav))
        X._save_operation(db, account_id, key, 'opening_targets', request, result, now)
    return result
