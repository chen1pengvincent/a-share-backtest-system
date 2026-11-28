"""Counterexamples for fee bases and temporary gaps between listed markets."""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from lqw.contracts import ResearchBlocked
from lqw.data import historical_universe, write_snapshot, open_snapshot
from lqw.engine import Snapshot, run_backtest
from lqw.rules import RuleBook
from tests.test_engine import DAYS, snapshot, spec


class DatedBoundaryTests(unittest.TestCase):
    def test_explicit_sell_minimum_and_full_balance_exception(self):
        data = snapshot()
        data['rules'][0].update(buy_min=200, buy_step=1, sell_step=1, sell_min=200)
        rule = RuleBook(data['rules'], 'synthetic').at(DAYS[0], 'mock')
        for holding, quantity, accepted in ((250, 199, False), (150, 100, False),
                                            (150, 150, True), (201, 200, True),
                                            (1, 1, True), (250, 150, False)):
            self.assertEqual(rule.valid_quantity('sell', quantity, holding), accepted)
        self.assertFalse(rule.valid_quantity('buy', 199, 201))
        self.assertTrue(rule.valid_quantity('buy', 201, 201))
        result = run_backtest(spec({DAYS[0]: {'A': '1'}, DAYS[1]: {'A': '.204'}}, initial_cash='2500'), data)
        self.assertEqual([(o['side'], o['quantity']) for o in result['orders']], [('buy', 250)])
        self.assertEqual(result['equity_curve'][-1]['positions']['A'], 250)

    def test_execution_rechecks_new_sell_minimum_after_order_was_frozen(self):
        data = snapshot()
        first = data['rules'][0]
        first.update(buy_min=200, buy_step=1, sell_step=1, sell_min=1, effective_to=DAYS[1])
        second = deepcopy(first)
        second.update(id='new-minimum', effective_from=DAYS[2], effective_to=None, sell_min=200)
        data['rules'].append(second)
        result = run_backtest(spec({DAYS[0]: {'A': '1'}, DAYS[1]: {'A': '.204'}}, initial_cash='2500'), data)
        sell = next(o for o in result['orders'] if o['side'] == 'sell')
        self.assertEqual((sell['quantity'], sell['status'], sell['reason']), (199, 'rejected', 'quantity_rule'))
        self.assertEqual([(f['side'], f['quantity']) for f in result['fills']], [('buy', 250)])

    def test_missing_sell_minimum_preserves_old_step_and_full_odd_lot(self):
        rule = RuleBook(snapshot()['rules'], 'synthetic').at(DAYS[0], 'mock')
        for holding in (1, 99, 100, 150, 250, 1000):
            for desired in range(1, holding + 1):
                expected = desired if desired == holding else desired // 100 * 100
                self.assertEqual(rule.sell_quantity(desired, holding), expected)
                self.assertEqual(rule.valid_quantity('sell', desired, holding), desired % 100 == 0 or desired == holding)

    def transfer_data(self):
        data = snapshot()
        security = data['securities'][0]
        security['listing_intervals'] = [
            {'start': DAYS[0], 'end': DAYS[2], 'exchange': 'MOCK_A', 'board': 'mock'},
            {'start': DAYS[3], 'end': None, 'exchange': 'MOCK_B', 'board': 'other'},
        ]
        data['bars'] = [r for r in data['bars'] if r['date'] != DAYS[2]]
        second = deepcopy(data['rules'][0]); second.update(id='other-rule', board='other', buy_min=200)
        data['rules'].append(second)
        return data

    def test_gap_has_no_eligibility_or_fabricated_bar_in_memory_and_stream(self):
        data = self.transfer_data()
        view = Snapshot(data)
        self.assertEqual(historical_universe(data['securities'], DAYS[2]), [])
        self.assertFalse(view.active('A', DAYS[2]))
        self.assertEqual(view.rule('A', DAYS[3]).buy_min, 200)
        settings = spec({DAYS[3]: {'A': '0.5'}})
        in_memory = run_backtest(settings, data)
        with tempfile.TemporaryDirectory() as directory:
            written = write_snapshot(Path(directory), data)
            streamed = run_backtest(settings, open_snapshot(Path(directory), written['id']))
        self.assertEqual(in_memory['equity_curve'], streamed['equity_curve'])
        self.assertEqual(in_memory['fills'], streamed['fills'])
        self.assertEqual([r['date'] for r in in_memory['fills']], [DAYS[4]])

    def test_held_position_cannot_disappear_during_gap(self):
        with self.assertRaises(ResearchBlocked) as caught:
            run_backtest(spec(), self.transfer_data())
        self.assertEqual(caught.exception.code, 'delisting_settlement')

    def test_overlap_or_today_board_is_rejected(self):
        data = self.transfer_data()
        data['securities'][0]['listing_intervals'][1]['start'] = DAYS[1]
        with self.assertRaises(ResearchBlocked):
            Snapshot(data)
        data = self.transfer_data();data['bars'][0]['board'] = 'other'
        with self.assertRaises(ResearchBlocked) as caught:
            Snapshot(data)
        self.assertEqual(caught.exception.code, 'historical_board')

    def test_face_value_fee_uses_shares_not_price_and_minimum_affects_sizing(self):
        data = snapshot()
        data['rules'][0].update(transfer_basis='share_face_value', transfer_fee='0.0006', transfer_minimum='1', face_value='1')
        rule = RuleBook(data['rules'], 'synthetic').at(DAYS[0], 'mock')
        for price in ('1', '100'):
            self.assertEqual(rule.costs('buy', Decimal(price)*10000, Decimal(0), Decimal(0), quantity=10000)['transfer_fee'], Decimal('6.00'))
        self.assertEqual(rule.costs('sell', Decimal('1000'), Decimal(0), Decimal(0), quantity=100)['transfer_fee'], Decimal('1.00'))
        result = run_backtest(spec(initial_cash='1000'), data)
        self.assertEqual(result['fills'], [])
        self.assertEqual(result['equity_curve'][-1]['equity'], '1000.00')
        data['rules'][0].pop('face_value')
        with self.assertRaises(ResearchBlocked):
            RuleBook(data['rules'], 'synthetic')


if __name__ == '__main__':
    unittest.main()
