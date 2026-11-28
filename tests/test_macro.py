import copy
import unittest
from lqw.macro import MacroError, as_of, comparison_groups, validate_macro


def example():
    return {'name': '人工政策周期示例', 'label_kind': 'recorded', 'regimes': [
        {'id': 'regime-1', 'label': '观察期', 'start_at': '2024-01-01T00:00:00+08:00',
         'published_at': '2024-01-02T09:00:00+08:00', 'recorded_at': '2024-01-02T10:00:00+08:00',
         'confirmed_at': '2024-01-02T11:00:00+08:00', 'source': '人工示例，不是事实',
         'end_at': '2024-06-01T00:00:00+08:00', 'end_published_at': '2024-06-02T00:00:00+08:00'}]}


class MacroContracts(unittest.TestCase):
    def test_future_publication_or_recording_is_invisible(self):
        self.assertEqual(as_of(example(), '2024-01-01T15:00:00+08:00'), [])
        self.assertEqual(as_of(example(), '2024-01-02T10:30:00+08:00'), [])
        self.assertEqual(len(as_of(example(), '2024-01-02T12:00:00+08:00')), 1)

    def test_future_endpoint_changes_do_not_change_past_signal(self):
        first = example()
        second = copy.deepcopy(first)
        second['regimes'][0]['end_at'] = '2025-01-01T00:00:00+08:00'
        second['regimes'][0]['end_published_at'] = '2025-01-02T00:00:00+08:00'
        self.assertEqual(as_of(first, '2024-03-01T12:00:00+08:00'), as_of(second, '2024-03-01T12:00:00+08:00'))
        self.assertNotIn('end_at', as_of(first, '2024-06-01T15:00:00+08:00')[0])
        self.assertIn('end_at', as_of(first, '2024-06-02T15:00:00+08:00')[0])

    def test_retrospective_label_cannot_be_historical_signal(self):
        value = example()
        value['label_kind'] = 'retrospective'
        with self.assertRaisesRegex(MacroError, 'RETROSPECTIVE'):
            as_of(value, '2024-03-01T12:00:00+08:00')
        self.assertEqual(len(as_of(value, '2024-03-01T12:00:00+08:00', for_signal=False)), 1)

    def test_replay_requires_rule_and_input_evidence(self):
        value = example()
        value['label_kind'] = 'replayable'
        with self.assertRaisesRegex(MacroError, 'REPLAY_EVIDENCE_REQUIRED'):
            validate_macro(value)

    def test_timezone_required_and_four_groups_fixed(self):
        value = example()
        value['regimes'][0]['published_at'] = '2024-01-02T09:00:00'
        with self.assertRaisesRegex(MacroError, 'TIMEZONE_REQUIRED'):
            validate_macro(value)
        self.assertEqual(len(comparison_groups()), 4)
