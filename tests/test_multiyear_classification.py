"""Equivalent numeric spelling is baseline; actual changes remain separate."""
from copy import deepcopy
import json
import pytest
from lqw.contracts import ResearchBlocked
from lqw.multiyear_contract import make_contract, check_spec, BASE_CASH, ALT_CASH
from tests.market_bundle_fixture import build, SID


def inputs(tmp_path):
    root=build(tmp_path/'input')
    plan=json.loads((root/'plan.json').read_bytes())
    plan['strategy']['weights'][SID]='.95'
    contract=make_contract(plan)
    spec={**deepcopy(plan['account']), 'strategy':deepcopy(plan['strategy']),
          'start_date':plan['dates']['evaluation_start'],'end_date':plan['dates']['evaluation_end'],
          'decision_time':'21:30','cash_payment_timing':BASE_CASH}
    return contract,spec


def test_ui_numeric_spelling_preserves_baseline_without_rewriting_input(tmp_path):
    contract,spec=inputs(tmp_path)
    spec['strategy']['weights'][SID]='0.9500'
    spec.update(initial_cash='1000000.00',commission_rate='.00030',minimum_commission='5.0',
                slippage_bps='0.00',max_participation='.010')
    before=deepcopy(spec)
    result=check_spec(contract,spec)
    assert result['classification']=='baseline_parameters'
    assert result['parameter_changes']=={}
    assert spec==before and contract['plan']['strategy']['weights'][SID]=='.95'


@pytest.mark.parametrize('key,value', [('initial_cash','1000000.01'),('commission_rate','.00030001'),
    ('minimum_commission','5.01'),('slippage_bps','.01'),('max_participation','.010001'),
    ('cash_payment_timing',ALT_CASH),('decision_time','21:31'),('extra_key',None)])
def test_real_parameter_changes_stay_exploratory(tmp_path,key,value):
    contract,spec=inputs(tmp_path);spec[key]=value
    result=check_spec(contract,spec)
    assert result['classification']=='exploratory'
    assert key in result['parameter_changes']


def test_small_weight_change_not_rounded_back_to_baseline(tmp_path):
    contract,spec=inputs(tmp_path);spec['strategy']['weights'][SID]='.9500000000001'
    assert check_spec(contract,spec)['classification']=='exploratory'


@pytest.mark.parametrize('value',[True,None,'NaN','Infinity','not-a-number'])
def test_invalid_account_number_never_becomes_baseline(tmp_path,value):
    contract,spec=inputs(tmp_path);spec['initial_cash']=value
    with pytest.raises(ResearchBlocked):check_spec(contract,spec)
