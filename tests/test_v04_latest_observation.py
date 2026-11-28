from copy import deepcopy

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import Store
from lqw.v04_inputs import Dataset, input_manifest
from lqw import v04_execution as execution, v04_service as service
from test_v04_availability import data, observed, DAY
from test_v04_execution import rule, config


NEXT='2025-06-03'
ACQUIRED='2026-10-24T08:00:00+08:00'


def inputs():
    source=data(**observed(ACQUIRED));source['evidence_kind']='latest_series'
    row=source['bars'][0]
    row['rule']=rule()
    row['next_session']={'execute_date':NEXT, 'reference_price':'10','upper_price':'11','lower_price':'9','rule':rule()}
    dataset=Dataset(source);context=dataset.context(DAY)
    manifest=input_manifest(context)
    market=service.signal_market(dataset,context,service.test_strategy(),NEXT)
    return manifest, market


def test_later_actual_download_can_support_explicit_latest_exploration_without_backdating(tmp_path):
    manifest, market=inputs()
    before=deepcopy((manifest,market))
    account=execution.create_account(Store(tmp_path),account_id='historical',initial_cash='10000',
        execution_config=config(),strategy_family_id='fixture',evidence='latest_exploration',mode='historical_replay')
    draft=execution.freeze_plan(account,signal_date=DAY,execute_date=NEXT,
        buys=[{'security_id':'A','target_weight':'0.5','reason':'fixed historical exploration'}],sells=[],
        market_by_sid=market,strategy_version='v1',exit_version='v1',input_manifest=manifest)
    assert len(draft['orders'])==1 and draft['orders'][0]['quantity']==500
    assert (manifest,market)==before
    assert market['A']['known_at']==ACQUIRED and market['A']['source_ref']=='raw-sha'
    assert manifest['sources'][0]['acquired_at']==ACQUIRED and 'published_at' not in manifest['sources'][0]


@pytest.mark.parametrize('kind,mode',[('recorded','historical_replay'),('historical_reconstruction','historical_replay'),('latest_exploration','live'),('recorded','live')])
def test_other_evidence_and_formal_modes_cannot_borrow_exploration(kind,mode):
    manifest,_=inputs();manifest['evidence_type']=kind
    with pytest.raises(ResearchBlocked):execution._input_contract(manifest,DAY,mode)


@pytest.mark.parametrize('attack',['future_publication','wrong_source','wrong_time','missing_validation','announcement_role','no_policy'])
def test_manifest_exception_does_not_cover_future_announcements_or_false_observations(attack):
    manifest,_=inputs();source=manifest['sources'][0]
    if attack=='future_publication':source['published_at']=ACQUIRED
    if attack=='wrong_source':source['availability_evidence']['source_ref']='other'
    if attack=='wrong_time':source['availability_evidence']['available_no_later_than']='2025-01-01T01:00:00+08:00'
    if attack=='missing_validation':source.pop('validated_at')
    if attack=='announcement_role':source['role']='corporate_coverage'
    if attack=='no_policy':manifest.pop('availability_policy')
    with pytest.raises(ResearchBlocked):execution._input_contract(manifest,DAY,'historical_replay')


@pytest.mark.parametrize('attack',['no_assumption','wrong_source','wrong_known_at','missing_validation','actual_publication','not_exploration'])
def test_market_future_time_requires_exact_download_proof_and_exploration(attack):
    _,market=inputs();row=market['A']
    if attack=='no_assumption':row.pop('known_at_assumption')
    if attack=='wrong_source':row['source_ref']='other'
    if attack=='wrong_known_at':row['known_at']='2026-10-25T08:00:00+08:00'
    if attack=='missing_validation':row.pop('validated_at')
    if attack=='actual_publication':row['published_at']=ACQUIRED
    try:result=execution._market_known(row,execution._cutoff(DAY),'historical_replay',attack!='not_exploration')
    except ResearchBlocked:return
    assert result=='market_published_after_freeze'
