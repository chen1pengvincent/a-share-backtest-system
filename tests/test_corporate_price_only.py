"""Price dilution must never invent shares, cash, or a second price adjustment."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "audit" / "rebuild"))
from copy import deepcopy
from decimal import Decimal as D
import pytest

import corporate_model as C
from lqw import v04_corporate as corporate, v04_execution as execution
from lqw.contracts import ResearchBlocked
from lqw.store import Store
from test_corporate_model import event, make_engine, register, DAYS
from test_corporate_model import market_engine, publish, lot, SID, FixtureRules, synth
from test_corporate_model import E as rebuild_engine
from test_v04_corporate_actions import action, dataset, account, check_journal
from test_v04_execution import T, E, NEXT


def price_action(previous='4.08', reference='3.93'):
    # A synthetic event with the two issuer-observed prices; no copied real publication clock.
    result=action(cash_div_tax='0.01')
    result.update(cash_gross_per_share='0',cash_net_per_share=None,bonus_ratio='0',
        price_share_change_ratio=str(D(previous)/D(reference)-1),pay_date=None,
        share_available_date=None,taxable_stock_per_share=None)
    result['revision_id']=corporate._action_revision(result)
    return result


@pytest.mark.parametrize('previous,reference',[('4.08','3.93'),('9.10','7.05')])
def test_issuer_reference_changes_without_changing_quantity_factor(previous,reference):
    item=price_action(previous,reference)
    corporate.validate_actions([item],{'A':{}})
    parsed=C.distribution(item,0)
    assert parsed is not None and parsed['bonus']==0 and parsed['cash']==0
    result=corporate.mechanical_reference([item],previous,tick='.01',up_ratio='.05',down_ratio='.05')
    assert D(result['reference_price'])==D(reference)
    assert D(result['corporate_quantity_factor'])==1
    # Both prior failure modes produce a different economic outcome.
    assert D(previous)!=D(result['reference_price'])
    assert 1000*(1+parsed['price_share_change'])!=1000


@pytest.mark.parametrize('mode',['jq','none'])
def test_rebuild_retains_registered_shares_and_cash_and_processes_once(tmp_path,mode):
    item=event(bonus_ratio='0',cash_gross_per_share='0',price_share_change_ratio='.5',
               pay_date=None,share_available_date=None)
    engine=make_engine(tmp_path,events=[item],mode=mode)
    initial=execution.get_account(engine.store,engine.account_id)
    register(engine)
    state,changes=engine._corporate_pass(DAYS[3],None)
    assert state['lots']==initial['lots'] and state['cash']==initial['cash']
    assert not changes['bonus'] and not changes['cash'] and not changes['paid']
    assert len(changes['order_adjustments'])==1
    assert state['rebuild_corporate']['reconciled'][item['security_id']]['has_share_change'] is False
    again,repeated=engine._corporate_pass(DAYS[3],None)
    assert again['lots']==state['lots'] and again['cash']==state['cash']
    assert not repeated['order_adjustments'] and not repeated['consumed_registrations']


def test_versioned_ledger_adjusts_prices_without_cash_or_tax_shares(tmp_path):
    store=Store(tmp_path)
    account(store,cash='5000')
    initial=execution.get_account(store,'account')
    data=dataset([price_action()])
    corporate.process(store,data,'account',T,phase='after_close')
    corporate.process(store,data,'account',E,phase='before_open')
    state=execution.get_account(store,'account')
    right=next(iter(state['corporate_rights'].values()))
    assert right['entitled'] and right['prices_adjusted'] and not right['shares_applied']
    for key in ['cash','lots','tax_lots']:
        assert state[key]==initial[key]
    assert all(D(x['original_amount'])==0 and D(x['remaining_amount'])==0
               for x in state['receivables'].values())
    corporate.process(store,data,'account',E,phase='before_open')
    assert execution.get_account(store,'account')==state
    assert check_journal(store)['status']=='verified'


def test_zero_event_stays_empty_and_missing_entitlement_stays_unknown():
    assert C.distribution(event(bonus_ratio='0',cash_gross_per_share='0',price_share_change_ratio='0'),0) is None
    with pytest.raises(ValueError,match='未知值不能当作0'):
        C.distribution(event(bonus_ratio=None,cash_gross_per_share='0',price_share_change_ratio='.5'),0)


def test_negative_quote_ratio_and_duplicate_quote_application_are_rejected():
    item=price_action()
    bad=deepcopy(item)
    bad['price_share_change_ratio']='-.5'
    bad['revision_id']=corporate._action_revision(bad)
    with pytest.raises(ResearchBlocked):
        corporate.validate_actions([bad],{'A':{}})
    with pytest.raises(ValueError):
        C.distribution(bad,0)
    with pytest.raises(ResearchBlocked,match='不能重复'):
        corporate.mechanical_reference([item,item],'4.08',tick='.01',up_ratio='.05',down_ratio='.05')


def test_price_only_event_reaches_actual_order_and_execution(tmp_path,monkeypatch):
    monkeypatch.setattr(rebuild_engine,'RuleResolver',FixtureRules)
    item=event(ex_date=DAYS[2],implementation_announcement_date=DAYS[0],
        bonus_ratio='0',cash_gross_per_share='0',price_share_change_ratio='.25',
        pay_date=None,share_available_date=None)
    bars=[synth.bar(day,10,10,10,10,prev_close=10) for day in DAYS]
    bars[2]=synth.bar(DAYS[2],8,8,8,8,prev_close=8,
        corporate_action_pending=1,share_unit_changed=0)
    engine=market_engine(tmp_path,events=[item],bars=bars,lots=[lot()])
    register(engine)
    plan=publish(engine,1,buy=True)
    # Target 11,000 minus the existing 1,000 shares at reference 8:
    # 3,000 / 8 = 375, rounded to a 300-share purchase.
    assert plan['orders'][0]['quantity']==300
    assert D(plan['orders'][0]['reference_price'])==D(8)
    before=execution.get_account(engine.store,engine.account_id)
    state,changes=engine._corporate_pass(DAYS[2],None)
    assert state['lots']==before['lots'] and state['cash']==before['cash']
    effective=next(iter(state['active_plans'].values()))['orders'][0]
    assert effective['quantity']==300 and D(effective['reference_price'])==D(8)
    market=engine.opening_market(2,[SID])
    assert market[SID]['corporate_action_pending'] is False
    result=execution.execute_open(engine.store,engine.account_id,DAYS[2],market,business_event_id='price-only-open')
    assert result['fills'][0]['quantity']==300 and D(result['fills'][0]['fill_price'])==D(8)
