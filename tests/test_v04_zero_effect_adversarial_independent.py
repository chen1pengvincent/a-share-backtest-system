"""A zero-current-position shortcut must preserve historical economic duties."""
from copy import deepcopy
from decimal import Decimal
import pytest
from lqw import v04_corporate as corporate, v04_execution as execution
from lqw.contracts import ResearchBlocked
from lqw.store import Store, utcnow
from lqw.v04_corporate_ledger import initial_tax_lots
from lqw.v04_corporate_evidence import MARKET_CHECK
from test_v04_execution import T,E,NEXT,buy,sell,lot,config,draft,opening,market,manifest
from test_v04_corporate_actions import action,source,dataset,check_journal


def fresh(store,lots=None,cash='10000'):
    return execution.create_account(store,account_id='account',initial_cash=cash,initial_lots=lots or [],
        execution_config=config(),strategy_family_id='family',corporate_policy={'tax_profile':'cn_individual_a_share'})


def old_action(ex='2026-10-21',shares=False):
    item=action(supplied=source('2026-10-19'),ann_date='20261018',imp_ann_date='20261019',record_date='20261020',
        ex_date=ex.replace('-',''),pay_date='20261026',cash_div_tax='0' if shares else '1',
        stk_div='0.5' if shares else '0',stk_co_rate='0.5' if shares else '0',div_listdate=ex.replace('-','') if shares else None)
    if shares:
        item.update(taxable_stock_per_share='0',tax_treatment_source_refs=['raw-dividend'],bonus_tax_acquisition_date=ex)
        item['revision_id']=corporate._action_revision(item)
    return item


def doc_count(store):
    with store.connect() as db:return db.execute('SELECT count(*) FROM documents').fetchone()[0]


@pytest.mark.parametrize('ex',['2026-10-21',T])
@pytest.mark.parametrize('shares',[False,True])
def test_new_basis_buy_has_no_old_zero_right_or_valuation_pollution(tmp_path,ex,shares):
    store=Store(tmp_path);initial=fresh(store);execution.publish_plan(store,draft(initial,buys=[buy()]),business_event_id='new-order')
    item=old_action(ex,shares);data=dataset([item]);unchanged_data=deepcopy(data.data)
    before=execution.get_account(store,'account');count=doc_count(store)
    for _ in range(2):
        result=corporate.process(store,data,'account',E,phase='before_open')
        assert len(result)==1 and result[0]['status']=='no_account_effect'
        assert result[0]['event_id']==item['event_id'] and result[0]['revision_id']==item['revision_id']
        assert result[0]['reconstruction_tip_event_id']==before['last_event_id']
        assert execution.get_account(store,'account')==before and doc_count(store)==count
    assert data.data==unchanged_data


def test_sold_out_account_still_receives_late_registered_cash_once(tmp_path):
    store=Store(tmp_path);initial=fresh(store,[lot()],cash='0')
    execution.publish_plan(store,draft(initial,sells=[sell()]),business_event_id='sell-before-observation')
    sold=execution.execute_open(store,'account',E,opening('A'),business_event_id='sold')
    item=action(supplied=source(NEXT));data=dataset([item]);source_before=deepcopy(data.data)
    assert sold['account']['lots']==[]
    corporate.process(store,data,'account',NEXT,phase='after_close');final=execution.get_account(store,'account')
    right=final['corporate_rights'][item['event_id']]
    assert right['registration']['quantity']==100 and len(right['registration']['tax_lots'])==1
    assert Decimal(final['cash'])==Decimal(sold['account']['cash'])+80 and right['tax_paid']=='20.00' and right['paid']
    assert final['lots']==[] and final['tax_sales']
    corporate.process(store,data,'account',NEXT,phase='after_close')
    assert execution.get_account(store,'account')==final and data.data==source_before
    assert check_journal(store)['status']=='verified'


def test_late_shares_still_transform_old_lot_sell_placed_after_ex_date(tmp_path):
    store=Store(tmp_path);initial=fresh(store,[lot()],cash='0')
    published=execution.publish_plan(store,draft(initial,sells=[sell()]),business_event_id='old-lot-exit')
    saved=store.get_document(published['plan_id']);item=old_action(shares=True)
    corporate.process(store,dataset([item]),'account',E,phase='before_open');state=execution.get_account(store,'account')
    assert state['corporate_rights'][item['event_id']]['registration']['quantity']==100
    assert sorted(o['quantity'] for o in state['active_plans'][published['plan_id']]['orders'])==[50,100]
    assert sum(l['quantity'] for l in state['lots'])==150 and sum(Decimal(l['cost']) for l in state['lots'])==1000
    assert store.get_document(published['plan_id'])==saved
    assert check_journal(store)['status']=='verified'


def test_pre_ex_buy_not_frozen_for_event_still_cancels_on_late_observation(tmp_path):
    store=Store(tmp_path);initial=fresh(store);published=execution.publish_plan(store,draft(initial,buys=[buy()]),business_event_id='cross-ex')
    item=action();corporate.process(store,dataset([item]),'account',NEXT,phase='before_open')
    state=execution.get_account(store,'account');order=state['active_plans'][published['plan_id']]['orders'][0]
    assert order['status']=='cancelled' and order['execution_reason']=='corporate_event_not_in_frozen_inputs'
    assert item['event_id'] in state['corporate_rights']


def test_pre_ex_buy_with_frozen_new_units_retains_units_and_adjustment_proof(tmp_path):
    store=Store(tmp_path);initial=fresh(store)
    item=action(stk_div='1',stk_co_rate='1',div_listdate='20261023',cash_div_tax='0')
    prices=market('A');prices['A'].update(corporate.mechanical_reference([item],'10',tick='.01',up_ratio='.1',down_ratio='.1'))
    prepared=execution.freeze_plan(initial,signal_date=T,execute_date=E,buys=[buy()],sells=[],market_by_sid=prices,
        strategy_version='v2',exit_version='exit-v2',input_manifest=manifest())
    published=execution.publish_plan(store,prepared,business_event_id='known-cross-ex')
    corporate.process(store,dataset([item]),'account',NEXT,phase='before_open')
    state=execution.get_account(store,'account');order=state['active_plans'][published['plan_id']]['orders'][0]
    assert order['status']=='pending' and order['quantity']==1000 and order['upper_price']=='5.50' and order['reserve']=='5505.11'
    assert order['corporate_adjustments'][0]['revision_id']==item['revision_id'] and not state['corporate_blocks']


@pytest.mark.parametrize('obligation',['right','zero_receivable','payable_receivable','block','valuation_review','event_review',
    'sid_review','tax_payable','tax_payable_component','active_sell','pending_sell','pre_ex_pending_buy','pre_ex_unknown_buy'])
def test_skip_proof_rejects_each_retained_obligation(tmp_path,obligation):
    state=fresh(Store(tmp_path));item=old_action();registration={'quantity':0,'lots':[],'tax_lots':[]}
    assert corporate._no_account_effect(state,item,registration,E) is True
    identity=item['event_id'];sid=item['security_id']
    if obligation=='right':state['corporate_rights'][identity]={'action':item}
    elif obligation.endswith('receivable'):state['receivables'][identity]={'security_id':sid,'remaining_amount':'0' if obligation=='zero_receivable' else '1'}
    elif obligation=='block':state['corporate_blocks']['block']={'security_id':sid,'event_id':identity}
    elif obligation=='valuation_review':state['valuation_reviews']['review']={'security_id':sid}
    elif obligation=='event_review':state['corporate_reviews']=[{'corporate_event_id':identity}]
    elif obligation=='sid_review':state['corporate_reviews']=[{'security_id':sid,'corporate_event_id':'different-event'}]
    elif obligation.startswith('tax_payable'):state['tax_payables'][identity+(':initial' if obligation.endswith('component') else '')]='0'
    else:
        order={'security_id':sid,'status':'unknown' if obligation=='pre_ex_unknown_buy' else 'pending',
            'side':'sell' if 'sell' in obligation else 'buy','signal_date':'2026-10-20'}
        if obligation=='pending_sell':state['pending_sells']['order']=order
        else:state['active_plans']['plan']={'orders':[order]}
    before=deepcopy(state)
    assert corporate._no_account_effect(state,item,registration,E) is False and state==before


@pytest.mark.parametrize('mutation',['false_quantity','float_quantity','tax_lots','lots','missing_tax_lots','missing_lots'])
def test_zero_snapshot_requires_exact_empty_strategy_and_tax_evidence(tmp_path,mutation):
    state=fresh(Store(tmp_path));item=old_action();registration={'quantity':0,'lots':[],'tax_lots':[]}
    if mutation=='false_quantity':registration['quantity']=False
    elif mutation=='float_quantity':registration['quantity']=0.0
    elif mutation=='tax_lots':registration['tax_lots']=[{'quantity':0}]
    elif mutation=='lots':registration['lots']=[{'quantity':0}]
    elif mutation=='missing_tax_lots':registration.pop('tax_lots')
    else:registration.pop('lots')
    assert corporate._no_account_effect(state,item,registration,E) is False


def test_inconsistent_tax_snapshot_is_rejected_instead_of_silently_skipped(tmp_path,monkeypatch):
    store=Store(tmp_path);initial=fresh(store);execution.publish_plan(store,draft(initial,buys=[buy()]),business_event_id='new-order')
    original=corporate.registration_snapshot
    def poisoned(*args,**kwargs):
        result=original(*args,**kwargs);assert result['quantity']==0
        result['tax_lots']=initial_tax_lots([lot()]);return result
    monkeypatch.setattr(corporate,'registration_snapshot',poisoned)
    with pytest.raises(ResearchBlocked) as error:corporate.process(store,dataset([old_action()]),'account',E,phase='before_open')
    assert error.value.code=='v04_corporate_registration_integrity'
    assert execution.get_account(store,'account')['corporate_rights']=={}


def test_saved_zero_registration_resumes_its_existing_lifecycle(tmp_path):
    store=Store(tmp_path);initial=fresh(store);execution.publish_plan(store,draft(initial,buys=[buy()]),business_event_id='new-order')
    item=old_action();snapshot=corporate.registration_snapshot(store,'account','A',item['record_date'])
    identity=corporate._registration_id('account',item['event_id'])
    saved=store.add_document('v04_entitlement_registration',{**snapshot,'corporate_event_id':item['event_id'],
        'source_refs':item['source_refs'],'recorded_at':utcnow()},identity)
    result=corporate.process(store,dataset([item]),'account',E,phase='before_open')
    assert not any(x.get('status')=='no_account_effect' for x in result)
    right=execution.get_account(store,'account')['corporate_rights'][item['event_id']]
    assert right['entitled'] and right['prices_adjusted'] and right['registration']['quantity']==0
    assert store.get_document(identity)==saved


def test_ex_day_zero_holder_still_completes_exact_price_flag_proof(tmp_path):
    store=Store(tmp_path);initial=fresh(store);execution.publish_plan(store,draft(initial,buys=[buy()]),business_event_id='ex-day-order')
    item=action();data=dataset([item]);corporate.process(store,data,'account',E,phase='before_open');state=execution.get_account(store,'account')
    assert state['corporate_rights'][item['event_id']]['prices_adjusted']
    rows=opening('A');rows['A'].update(corporate_action_pending=True,share_unit_changed=True,
        corporate_action_check={'schema_version':MARKET_CHECK,'date':E,'effect_revisions':[item['revision_id']],
            'unresolved':False,'source_refs':['raw-dividend'],'coverage_complete':True,'unresolved_issue_ids':[]})
    before=deepcopy(rows);cleared=corporate.opening_after_actions(data,state,E,rows)
    assert cleared['A']['corporate_action_pending'] is False and cleared['A']['share_unit_changed'] is False
    assert rows==before
    assert cleared['A']['corporate_action_settlement']['registration_ids']==[corporate._registration_id('account',item['event_id'])]


def test_skipping_one_old_event_does_not_hide_same_security_ex_day_event(tmp_path):
    store=Store(tmp_path);initial=fresh(store);published=execution.publish_plan(store,draft(initial,buys=[buy()]),business_event_id='two-events')
    old=old_action();current=action();result=corporate.process(store,dataset([old,current]),'account',E,phase='before_open')
    state=execution.get_account(store,'account')
    assert any(x.get('status')=='no_account_effect' and x['event_id']==old['event_id'] for x in result)
    assert old['event_id'] not in state['corporate_rights'] and current['event_id'] in state['corporate_rights']
    assert state['active_plans'][published['plan_id']]['orders'][0]['status']=='cancelled'
