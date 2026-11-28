"""Independent replay checks for derived diagnostics as well as complete rows."""
from copy import deepcopy

from lqw.store import Store
from lqw.v04_inputs import Dataset
from lqw import v04_service as service
from lqw.v04_replay import compare_full_backtest


def test_same_complete_samples_do_not_hide_changed_time_split_diagnostic(tmp_path):
    store = Store(tmp_path)
    dataset = Dataset(service.demo_dataset())
    study = service.templates()['study_template'] | {'end_date': dataset.calendar[28],
        'split': {'train_end': dataset.calendar[22], 'validation_start': dataset.calendar[25]}}
    spec = service.test_strategy('momentum')
    spec['factor_layers'] = [{'factor': {'name': 'price', 'kind': 'field', 'field': 'close', 'window': 1, 'price_basis': 'raw'}, 'uses': ['display']}]
    original = service.backtest(store, dataset, spec, study, account_id='independent-original')
    changed = deepcopy(original)
    diagnostic = changed['strategy_factor_diagnostics'][0]['time_split']['training_diagnostics']
    assert diagnostic['mean_rank_ic'] is not None
    diagnostic['mean_rank_ic'] = 999
    compared = compare_full_backtest(store, original, changed)
    assert compared['metrics'] and compared['daily_decisions'] and compared['layer_0.rows']
    assert not all(compared.values()), 'Changed saved training diagnostics must make replay unequal'
