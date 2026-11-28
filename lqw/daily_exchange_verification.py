"""Independently replay integral, source-registered conversions in a daily ledger."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP


class ExchangeLedger:
    def __init__(self, events, check):
        self.events = {v['event_id']: v for v in events}
        self.check = check
        self.registrations = {}
        self.claims = {}
        self.by_day = defaultdict(list)
        for event in events:
            for phase in ('record_date', 'entitlement_date', 'share_listing_date'):
                self.by_day[event[phase]].append((phase,event))

    def apply(self, day, lots, actions, *, close):
        entries = [x for a in actions for x in a.get('exchange_entitlements', [])]
        if any(a.get('exchange_cash') for a in actions):
            raise ValueError('换股零碎股现金补偿须单独核验')
        self.check('exchange_events', all(e['event_id'] in self.events and self.events[e['event_id']]['entitlement_date'] == day for e in entries), day)
        postings = [x for a in actions for x in a.get('exchange_listings', [])]
        self.check('exchange_events', all(x['event_id'] in self.events and self.events[x['event_id']]['share_listing_date'] == day for x in postings), day)
        for phase,event in self.by_day[day]:
            if phase == 'record_date' and close:
                self.registrations[event['event_id']] = {k:dict(v) for k,v in lots.items()
                    if v['security_id'] == event['security_id'] and v['quantity'] > 0}
        for phase,event in self.by_day[day]:
            record_close = event['record_date'] == event['entitlement_date']
            eid = event['event_id']
            if phase == 'entitlement_date' and close == record_close:
                held = self.registrations.pop(eid,{})
                rows = [x for x in entries if x['event_id'] == eid]
                self.check('exchange_register', sorted(held) == sorted(x['source_lot_id'] for x in rows), eid)
                for item in rows:
                    old = held[item['source_lot_id']]
                    quantity = Decimal(str(event['shares_per_old_share'])) * old['quantity']
                    if quantity != quantity.to_integral_value() or Decimal(str(item['cash_compensation'])) != 0:
                        raise ValueError('换股存在账户级配股或现金补偿，须独立核验其原始分配记录')
                    claim = item['claim_id']
                    self.check('exchange_entitlement', claim not in self.claims and item['security_id'] == event['security_id']
                        and item['target_security_id'] == event['target_security_id'] and quantity == item['new_quantity']
                        and item['old_quantity'] == old['quantity'] == lots[item['source_lot_id']]['quantity']
                        and old['buy_date'] == item['buy_date'] and item['terms_sha256'] == event['terms_sha256']
                        and item['source_refs'] == event['source_refs'], claim)
                    lots[item['source_lot_id']]['quantity'] = 0
                    self.claims[claim] = dict(event=eid, security_id=event['target_security_id'],quantity=int(quantity),
                        buy_date=old['buy_date'],parent=item['source_lot_id'],cost=Decimal(str(item['carried_cost'])))
            if phase == 'share_listing_date' and close == (event['record_date'] == day):
                expected = {k for k,v in self.claims.items() if v['event'] == eid}
                rows = [x for x in postings if x['event_id'] == eid]
                self.check('exchange_listing', sorted(expected)==sorted(x['claim_id'] for x in rows),eid)
                for item in rows:
                    claim = self.claims.pop(item['claim_id']); new, = item['created_lots']
                    self.check('exchange_listing', item['target_security_id']==claim['security_id'] and new['quantity']==item['quantity']==claim['quantity']
                        and new['parent_lot_id']==item['parent_lot_id']==claim['parent'] and item['share_listing_date']==day
                        and item['buy_date']==claim['buy_date'] and item['source_refs']==event['source_refs']
                        and Decimal(str(item['carried_cost']))==claim['cost'] and new['lot_id'] not in lots, eid)
                    lots[new['lot_id']] = dict(security_id=claim['security_id'],quantity=claim['quantity'],buy_date=claim['buy_date'],sellable_date=day)

    def value(self, row, last_prices):
        marks = row.get('conversion_claims', [])
        self.check('exchange_valuation', sorted(self.claims)==sorted(x['claim_id'] for x in marks), row['date'])
        total = Decimal(0)
        for mark in marks:
            c = self.claims[mark['claim_id']]; e = self.events[c['event']]
            price_day, price = last_prices.get(c['security_id'], (None,None))
            if price is None:
                price_day, price = e['entitlement_date'],Decimal(str(e['reference_price']))
            value = (c['quantity'] * price).quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
            self.check('exchange_valuation', mark['source_security_id']==e['security_id'] and mark['target_security_id']==c['security_id']
                and mark['sellable_quantity']==0 and mark['quantity']==c['quantity'] and mark['price_date']==price_day
                and Decimal(str(mark['price']))==price and Decimal(str(mark['value']))==value and Decimal(str(mark['carried_cost']))==c['cost'], mark['claim_id'])
            total += value
        self.check('exchange_valuation', Decimal(str(row['conversion_claims_value']))==total,row['date'])
        return total
