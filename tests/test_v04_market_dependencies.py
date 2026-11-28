from copy import deepcopy

from lqw.store import Store, canonical
from lqw import v04_service as service
from test_v04_execution import account, buy, sell, draft, market, lot, E


def test_full_candidate_sequence_and_existing_obligations_remain_ledger_equivalent(tmp_path):
    state=account(Store(tmp_path),lots=[lot('held','H'),lot('exit','S')])
    state['pending_sells']['pending']={'security_id':'P','lot_id':'held','quantity':0}
    # Irrelevant cancelled orders still retained conservatively in the selection.
    state['active_plans']['old']={'execute_date':E,'status':'executed','orders':[{'security_id':'O','status':'cancelled'}]}
    state['frozen_days'][E]={'lots':[lot('baseline','B')], 'signal_date':'2026-10-22',
        'equity':'12000','cash':'10000','marks':{'B':'10'},'account_revision':state['revision']}
    buys=[buy('C'),buy('D'),buy('U')]; sells=[sell('exit')]
    full=market('H','S','P','O','B','C','D','U','UNUSED')
    ids=service._plan_market_ids(state,E,buys,sells)
    assert ids=={'H','S','P','O','B','C','D','U'}
    selected={sid:row for sid,row in full.items() if sid in ids}
    old=draft(state,buys,sells,full);new=draft(state,buys,sells,selected)
    old['request']['market_by_sid']=selected
    assert old==new
    assert len(canonical(new))<len(canonical(draft(state,buys,sells,full)))


def test_missing_dependencies_are_not_created_and_invalid_sell_stays_original_error(tmp_path):
    from lqw.contracts import ResearchBlocked
    import pytest
    state=account(Store(tmp_path),lots=[lot()])
    proposals=[buy('MISSING'),buy('B')]
    ids=service._plan_market_ids(state,E,proposals,[sell('invalid')])
    full=market('A','B','UNUSED');selected={sid:row for sid,row in full.items() if sid in ids}
    assert 'MISSING' not in selected
    for rows in (full,selected):
        with pytest.raises(ResearchBlocked) as error:draft(state,proposals,[sell('invalid')],rows)
        assert error.value.code=='v04_unknown_lot'
    old=draft(state,proposals,prices=full);new=draft(state,proposals,prices=selected)
    old['request']['market_by_sid']=selected
    assert old==new
