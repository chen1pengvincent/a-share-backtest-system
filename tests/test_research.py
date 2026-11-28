from datetime import date, timedelta
import importlib.util
import math
import unittest
from unittest.mock import patch
from lqw.research import ResearchError, _joint_bootstrap, compare_returns, make_label_ends, rolling_splits


def days(start, end):
    current = date.fromisoformat(start)
    stop = date.fromisoformat(end)
    out = []
    while current <= stop:
        if current.weekday() < 5:
            out.append(current.isoformat())
        current += timedelta(days=1)
    return out


def inputs(n=300):
    dates = days('2016-01-01', '2018-12-31')[:n]
    baseline = [{'date': day, 'return': 0.0} for day in dates]
    candidate = [{'date': day, 'return': 0.0005 + 0.004 * math.sin(index / 9)} for index, day in enumerate(dates)]
    protocol = {'candidate_family': ['c'], 'bootstrap_samples': 99,
                'accounting_validated': True, 'time_series_assumptions_confirmed': True}
    return protocol, baseline, {'c': candidate}


class CalendarContracts(unittest.TestCase):
    def test_first_test_is_2016_and_end_labels_purged(self):
        dates = days('2012-01-01', '2017-12-31')
        ends = make_label_ends(dates, 5)
        folds = rolling_splits(dates, ends)
        self.assertEqual([fold['test_year'] for fold in folds], [2016, 2017])
        self.assertEqual(folds[0]['ranges']['train'], ('2012-01-01', '2015-01-01'))
        self.assertNotIn('2014-12-31', folds[0]['train'])
        self.assertIn('2014-12-31', folds[0]['purged']['train'])
        self.assertFalse(set(folds[0]['test']) & set(folds[1]['test']))
        self.assertIn(dates[-1], folds[-1]['purged']['test'])

    def test_purge_uses_real_end_not_nominal_horizon(self):
        dates = days('2012-01-01', '2016-12-31')
        ends = {day: day for day in dates}
        ends['2014-06-02'] = '2015-02-01'
        folds = rolling_splits(dates, ends)
        self.assertIn('2014-06-02', folds[0]['purged']['train'])

    def test_incomplete_training_year_not_full_fold(self):
        dates = days('2012-06-01', '2016-12-31')
        self.assertEqual(rolling_splits(dates, {day: day for day in dates}), [])

    def test_two_endpoint_rows_do_not_forge_complete_years(self):
        dates = [day for year in range(2012, 2017) for day in (f"{year}-01-02", f"{year}-12-30")]
        self.assertEqual(rolling_splits(dates, {day: day for day in dates}), [])

    def test_unknown_label_end_not_guessed(self):
        dates = days('2012-01-01', '2016-12-31')
        with self.assertRaisesRegex(ResearchError, 'LABEL_END_COVERAGE_MISMATCH'):
            rolling_splits(dates, {})

    def test_horizon_one_means_next_trading_close(self):
        dates = ['2024-01-05', '2024-01-08', '2024-01-09']
        self.assertEqual(make_label_ends(dates, 1), {'2024-01-05': '2024-01-08', '2024-01-08': '2024-01-09', '2024-01-09': None})

    def test_family_missing_member_is_not_silently_dropped(self):
        protocol, baseline, candidates = inputs()
        protocol['candidate_family'].append('missing')
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'CANDIDATE_FAMILY_INCOMPLETE_OR_UNFROZEN')

    def test_common_dates_missing_blocks_instead_of_intersection(self):
        protocol, baseline, candidates = inputs()
        candidates['c'].pop(10)
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'COMMON_DATES_INCOMPLETE')

    def test_assumptions_and_ledger_required(self):
        protocol, baseline, candidates = inputs()
        protocol.pop('accounting_validated')
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'ACCOUNTING_NOT_VALIDATED')
        protocol['accounting_validated'] = True
        protocol.pop('time_series_assumptions_confirmed')
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'TIME_SERIES_ASSUMPTIONS_NOT_CONFIRMED')

    def test_nonfinite_duplicate_missing_block(self):
        for corrupt in (float('nan'), float('inf'), None, True, -2):
            protocol, baseline, candidates = inputs()
            candidates['c'][0]['return'] = corrupt
            self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'RETURN_MISSING_OR_NONFINITE')
        protocol, baseline, candidates = inputs()
        candidates['c'][1]['date'] = candidates['c'][0]['date']
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'DUPLICATE_RETURN_DATE')

    def test_sample_guard_is_not_relaxed(self):
        protocol, baseline, candidates = inputs(251)
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'INSUFFICIENT_OBSERVATIONS')

    def test_unimplemented_split_fields_are_not_silently_ignored(self):
        for field in ('split', 'training', 'test_period'):
            protocol, baseline, candidates = inputs()
            protocol[field] = {'requested': 'rolling'}
            result = compare_returns(protocol, baseline, candidates)
            self.assertEqual(result['reason'], 'UNSUPPORTED_PROTOCOL_FIELD')
            self.assertFalse(result['significance_available'])

    def test_fixed_test_semantics_and_alias_budget_cannot_conflict(self):
        protocol, baseline, candidates = inputs()
        protocol['metric'] = 'sharpe'
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'PROTOCOL_CONTRACT_MISMATCH')
        protocol.pop('metric')
        protocol['resamples'] = 9999
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'BOOTSTRAP_BUDGET_CONFLICT')


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('numpy', 'arch', 'statsmodels')), 'statistics dependencies not installed')
class BootstrapContracts(unittest.TestCase):
    def test_centering_direction_add_one_and_complete_holm_independent_oracle(self):
        import numpy as np
        class KnownBootstrap:
            def __init__(inner, block_length, matrix, seed):
                np.testing.assert_allclose(matrix, [[-2, -4], [2, 4]])
            def bootstrap(inner, samples):
                self.assertEqual(samples, 3)
                for matrix in ([[2, 4], [2, 4]], [[-2, -4], [-2, -4]], [[-2, -4], [2, 4]]):
                    yield ((np.array(matrix),), {})
        with patch('arch.bootstrap.StationaryBootstrap', KnownBootstrap):
            result = _joint_bootstrap(np.array([[-1., -2.], [3., 6.]]), block_length=20, samples=3, seed=1, alpha=0.05)
        # One of three centered means exceeds observation; (1+1)/(3+1)=.5.
        self.assertEqual(result['tail_counts'], [1, 1])
        self.assertEqual(result['raw_p'], [0.5, 0.5])
        self.assertEqual(result['holm_p'], [1.0, 1.0])
        self.assertEqual(result['reject'], [False, False])

    def test_real_library_joint_columns_and_determinism(self):
        protocol, baseline, candidates = inputs()
        protocol['candidate_family'] = ['c', 'scaled']
        candidates['scaled'] = [{'date': row['date'], 'return': row['return'] * 2} for row in candidates['c']]
        result = compare_returns(protocol, baseline, candidates)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result, compare_returns(protocol, baseline, candidates))
        self.assertEqual(result['candidates'][0]['raw_p'], result['candidates'][1]['raw_p'])
        self.assertEqual(len(result['candidates'][0]['sensitivity']), 2)
        self.assertGreaterEqual(result['candidates'][0]['holm_p'], result['candidates'][0]['raw_p'])

    def test_extreme_finite_returns_cannot_generate_false_small_p(self):
        protocol, baseline, candidates = inputs()
        for index, row in enumerate(candidates['c']):
            row['return'] = 1e308 if index % 2 else 1e307
        result = compare_returns(protocol, baseline, candidates)
        self.assertEqual(result['status'], 'blocked')
        self.assertEqual(result['reason'], 'NUMERICAL_SCALE_UNSUPPORTED')
        self.assertNotIn('candidates', result)

    def test_degenerate_difference_is_not_p_zero(self):
        protocol, baseline, candidates = inputs()
        for row in candidates['c']:
            row['return'] = .01
        self.assertEqual(compare_returns(protocol, baseline, candidates)['reason'], 'DEGENERATE_DIFFERENCE')
