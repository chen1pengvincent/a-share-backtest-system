"""Synthetic counterexamples for separately dated consideration shares."""
from copy import deepcopy
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from tests.test_corporate_model import (C, E, DAYS, SID, lot, event, make_engine,
    register, replace_holdings, synthetic_rules)
from lqw.share_transfer import VERSION, terms_hash, validate_transfer
from lqw.v04_corporate_ledger import _adjust_orders
from lqw import data_integrity as D


def transfer(**changes):
    value = dict(schema_version=VERSION, event_id='transfer', kind='share_transfer', security_id=SID,
        record_date=DAYS[1], entitlement_date=DAYS[3], share_available_date=DAYS[4],
        shares_per_old_share='0.5', tax_treatment='issuer_exempt',
        implementation_announcement_date=DAYS[2], source_refs=['original-proof'],
        sources=[{'id':'original-proof'}])
    value.update(changes)
    value['terms_sha256'] = terms_hash(value)
    return value


def subject(tmp_path, *, lots=None, transfers=None, distributions=None, mode='none'):
    engine = make_engine(tmp_path, mode=mode, lots=lots, events=[])
    path = tmp_path/'data/corporate.json'
    path.write_text(json.dumps(dict(distributions=distributions or [], issues=[],
        share_transfers=transfers if transfers is not None else [transfer()])))
    engine.corporate = E.Corporate(engine.panel)
    return engine


@pytest.mark.parametrize('mode',['none','jq'])
def test_separate_dates_no_cash_or_price_rebasing(tmp_path,mode):
    engine = subject(tmp_path,mode=mode)
    register(engine)
    state,changes=engine._corporate_pass(DAYS[2],None)
    assert sum(l['quantity'] for l in state['lots'])==1000 and not changes['bonus']
    state,changes=engine._corporate_pass(DAYS[3],None)
    assert sum(l['quantity'] for l in state['lots'])==1500
    assert state['cash']=='5000.00'
    extra=next(l for l in state['lots'] if l['lot_id']!='original')
    assert extra['cost']=='0.00' and extra['sellable_date']==DAYS[4]
    assert changes['bonus'][0]['event_kind']=='share_transfer'
    assert changes['bonus'][0]['entitlement_date']==DAYS[3]
    assert changes['bonus'][0]['profile']=='issuer_exempt_share_transfer'
    assert engine.corporate.ex_date_events(DAYS[3])==[]
    assert SID not in engine.corporate.by_security
    assert engine._corporate_reconciled[DAYS[3]]=={}
    state,again=engine._corporate_pass(DAYS[3],None)
    assert not again['bonus'] and sum(l['quantity'] for l in state['lots'])==1500


def test_later_capital_conversion_uses_augmented_record_holdings(tmp_path):
    capital=event(event_id='capital',record_date=DAYS[3],ex_date=DAYS[4],
        cash_gross_per_share='0',bonus_ratio='2.5')
    engine=subject(tmp_path,distributions=[capital]);register(engine)
    engine._corporate_pass(DAYS[3],None)
    engine._register_corporate_rights(DAYS[3],None)
    state,changes=engine._corporate_pass(DAYS[4],None)
    assert sum(l['quantity'] for l in state['lots'])==5250
    assert changes['bonus'][0]['shares']==3750 and state['cash']=='5000.00'


def test_selling_old_position_does_not_transfer_its_registered_rights(tmp_path):
    engine=subject(tmp_path);register(engine)
    replace_holdings(engine,DAYS[2],[lot('new-buyer',quantity=200,bought=DAYS[2])])
    state,changes=engine._corporate_pass(DAYS[3],None)
    assert sum(l['quantity'] for l in state['lots'])==700
    assert changes['bonus'][0]['shares']==500
    assert changes['bonus'][0]['created_lots'][0]['parent_lot_id']=='original'


def test_new_buyer_without_registered_shares_has_no_entitlement(tmp_path):
    engine=subject(tmp_path,lots=[]);register(engine)
    replace_holdings(engine,DAYS[2],[lot('new-buyer',quantity=200,bought=DAYS[2])])
    state,changes=engine._corporate_pass(DAYS[3],None)
    assert sum(l['quantity'] for l in state['lots'])==200 and not changes['bonus']


def test_seeded_account_cannot_skip_record_date(tmp_path):
    engine=subject(tmp_path)
    with pytest.raises(ValueError,match='缺少登记日持仓记录'):
        engine._corporate_pass(DAYS[3],None)


def test_fractional_entitlement_is_not_silently_floored(tmp_path):
    engine=subject(tmp_path,lots=[lot(quantity=101)]);register(engine)
    with pytest.raises(ValueError,match='零碎股'):
        engine._corporate_pass(DAYS[3],None)


def test_buy_order_unchanged_and_full_sell_obligation_gets_new_shares():
    buy=dict(order_id='buy',side='buy',security_id=SID,status='pending',quantity=300,
        reference_price='10',reserve='3305')
    sell=dict(order_id='sell',side='sell',security_id=SID,status='pending',quantity=1000,
        lot_id='original',execution_config={})
    state={'active_plans':{'p':{'orders':[buy]}},'pending_sells':{'sell':sell}}
    original=deepcopy(buy)
    action=C.action_terms(C.share_transfer(transfer(),{SID:0}))
    _adjust_orders(state,action,{'original':dict(original_quantity=1000,retained_quantity=1000,
        bonus_quantity=500,bonus_lot_id='extra')},{'date':DAYS[3]})
    assert buy==original
    children=[v for k,v in state['pending_sells'].items() if k!='sell']
    assert len(children)==1 and children[0]['lot_id']=='extra' and children[0]['quantity']==500


@pytest.mark.parametrize('mutation',[
    lambda e:e.update(entitlement_date=e['record_date']),
    lambda e:e.update(share_available_date=e['record_date']),
    lambda e:e.update(implementation_announcement_date=e['entitlement_date']),
    lambda e:e.update(shares_per_old_share=None),
    lambda e:e.update(shares_per_old_share='NaN'),
    lambda e:e.update(shares_per_old_share='-0.5'),
    lambda e:e.update(ex_date=DAYS[3]),
    lambda e:e.update(tax_treatment='guessed_exempt'),
])
def test_incomplete_or_contradictory_terms_rejected(mutation):
    value=transfer();mutation(value);value['terms_sha256']=terms_hash(value)
    with pytest.raises(ValueError):validate_transfer(value,{SID})


def test_changed_ratio_and_duplicate_economic_event_rejected(tmp_path):
    value=transfer();value['shares_per_old_share']='0.4'
    with pytest.raises(ValueError,match='指纹'):validate_transfer(value)
    with pytest.raises(ValueError,match='重复'):
        subject(tmp_path,transfers=[transfer(),transfer(event_id='another-id')])


def evidence_gate(tmp_path, *, record_visible=None, terms_visible=None, claimed_ratio='0.5'):
    value=transfer(source_refs=['record','terms'],sources=[dict(id='record',verified_claims={'record_date':DAYS[1]}),
        dict(id='terms',verified_claims={'shares_per_old_share':claimed_ratio})])
    original=tmp_path/'proof.txt';original.write_text('synthetic source; not an issuer original')
    records={}
    for ref,proves,visible in [('record',('record_date',),record_visible or DAYS[0]+'T23:59:59+08:00'),
        ('terms',('entitlement_date','share_available_date','shares_per_old_share','tax_treatment',
                  'implementation_announcement_date'),terms_visible or DAYS[2]+'T23:59:59+08:00')]:
        records[ref]=D.EvidenceRecord(evidence_id=ref,source_type='issuer_announcement',original_url=None,
            local_path=str(original),sha256=D.sha256(original),acquired_at='2026-11-20T00:00:00+00:00',
            published_at=None,earliest_visible_at=visible,security_ids=(SID,),event_ids=('transfer',),
            proves=proves,not_certified=('account_allocation',))
    gate=D.DataQualityGate(SimpleNamespace(),execution_config={'corporate_profile':'legacy_research_gross'})
    plan=SimpleNamespace(requirement=SimpleNamespace(point_in_time_mode='latest_exploration'))
    gate._check_event_evidence(plan,value,records)
    return list(gate.groups.values()),gate


def test_record_proof_and_later_implementation_proof_use_separate_clocks(tmp_path):
    findings,gate=evidence_gate(tmp_path)
    assert not findings and gate.counters['corporate_public_fields_verified']==6


@pytest.mark.parametrize('change',[
    {'record_visible':DAYS[2]+'T00:00:00+08:00'},
    {'terms_visible':DAYS[3]+'T10:00:00+08:00'},
    {'claimed_ratio':'0.4'},
])
def test_late_or_wrong_version_evidence_rejected(tmp_path,change):
    findings,_=evidence_gate(tmp_path,**change)
    assert any(v['kind'] in {'historical_visibility_unproven','evidence_claim_value_mismatch'} for v in findings)
