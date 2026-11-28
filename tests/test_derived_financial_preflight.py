from dataclasses import replace
import numpy as np
import pytest

from lqw.data_integrity import DataQualityGate, DataRequirementPlanner, infer_requirement
from test_data_integrity import make_fixture, spec_fixture


def columns():
    return dict(pb_financial=np.array([np.nan, 10., np.nan, np.nan, 10., 10., -10.]),
        parent_equity=np.array([100., 100., 100., 100., 100., 100., 0.]),
        other_equity_instruments=np.array([np.nan, 0., 100., 0., 0., np.nan, 100.]),
        total_mv=np.full(7, 1000.), financial_pb_observed=np.ones(7),
        other_equity_blank_assumed_zero=np.array([0, 0, 0, 0, 1, 0, 0]))


def test_missing_inputs_and_assumed_zero_cannot_qualify_as_valid_pb():
    # Missing component, explicit zero, defined zero denominator, missing result,
    # old assumed zero, a fabricated finite result, and negative equity.
    assert DataQualityGate._bad(columns(), 'pb_financial').tolist() == [True, False, False, True, True, True, False]


@pytest.mark.parametrize('field', ['parent_equity','other_equity_instruments','total_mv'])
def test_missing_dependency_column_is_detected(field):
    array = columns()
    del array[field]
    assert DataQualityGate._bad(array, 'pb_financial').all()


def test_components_are_checked_only_when_the_strategy_needs_them():
    array = columns()
    assert not DataQualityGate._bad(array, 'parent_equity').any()
    assert DataQualityGate._bad(array, 'other_equity_instruments').tolist() == [True, False, False, False, True, True, False]


def test_legitimate_provider_undefined_pe_remains_nullable():
    array = dict(pe_ttm=np.array([np.nan, np.nan, 10.]),daily_basic_observed=np.array([1,0,1]))
    assert DataQualityGate._bad(array, 'pe_ttm').tolist() == [False, True, False]


@pytest.mark.parametrize('access', ['current', 'history'])
def test_actual_preflight_loads_derived_dependencies_and_finds_missing_values(tmp_path, access):
    panel = make_fixture(tmp_path)
    n = len(panel.arrays['sid'])
    panel.arrays.update(pb_financial=np.full(n,10.),parent_equity=np.full(n,100.),
        other_equity_instruments=np.zeros(n),total_mv=np.full(n,1000.),
        financial_pb_observed=np.ones(n),other_equity_blank_assumed_zero=np.zeros(n))
    spec = spec_fixture()
    expression = "context['current'].get('S1').get('pb_financial')" if access=='current' else "context['history']['S1'][-1].get('pb_financial')"
    spec.update(kind='python',source="def evaluate(context, parameters, state):\n    value="+expression+"\n    return {'candidates': [], 'state': {}}\n")
    requirement = infer_requirement(spec, panel.calendar[1], panel.calendar[2])
    assert access+'.pb_financial' in requirement.required_fields
    # Exercise the gate's rolling-window scan with this six-session fixture.
    # Python's normal 80-session warmup is covered by requirement tests.
    requirement = replace(requirement, lookback_window=2)
    plan = DataRequirementPlanner(panel).plan(requirement)
    assert DataQualityGate(panel).run(plan)['passed']
    missing = (panel.arrays['sid']==0)&(panel.arrays['date']==1)
    panel.arrays['other_equity_instruments'][missing] = np.nan
    panel.arrays['pb_financial'][missing] = np.nan
    report = DataQualityGate(panel).run(plan)
    assert not report['passed']
    assert any(sample.get('field')==access+'.pb_financial' for group in report['findings'] for sample in group['samples'])
