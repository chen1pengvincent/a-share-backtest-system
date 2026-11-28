"""Boundary tests for an explicitly enabled parser; no live market claims."""
import pytest

from lqw.contracts import ResearchBlocked
from lqw.intraday_halts import opening_suspension, parse_intervals


def test_second_precision_and_original_text_are_preserved():
    text = '09:33:39-09:43:39,09:45:16-09:55:16'
    row = {'suspend_type': 'S', 'suspend_timing': text, 'ts_code': '832171.BJ'}
    full_day, checks = opening_suspension([row], '2021-11-15')
    assert full_day is False
    assert checks[0]['source_record'] == row and checks[0]['raw_text'] == text
    assert [(r['start_seconds'], r['end_seconds']) for r in checks[0]['intervals']] == [(34419, 35019), (35116, 35716)]
    assert all(r['original_publication_time'] is None for r in checks[0]['intervals'])
    assert parse_intervals('13:00-15:00')[0]['end_seconds'] == 54000


@pytest.mark.parametrize('text', [None, '', '09:30-10:00', '09:29:59-10:00:00',
    '10:00-10:00', '10:00-09:59', '14:00-15:00:01', '13:60-15:00', '13:00:60-15:00',
    '24:00-25:00', '09:31-10:00,09:59-11:00', '11:00-12:00,10:00-10:30',
    '09:31-10:00,09:31-10:00', '09:31–10:00', '09:31-10:00，11:00-12:00',
    '9:31-10:00', '０９:３１-１０:００', '09:31-10:00 ', '09:31-10:00,'])
def test_ambiguous_or_open_covering_times_are_blocked(text):
    with pytest.raises(ResearchBlocked):
        parse_intervals(text)


def test_full_day_and_resumption_are_not_relabelled_as_after_open_halts():
    assert opening_suspension([{'suspend_type': 'S', 'suspend_timing': None}], '2020-01-07') == (True, [])
    assert opening_suspension([{'suspend_type': 'R', 'suspend_timing': ''}], '2020-01-07') == (False, [])
    for kind in ('R', 'unknown'):
        with pytest.raises(ResearchBlocked):
            opening_suspension([{'suspend_type': kind, 'suspend_timing': '13:00-15:00'}], '2020-01-07')


def test_overlap_between_raw_records_is_blocked_without_silent_deduplication():
    with pytest.raises(ResearchBlocked):
        opening_suspension([{'suspend_type': 'S', 'suspend_timing': '13:00-14:00'},
                            {'suspend_type': 'S', 'suspend_timing': '13:30-15:00'}], '2020-01-07')


@pytest.mark.parametrize('other', [{'suspend_type': 'S', 'suspend_timing': None},
                                  {'suspend_type': 'R', 'suspend_timing': None}])
def test_ambiguous_full_day_or_resumption_never_silently_absorbs_timed_halt(other):
    with pytest.raises(ResearchBlocked):
        opening_suspension([other, {'suspend_type': 'S', 'suspend_timing': '13:00-15:00'}], '2020-01-07')


@pytest.mark.parametrize('policy,valid', [(None, False),
    ('explicit_interval_after_open_with_complete_daily_prices', False),
    ('explicit-second-multi-interval-after-open-v1', True), ('unknown', False)])
def test_precise_halts_require_opt_in_and_complete_compiler_prices(tmp_path, policy, valid):
    import json
    from tests.component_compile import compile_component_inputs as compile_inputs
    from tests.market_bundle_fixture import build, put, receipt, seal, CODE, DAYS
    root = build(tmp_path / 'input')
    plan = json.loads((root / 'plan.json').read_bytes())
    if policy is not None:
        plan['intraday_halt_policy'] = policy
    put(root / 'plan.json', plan)
    manifest = json.loads((root / 'manifest.json').read_bytes())
    params = {'start_date': DAYS[0].replace('-', ''), 'end_date': DAYS[-1].replace('-', '')}
    receipt(root, 'suspend_d', params, [{'ts_code': CODE, 'trade_date': '20200107',
        'suspend_type': 'S', 'suspend_timing': '09:33:39-09:43:39,09:45:16-09:55:16'}], limit=5000, market=True)
    seal(root, manifest)
    if not valid:
        with pytest.raises(ResearchBlocked, match='临停|日内停复?牌'):
            compile_inputs(root)
        return
    snapshot, report = compile_inputs(root)
    bar = next(r for r in snapshot['bars'] if r['date'] == DAYS[1])
    assert bar['suspended'] is False
    assert bar['intraday_halt_records'][0]['suspend_timing'].startswith('09:33:39')
    # The same real compiler must still reject the contradictory whole-day S
    # observation; parsing has not replaced the price/suspension reconciliation.
    receipt(root, 'suspend_d', params, [{'ts_code': CODE, 'trade_date': '20200107',
        'suspend_type': 'S', 'suspend_timing': None}], limit=5000, market=True)
    seal(root, json.loads((root / 'manifest.json').read_bytes()))
    with pytest.raises(ResearchBlocked, match='行情缺口'):
        compile_inputs(root)
