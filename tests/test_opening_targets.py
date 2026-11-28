from copy import deepcopy
from decimal import Decimal
import pytest
from test_v04_execution import account, config, lot, opening, E, T, NEXT
from lqw.store import Store
from lqw.opening_targets import execute_targets
from lqw import v04_execution as X


def intent(weights):
    return dict(signal_date=T, execute_date=E, weights=weights, strategy_version='v1')


def test_actual_sale_proceeds_finance_buy_and_replay_does_not_duplicate(tmp_path):
    store = Store(tmp_path)
    account(store, cash='5', lots=[lot(quantity=1000)])
    request = intent({'B': '1'})
    market = opening('A', 'B')
    result = execute_targets(store, 'account', request, market, config(), {'A': '10'})
    assert [f['side'] for f in result['fills']] == ['sell', 'buy']
    assert result['fills'][1]['quantity'] == 900
    assert Decimal(result['account']['cash']) >= 0
    assert execute_targets(store, 'account', request, market, config(), {'A': '10'}) == result
    assert X.get_account(store, 'account')['lots'] == result['account']['lots']


@pytest.mark.parametrize('changes', [{'suspended': True, 'open': None}, {'open': '9', 'limit_down': '9'}])
def test_failed_sale_never_finances_purchase(tmp_path, changes):
    store = Store(tmp_path)
    account(store, cash='5', lots=[lot(quantity=1000)])
    market = opening('A', 'B'); market['A'].update(changes)
    result = execute_targets(store, 'account', intent({'B': '1'}), market, config(), {'A': '10'})
    assert not result['fills']
    assert result['account']['cash'] == '5.00'
    assert result['account']['lots'][0]['quantity'] == 1000
    assert not result['account']['pending_sells']  # Source rebalances are one opening only.


def test_one_security_order_pays_one_minimum_fee_across_lots(tmp_path):
    store = Store(tmp_path)
    account(store, cash='0', lots=[lot('a', quantity=100), lot('b', quantity=100)])
    result = execute_targets(store, 'account', intent({}), opening('A'), config(), {'A': '10'})
    fills = result['fills']
    assert len(fills) == 2 and fills[0]['order_id'] == fills[1]['order_id']
    assert sum(Decimal(f['fees']['commission']) for f in fills) == 5
    assert sum(f['quantity'] for f in fills) == 200
    assert result['account']['lots'] == []
    assert result['account']['cash'] == '1992.96'


def test_shared_volume_cap_and_t_plus_one(tmp_path):
    store = Store(tmp_path)
    existing = lot(quantity=1000); existing.update(buy_date=E, sellable_date=NEXT)
    account(store, cash='10000', lots=[existing])
    result = execute_targets(store, 'account', intent({'B': '.5'}),
                             opening('A', 'B', volume='250'), config(), {'A': '10'}, participation='1')
    assert not any(f['side'] == 'sell' for f in result['fills'])
    assert sum(f['quantity'] for f in result['fills']) == 200
    assert result['account']['lots'][-1]['sellable_date'] == NEXT


def test_unknown_is_atomic_and_signal_cannot_use_same_open(tmp_path):
    store = Store(tmp_path)
    before = account(store, cash='0', lots=[lot(quantity=1000)])
    with pytest.raises(ValueError, match='不完整'):
        execute_targets(store, 'account', intent({'B': '1'}), opening('A'), config(), {'A': '10'})
    after = X.get_account(store, 'account')
    assert after['cash'] == before['cash'] and after['lots'] == before['lots']
    request = intent({'A': '1'}); request['signal_date'] = E
    with pytest.raises(ValueError, match='前一交易日'):
        execute_targets(store, 'account', request, opening('A'), config(), {'A': '10'})


def test_future_high_low_close_cannot_affect_open_targets(tmp_path):
    results = []
    for i, future in enumerate(['1', '999']):
        store = Store(tmp_path / str(i)); account(store, cash='10000')
        market = opening('A', high=future, low=future, close=future)
        result = execute_targets(store, 'account', intent({'A': '1'}), market, config(), {})
        results.append((result['account']['cash'], result['fills'][0]['quantity'], result['fills'][0]['fill_price']))
    assert results[0] == results[1]


def test_target_value_uses_open_mark_and_cash_caps_slippage(tmp_path):
    for i, cash in enumerate(['1000000', '500220.03']):
        store = Store(tmp_path / str(i)); account(store, cash=cash)
        weight = '.5' if i == 0 else str(Decimal('500000') / Decimal(cash))
        result = execute_targets(store, 'account', intent({'A': weight}),
            opening('A', open='8.96', limit_down='8', limit_up='10'),
            config(slippage_bps='7.5', price_rounding='nearest'), {})
        assert result['fills'][0]['quantity'] == (55800 if i == 0 else 55700)
        assert Decimal(result['account']['cash']) >= 0


@pytest.mark.parametrize("joinquant,expected", [(False,400),(True,500)])
def test_sell_fraction_below_one_share_at_lot_boundary(tmp_path, joinquant, expected):
    store = Store(tmp_path)
    account(store,cash='0',lots=[lot(quantity=4900)])
    # At a 10-yuan open, target 4400.59 shares against an existing 4900.
    w = str(Decimal('4400.59') / 4900)
    result = execute_targets(store,'account',intent({'A':w}),opening('A'),config(),{'A':'10'},
                             joinquant_target_shares=joinquant)
    assert result['fills'][0]['quantity'] == expected


def test_reference_fee_difference_is_independent_of_spendable_cash(tmp_path):
    store = Store(tmp_path)
    account(store,cash='0',lots=[lot(quantity=100)])
    market = opening('A')
    market['A']['open'] = '10.01'
    market['A']['rule'].update(stamp_tax_sell='0.0005', transfer_fee='0')
    kwargs = dict(joinquant_target_shares=True,joinquant_reference_fees=True)
    request = intent({})
    res = execute_targets(store,'account',request,market,config(),{'A':'10.01'},**kwargs)
    assert Decimal(res['account']['cash']) == Decimal('995.50')
    assert Decimal(res['account']['joinquant_reference_fee_difference']) == Decimal('-0.0005')
    assert Decimal(res['target_nav']) == Decimal('995.4995')
    assert execute_targets(store,'account',request,market,config(),{'A':'10.01'},**kwargs) == res


def test_pending_conversion_is_exposure_but_cannot_fund_or_settle_an_order(tmp_path):
    from datetime import datetime
    store = Store(tmp_path)
    account(store, cash='2000')
    with store.connect() as db:
        state = X._account(db,'account')
        state['conversion_claims'] = {'test-claim':dict(target_security_id='A',quantity=1000,
            entitlement_date=T,share_listing_date=NEXT,reference_price='8')}
        X._append(db,state,'share_exchange','record-claim',{},datetime.fromisoformat(T+'T18:00:00+08:00'))
        db.commit()
    result=execute_targets(store,'account',intent({'A':'.5','B':'.5'}),opening('A','B'),config(),{})
    assert [(v['security_id'],v['quantity']) for v in result['fills']]==[('B',100)]
    assert result['account']['cash']=='994.98'
    assert result['account']['conversion_claims']['test-claim']['quantity']==1000
    assert Decimal(next(o for o in result['outcomes'] if o['security_id']=='B')['target_value'])==6000


def test_joinquant_market_order_requires_star_protection_price(tmp_path):
    market = opening('A', 'B')
    market['A']['requires_market_order_protection'] = True
    request = intent({'A': '.5', 'B': '.5'})
    store = Store(tmp_path)
    account(store, cash='100000')
    result = execute_targets(store, 'account', request, market, config(), {}, joinquant_target_shares=True)
    by_security = {o['security_id']: o for o in result['outcomes']}
    assert by_security['A']['reason'] == 'market_order_protection_price_missing'
    assert by_security['B']['status'] == 'filled'
    assert all(f['security_id'] == 'B' for f in result['fills'])
    assert execute_targets(store, 'account', request, market, config(), {}, joinquant_target_shares=True) == result
