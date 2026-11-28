"""Separates no opening fill from no daily price, retaining the old contract."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path

import pytest

from lqw.contracts import ResearchBlocked
from lqw.data import canonical
from lqw.intraday_halts import OPENING_POLICY, opening_state, opening_suspension, parse_intervals, parse_opening_intervals
from lqw.multiyear_provider import digest, validate_tushare

BASE = Path(__file__).resolve().parents[1]
BASELINE = BASE / 'evidence/multiyear-research-20261011/review/opening-state-delta-v1/baseline/intraday_halts.py'


@pytest.mark.parametrize('text,blocked', [('09:30-13:00', True), ('09:30:00-13:00:00', True),
    ('09:30:01-13:00', False), ('09:31-10:01', False), ('13:00-15:00', False),
    ('09:30-13:00,14:00-14:15', True), ('09:33:39-09:43:39,09:45:16-09:55:16', False)])
def test_timed_halts_never_become_whole_day_missing_price(text, blocked):
    row = {'suspend_type': 'S', 'suspend_timing': text}
    original = deepcopy(row)
    result = opening_state([row], '2015-07-08')
    assert result['full_day_suspended'] is False and result['opening_blocked'] is blocked
    assert result['checks'][0]['source_record'] == row == original
    assert result['checks'][0]['raw_text'] == text and result['checks'][0]['opening_blocked'] is blocked
    assert result['checks'][0]['policy'] == result['policy'] == OPENING_POLICY
    assert result['original_opening_publication_time'] is None
    assert all(r['original_publication_time'] is None for r in result['checks'][0]['intervals'])


@pytest.mark.parametrize('timing', [None, ''])
def test_untimed_whole_day_S_and_R_keep_distinct_meanings(timing):
    suspended = opening_state([{'suspend_type': 'S', 'suspend_timing': timing}], '2020-01-01')
    resumed = opening_state([{'suspend_type': 'R', 'suspend_timing': timing}], '2020-01-01')
    assert suspended['full_day_suspended'] is suspended['opening_blocked'] is True
    assert resumed['full_day_suspended'] is resumed['opening_blocked'] is False
    assert suspended['checks'] == resumed['checks'] == []
    assert opening_state([], '2020-01-01')['opening_blocked'] is False


@pytest.mark.parametrize('text', [None, '', '09:29:59-13:00', '09:30-09:30', '09:30-09:29:59',
    '09:30-15:00:01', '09:30:60-13:00', '24:00-25:00', '09:30-10:00,09:59-13:00',
    '13:00-14:00,09:30-10:00', '09:30-13:00,09:30-13:00', '09:30–13:00',
    '09:30-13:00，14:00-14:05', '9:30-13:00', '０９:３０-１３:００', '09:30-13:00 ', '09:30-13:00,'])
def test_new_policy_keeps_strict_exact_clock_and_nonoverlap_boundaries(text):
    with pytest.raises(ResearchBlocked): parse_opening_intervals(text)


@pytest.mark.parametrize('other', [{'suspend_type': 'S', 'suspend_timing': None},
    {'suspend_type': 'R', 'suspend_timing': None}, {'suspend_type': 'R', 'suspend_timing': '13:00-15:00'},
    {'suspend_type': 'S', 'suspend_timing': '10:00-14:00'}, {'suspend_type': 'S', 'suspend_timing': '09:30-13:00'}])
@pytest.mark.parametrize('reverse', [False, True])
def test_timed_opening_halt_never_hides_conflicting_raw_records(other, reverse):
    rows = [{'suspend_type': 'S', 'suspend_timing': '09:30-13:00'}, other]
    if reverse: rows.reverse()
    with pytest.raises(ResearchBlocked): opening_state(rows, '2015-07-08')


def real_haitong_opening_halt():
    source = BASE / 'evidence/multiyear-research-20261011'
    if not (source / 'purpose/primary').is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/multiyear-research-20261011/purpose/primary")
    selected = {}
    for api, receipt_path, expected_receipt, expected_body, offset in [
        ('suspend_d', 'purpose/primary/9c49fafa5b7e01ab153c34b050650931e17fb614ade855908f567f4a3439fc0d.json',
         'b868736f8f9a321db03d61e83b7b817bbc0dd5fb25d93335a5eb5e2f4424d2f1',
         'e054df85eea36c723a091e2053dd206e8ad94ae823e18d5e19221975215b12d0', 10),
        ('daily', 'purpose/primary/eb52ad62f8b87a8395943016c35c22c7c864363b9d2b52dafdd0d154098119a7.json',
         '3e2ae801c6e2a3f919ff6911a221d8892a144ec1767bbcf3b9a1b50b7d46978b',
         '76d7d15cfb73377a6e9c392eac95d99f2277508594a1507be8d2c3626309e88d', 2307)]:
        path = source / receipt_path
        payload = path.read_bytes()
        assert digest(payload) == expected_receipt
        receipt = json.loads(payload)
        assert digest((path.parent / receipt['body_path']).read_bytes()) == expected_body
        validate_tushare(receipt, path.parent, receipt['call'])
        record = receipt['result']['rows'][offset]
        assert record['ts_code'] == '600837.SH' and record['trade_date'] == '20150708'
        selected[api] = {'record': record, 'source_ref': {'receipt_id': receipt['id'],
            'receipt_path': path.relative_to(BASE).as_posix(), 'receipt_sha256': expected_receipt,
            'body_sha256': expected_body, 'row_index_zero_based': offset, 'record_sha256': digest(canonical(record))}}
    return selected


def test_real_haitong_20150708_keeps_complete_daily_bar_but_blocks_opening():
    material = real_haitong_opening_halt()
    halt, daily = material['suspend_d']['record'], material['daily']['record']
    original = canonical(material)
    assert halt['suspend_timing'] == '09:30-13:00'
    assert daily['open'] == daily['close'] == daily['low'] == 18.8 and daily['high'] == 20.0
    assert daily['vol'] == 1667055.0 and daily['amount'] == 3135539.105
    result = opening_state([halt], '2015-07-08')
    assert result['full_day_suspended'] is False and result['opening_blocked'] is True
    assert result['checks'][0]['source_record'] == halt
    assert canonical(material) == original
    with pytest.raises(ResearchBlocked): opening_suspension([halt], '2015-07-08')


def capture(call, value):
    try:
        return canonical({'result': call(deepcopy(value))})
    except ResearchBlocked as exc:
        return canonical({'blocked': exc.code, 'message': str(exc)})


def test_existing_parser_and_policy_are_byte_identical_to_frozen_baseline():
    assert digest(BASELINE.read_bytes()) == '569d53d1821ac7f5e0bc3846d03372ecd2b3528fff45addaf09077066ba38778'
    spec = importlib.util.spec_from_file_location('lqw._before_opening_state', BASELINE)
    old = importlib.util.module_from_spec(spec); spec.loader.exec_module(old)
    texts = [None, '', '09:30-13:00', '09:30:00-13:00:00', '09:30:01-13:00', '09:31-10:01',
             '13:00-15:00', '09:33:39-09:43:39,09:45:16-09:55:16', '09:29:59-13:00',
             '09:30-15:00:01', '13:60-15:00', '13:00:60-15:00', '09:31-10:00,09:59-11:00',
             '11:00-12:00,10:00-10:30', '09:31–10:00', '09:31-10:00，11:00-12:00', '9:31-10:00']
    for text in texts:
        assert capture(parse_intervals, text) == capture(old.parse_intervals, text)
    records = [[], *[[{'suspend_type': kind, 'suspend_timing': text}] for kind in ['S', 'R', 'unknown'] for text in texts]]
    records.extend([[{'suspend_type': 'S', 'suspend_timing': '13:00-14:00'},
                     {'suspend_type': kind, 'suspend_timing': timing}]
                    for kind in ['S', 'R'] for timing in [None, '', '13:30-15:00', '09:31-10:00']])
    for rows in records:
        assert capture(lambda x: opening_suspension(x, '2020-01-07'), rows) == capture(lambda x: old.opening_suspension(x, '2020-01-07'), rows)
