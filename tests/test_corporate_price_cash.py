"""Differential cash affects prices; shareholder cash and tax use actual payout."""
from copy import deepcopy
from decimal import Decimal as D
from pathlib import Path
import sys
import json
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'audit/rebuild'))
import corporate_model as C
from lqw import v04_corporate as corporate, v04_execution as execution
from lqw.contracts import ResearchBlocked
from lqw.data_integrity import DataQualityGate
from test_corporate_model import event,make_engine,register,DAYS,SID,market_engine,publish,lot,FixtureRules,synth
from test_corporate_model import E as engine_module
from test_v04_corporate_actions import action
from test_daily_verified_workflow import workflow


def reviewed_action(cash='.8',price='.7915',bonus='0',price_bonus='0'):
    item=action(cash_div_tax=cash,stk_div=bonus,stk_co_rate=bonus,
        div_listdate='20261026' if D(bonus) else None)
    item.update(price_cash_per_share=price,price_share_change_ratio=price_bonus)
    item['revision_id']=corporate._action_revision(item)
    return item


@pytest.mark.parametrize('cash,price,bonus,price_bonus,close,reference',[
    ('.8','.7915','0','0','7.44','6.65'),
    ('.7','.6926','0','0','7.44','6.75'),
    ('.622','.612','0','0','6.08','5.47'),
    ('.7','.6957018','.2','.1987719','25.28','20.51')])
def test_source_amounts_have_separate_quote_and_quantity_effects(cash,price,bonus,price_bonus,close,reference):
    item=reviewed_action(cash,price,bonus,price_bonus)
    corporate.validate_actions([item],{'A':{}})
    parsed=C.distribution(item,0)
    assert parsed['cash']==D(cash) and parsed['price_cash']==D(price)
    assert parsed['bonus']==D(bonus)
    terms=corporate.mechanical_reference([item],close,tick='.01',up_ratio='.1',down_ratio='.1')
    assert D(terms['reference_price'])==D(reference)
    assert D(terms['corporate_quantity_factor'])==1+D(bonus)
    altered=deepcopy(item);altered['price_cash_per_share']=cash
    assert corporate._action_revision(altered)!=item['revision_id']


@pytest.mark.parametrize('value',[None,'','NaN','Infinity','-.1'])
def test_explicit_unknown_or_invalid_quote_cash_is_not_replaced_with_dividend(value):
    item=reviewed_action(price=value)
    with pytest.raises(ResearchBlocked):corporate.validate_actions([item],{'A':{}})
    with pytest.raises(ValueError):C.distribution(item,0)


@pytest.mark.parametrize('mode,expected',[('jq','5640'),('none','5800')])
def test_cash_entitlement_and_tax_do_not_use_quote_cash(tmp_path,mode,expected):
    item=event(cash_gross_per_share='.8',bonus_ratio='0',price_cash_per_share='.7915')
    engine=make_engine(tmp_path,events=[item],mode=mode)
    register(engine);_,changes=engine._corporate_pass(DAYS[3],None)
    state,_=engine._corporate_pass(DAYS[4],None)
    assert D(state['cash'])==D(expected)
    assert sum(l['quantity'] for l in state['lots'])==1000
    assert changes['cash'][0]['gross']=='800.00'
    assert changes['cash'][0]['cash_gross_per_share']=='0.8'


def test_actual_order_keeps_quote_cash_and_dividend_separate(tmp_path,monkeypatch):
    monkeypatch.setattr(engine_module,'RuleResolver',FixtureRules)
    item=event(ex_date=DAYS[2],implementation_announcement_date=DAYS[0],cash_gross_per_share='.8',
        price_cash_per_share='.7915',bonus_ratio='0')
    bars=[synth.bar(day,7.44,7.44,7.44,7.44,prev_close=7.44) for day in DAYS]
    bars[2]=synth.bar(DAYS[2],6.65,6.65,6.65,6.65,prev_close=6.65,corporate_action_pending=1)
    engine=market_engine(tmp_path,events=[item],bars=bars,lots=[lot()])
    register(engine);plan=publish(engine,1,buy=True)
    assert D(plan['orders'][0]['reference_price'])==D('6.65')
    state,changes=engine._corporate_pass(DAYS[2],None)
    assert D(state['cash'])==D('100640')
    effective=next(iter(state['active_plans'].values()))['orders'][0]
    assert effective['quantity']==plan['orders'][0]['quantity']
    assert D(effective['reference_price'])==D('6.65')
    result=execution.execute_open(engine.store,engine.account_id,DAYS[2],engine.opening_market(2,[SID]),business_event_id='price-cash-open')
    assert D(result['fills'][0]['fill_price'])==D('6.65')


def test_halted_opening_mark_uses_quote_cash_not_actual_payout(tmp_path):
    from test_v04_execution import rule
    engine=make_engine(tmp_path,events=[event(cash_gross_per_share='.8',bonus_ratio='0',price_cash_per_share='.7915')])
    engine._last_close={SID:'7.44'};engine._last_close_dates={SID:DAYS[1]}
    assert engine._opening_marks(DAYS[3],{SID:{'suspended':True,'rule':rule(),'close':'999'}})[SID]=='6.65'


def test_quote_cash_requires_its_own_source_claim_even_without_share_change():
    item=reviewed_action()
    assert 'price_cash_per_share' in DataQualityGate._required_event_claims(item,'joinquant_fixed20')


def test_absent_quote_field_preserves_ordinary_dividend_semantics():
    item=action(cash_div_tax='.8')
    parsed=C.distribution(item,0)
    assert parsed['price_cash']==parsed['cash']==D('.8')
    assert 'price_cash_per_share' not in C.action_terms(parsed)
    terms=corporate.mechanical_reference([item],'7.44',tick='.01',up_ratio='.1',down_ratio='.1')
    assert D(terms['reference_price'])==D('6.64')


def test_late_review_cannot_rewrite_a_price_adjustment_already_applied(tmp_path):
    from lqw.store import Store
    from test_v04_corporate_actions import account,dataset,check_journal
    from test_v04_execution import T,E
    store=Store(tmp_path);account(store,cash='5000')
    old=reviewed_action();data=dataset([old])
    corporate.process(store,data,'account',T,phase='after_close')
    corporate.process(store,data,'account',E,phase='before_open')
    assert execution.get_account(store,'account')['corporate_rights'][old['event_id']]['prices_adjusted']
    changed=deepcopy(old);changed['price_cash_per_share']='.79'
    changed['revision_id']=corporate._action_revision(changed)
    corporate.process(store,dataset([changed]),'account',E,phase='before_open')
    blocked=execution.get_account(store,'account');assert blocked['corporate_blocks']
    with pytest.raises(ResearchBlocked,match='除息报价已经处理'):
        corporate.review_action(store,'account',action=changed,review_ids=list(blocked['corporate_blocks']),
            evidence={'reason':'Changed price formula after adjustment','source_refs':old['source_refs']},
            effective_date=E,business_event_id='late-price-review')
    assert execution.get_account(store,'account')==blocked
    assert check_journal(store)['status']=='verified'


def test_independent_daily_verifier_uses_price_cash_for_halted_stock(workflow):
    import numpy as np
    from test_data_integrity import distribution
    from test_daily_verified_workflow import run,verify,ROOT
    args,data,out=workflow
    args[1]=str(ROOT/'audit/rebuild/run_backtest.py')
    strategy=Path(args[args.index('--strategy')+1]);spec=json.loads(strategy.read_text())
    spec['exit']['max_hold_days']=63;strategy.write_text(json.dumps(spec))
    event=distribution(record_date='2020-01-06',ex_date='2020-01-07',pay_date='2020-01-07',
        cash_gross_per_share='.2',price_cash_per_share='.19',bonus_ratio='0')
    (data/'corporate.json').write_text(json.dumps(dict(distributions=[event],issues=[],share_exchanges=[])))
    with np.load(data/'bars.npz') as source:arrays={key:source[key] for key in source.files}
    chosen=(arrays['sid']==0)&(arrays['date']==4);arrays['suspended'][chosen]=1
    for field in ('open','high','low','close'):arrays[field][chosen]=0
    np.savez_compressed(data/'bars.npz',**arrays)
    result=run(args);assert result.returncode==0,result.stdout+result.stderr
    daily=[json.loads(line) for line in (out/'daily-run.jsonl').read_text().splitlines()]
    halted=next(d for d in daily if d['date']=='2020-01-07')
    assert D(halted['valuation_prices']['S1']['price'])==D('.81')
    actions=[json.loads(line) for line in (out/'corporate-run.jsonl').read_text().splitlines()]
    paid=next(c for day in actions for c in day.get('cash',[]))
    assert D(paid['gross'])==D('400')  # 2,000 shares * actual .20 dividend.
    checked=verify(out,data)
    assert {row['check'] for row in checked['checks'] if not row['ok']}=={'formal_preflight'}
