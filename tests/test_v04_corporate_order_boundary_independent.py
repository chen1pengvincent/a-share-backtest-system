"""Order units depend on the signal close; late old-share delivery is separate."""
from copy import deepcopy
import pytest
from lqw.v04_corporate_ledger import _adjust_orders


def account(side='buy', signal='2023-12-27'):
    order={'order_id':'order','plan_id':'plan','security_id':'security','status':'pending','side':side,
        'signal_date':signal,'execute_date':'2023-12-28','quantity':100,'reserve':'1000','lot_id':'old-lot'}
    return {'active_plans':{'plan':{'orders':[order]}},'pending_sells':{}},order


def action(shares=False):
    return {'security_id':'security','event_id':'june-action','revision_id':'june-revision',
        'ex_date':'2023-06-08','retained_ratio':'1','bonus_ratio':'0.5' if shares else '0',
        'cash_gross_per_share':'0' if shares else '0.08','source_refs':['original']}


@pytest.mark.parametrize('signal',['2023-06-08','2023-12-27'])
@pytest.mark.parametrize('shares',[False,True])
def test_post_ex_closing_price_buy_order_is_byte_for_byte_unchanged(signal,shares):
    state,order=account(signal=signal);before=deepcopy(state)
    _adjust_orders(state,action(shares),{}, {'date':'2023-12-28'})
    assert state==before
    assert 'corporate_adjustments' not in order


def test_pre_ex_unfrozen_buy_is_still_cancelled_when_event_arrives_late():
    state,order=account(signal='2023-06-07')
    _adjust_orders(state,action(),{}, {'date':'2023-12-28'})
    assert order['status']=='cancelled'
    assert order['execution_reason']=='corporate_event_not_in_frozen_inputs'
    assert order['corporate_adjustments'][0]['revision_id']=='june-revision'


@pytest.mark.parametrize('collection',['active','pending'])
def test_post_ex_sell_of_an_unconverted_old_lot_still_splits_retained_and_bonus(collection):
    state,order=account(side='sell');before=deepcopy(order)
    if collection=='pending':
        order['execution_config']={};state['active_plans']={};state['pending_sells']={'order':order}
    transforms={'old-lot':{'original_quantity':100,'retained_quantity':100,'bonus_quantity':50,'bonus_lot_id':'bonus-lot'}}
    _adjust_orders(state,action(True),transforms, {'date':'2023-12-28'})
    orders=list(state['pending_sells'].values()) if collection=='pending' else state['active_plans']['plan']['orders']
    assert len(orders)==2 and sorted((o['lot_id'],o['quantity']) for o in orders)==[('bonus-lot',50),('old-lot',100)]
    assert all(o['status']=='pending' for o in orders)
    assert all(o['corporate_adjustments'][0]['revision_id']=='june-revision' for o in orders)
    assert orders[0]['signal_date']==before['signal_date']
