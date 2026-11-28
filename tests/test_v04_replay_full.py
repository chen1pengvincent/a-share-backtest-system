from copy import deepcopy

from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw import v04_service as service
from lqw.v04_objects import iter_daily_records, write_object, prepared_summary
from lqw.v04_replay import compare_full_backtest


def test_full_external_decisions_detect_same_returns_changed_tail_and_lot_binding(tmp_path):
    store = Store(tmp_path)
    raw = service.demo_dataset()
    data = Dataset(raw)
    service.save_dataset(store, raw)
    study = service.templates()['study_template'] | {'end_date': data.calendar[27]}
    spec = service.test_strategy('momentum')
    first = service.backtest(store, data, spec, study, account_id='first', stream_details=True)
    second = service.backtest(store, data, spec, study, account_id='second', stream_details=True)
    assert all(compare_full_backtest(store, first, second).values())
    duplicate = deepcopy(second)
    assert len(duplicate['fills']) >= 2
    duplicate['fills'][1]['fill_id'] = duplicate['fills'][0]['fill_id']
    assert compare_full_backtest(store, first, duplicate)['fills'] is False
    changed = deepcopy(second)
    records = list(iter_daily_records(store, second))
    records[-1]['evaluation']['candidate_trace'][-1]['reason'] = '同收益但候选理由被改动'
    ref = write_object(store, records[-1])
    changed['daily'][-1] = {**prepared_summary(records[-1]), 'record_ref': ref}
    compared = compare_full_backtest(store, first, changed)
    assert compared['metrics'] and compared['fills']
    assert compared['daily_decisions'] is False
    changed = deepcopy(second)
    records = list(iter_daily_records(store, second))
    row = next(r for r in records if len(r['evaluation'].get('exit_checks', [])) > 1)
    checks = row['evaluation']['exit_checks']
    checks[0]['lot_id'], checks[1]['lot_id'] = checks[1]['lot_id'], checks[0]['lot_id']
    index = next(i for i, saved in enumerate(changed['daily']) if saved['date'] == row['date'])
    changed['daily'][index] = {**prepared_summary(row), 'record_ref': write_object(store, row)}
    assert compare_full_backtest(store, first, changed)['daily_decisions'] is False


def test_factor_layer_full_samples_are_compared(tmp_path):
    store = Store(tmp_path)
    raw = service.demo_dataset(); data = Dataset(raw)
    study = service.templates()['study_template'] | {'end_date': data.calendar[24]}
    spec = service.test_strategy('momentum')
    spec['factor_layers'] = [{'factor': {'name': 'price', 'kind': 'field', 'field': 'close', 'window': 1, 'price_basis': 'raw'}, 'uses': ['display']}]
    first = service.backtest(store, data, spec, study, account_id='first')
    second = service.backtest(store, data, spec, study, account_id='second')
    assert all(compare_full_backtest(store, first, second).values())
    second['strategy_factor_diagnostics'][0]['rows'][-1]['factor_value'] = '-999'
    compared = compare_full_backtest(store, first, second)
    assert compared['metrics'] and compared['daily_decisions']
    assert compared['layer_0.rows'] is False
