"""Adversarial boundaries for explicitly dated IPO and intraday halt rules."""
from copy import deepcopy
import unittest

from lqw.contracts import ResearchBlocked
from lqw.engine import Snapshot
from lqw.multiyear_inputs import dated_price_limit_rule, opening_suspension
from tests.test_engine import snapshot


class StarMarketRuleTests(unittest.TestCase):
    calendar = ['2019-07-19', '2019-07-22', '2019-07-23', '2019-07-24',
                '2019-07-25', '2019-07-26', '2019-07-29', '2019-07-30']
    security = {'board': 'STAR', 'list_date': '2019-07-22'}
    rules = [{'id': 'star-2019', 'board': 'STAR', 'state': 'normal',
              'effective_from': '2019-07-22', 'effective_to': None,
              'price_limit_contract': 'dated-normal-price-limit-v1',
              'normal_price_limit_rate': '.20', 'initial_unrestricted_sessions': 5,
              'source_refs': ['synthetic-boundary-rule']}]

    def selected(self, current, calendar=None, rules=None):
        return dated_price_limit_rule(self.rules if rules is None else rules, self.security,
                                     current, self.calendar if calendar is None else calendar,
                                     enabled=True)

    def test_ipo_count_uses_exchange_sessions_including_days_without_price(self):
        self.assertTrue(self.selected('2019-07-26')['unrestricted'])
        self.assertFalse(self.selected('2019-07-29')['unrestricted'])
        self.assertEqual(self.selected('2019-07-29')['initial_sessions'], self.calendar[1:6])
        self.assertFalse(self.selected('2019-07-27')['unrestricted'])

    def test_missing_ipo_calendar_and_incomplete_initial_sessions_block(self):
        for days in (self.calendar[2:], self.calendar[:4], [d for d in self.calendar if d != '2019-07-22']):
            with self.subTest(days=days), self.assertRaises(ResearchBlocked):
                self.selected('2019-07-29', calendar=days)

    def test_missing_overlapping_or_unregistered_rule_blocks(self):
        for rules in ([], self.rules * 2, [{**self.rules[0], 'effective_from': '2020-01-01'}],
                      [{**self.rules[0], 'board': 'SH_MAIN'}],
                      [{**self.rules[0], 'price_limit_contract': 'guessed'}],
                      [{**self.rules[0], 'initial_unrestricted_sessions': True}]):
            with self.subTest(rules=rules), self.assertRaises(ResearchBlocked):
                self.selected('2019-07-29', rules=rules)
        with self.assertRaises(ResearchBlocked):
            dated_price_limit_rule(self.rules, self.security, '2019-07-29', self.calendar)

    def test_explicit_halt_after_open_retains_record_and_unknown_publication(self):
        original = {'suspend_type': 'S', 'suspend_timing': '10:51-11:01'}
        full_day, checks = opening_suspension([original], '2019-07-22', timed_open_proxy=True)
        self.assertFalse(full_day)
        self.assertEqual(checks[0]['source_record'], original)
        self.assertIsNone(checks[0]['original_opening_publication_time'])
        with self.assertRaises(ResearchBlocked):
            opening_suspension([original], '2019-07-22')

    def test_opening_or_ambiguous_halt_cannot_become_tradable(self):
        for kind, timing in [('S', '09:30-10:00'), ('S', '09:00-10:00'),
                             ('S', '11:01-10:51'), ('S', '10:00-15:01'),
                             ('S', '10:00-10:61'), ('S', '10:00-11:00;13:00-14:00'),
                             ('S', '10:00'), ('R', '10:51-11:01'), ('?', None)]:
            with self.subTest(kind=kind, timing=timing), self.assertRaises(ResearchBlocked):
                opening_suspension([{'suspend_type': kind, 'suspend_timing': timing}],
                                   '2019-07-22', timed_open_proxy=True)
        for kind in ('S', 'R'):
            for timing in (False, 0, [], {}):
                with self.subTest(kind=kind, timing=timing), self.assertRaises(ResearchBlocked):
                    opening_suspension([{'suspend_type': kind, 'suspend_timing': timing}],
                                       '2019-07-22', timed_open_proxy=True)

    def test_timed_halt_does_not_cancel_full_day_suspension(self):
        records = [{'suspend_type': 'S', 'suspend_timing': None},
                   {'suspend_type': 'S', 'suspend_timing': '10:51-11:01'}]
        self.assertTrue(opening_suspension(records, '2019-07-22', timed_open_proxy=True)[0])

    def test_unrestricted_flag_cannot_hide_numeric_limits(self):
        data = snapshot()
        data['bars'][0].update(price_limit_status='unrestricted', limit_up='12', limit_down='8')
        with self.assertRaises(ResearchBlocked) as caught:
            Snapshot(deepcopy(data))
        self.assertEqual(caught.exception.code, 'price_limits')
        data['bars'][0].update(limit_up=None, limit_down=None)
        Snapshot(data)


if __name__ == '__main__':
    unittest.main()
