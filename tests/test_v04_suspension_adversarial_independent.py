"""Independent attacks against official interval application and dependency checks."""
from copy import deepcopy
import json

import pytest

from lqw.contracts import ResearchBlocked
from lqw.store import canonical
from test_v04_readiness_converter import MODULE, fixture, original
from test_v04_readiness_official_suspension import convert, interval


def test_raw_conflicting_real_prices_cannot_turn_into_official_full_suspension(tmp_path):
    _, security, rules, index = fixture(tmp_path)
    index.append(original(tmp_path, 'daily', {'ts_code': security['code'], 'trade_date': '20230103'},
        [{'ts_code': security['code'], 'trade_date': '20230103', 'open': 20, 'high': 21,
          'low': 19, 'close': 20, 'vol': 26, 'amount': 31}]))
    row, gaps = convert(tmp_path, security, rules, index, [interval(security)])
    assert all(row[k] is None for k in ('open', 'high', 'low', 'close', 'volume', 'amount'))
    assert row['suspended'] is None
    assert row['suspension_resolution']['status'] == 'conflict_retained'
    assert 'official_suspension_conflicts_with_market_observation' in gaps
    assert 'original_values_conflict' in gaps


@pytest.mark.parametrize('field', ['vol', 'amount'])
def test_positive_raw_trading_measurement_is_not_silent_full_suspension(tmp_path, field):
    _, security, rules, index = fixture(tmp_path, missing={'daily'})
    index.append(original(tmp_path, 'daily', {'trade_date': '20230103'},
        [{'ts_code': security['code'], 'trade_date': '20230103',
          'open': None, 'high': None, 'low': None, 'close': None, 'vol': None, 'amount': None, field: 1}]))
    row, gaps = convert(tmp_path, security, rules, index, [interval(security)])
    assert row['suspended'] is None
    assert row['suspension_resolution']['status'] == 'conflict_retained'
    assert 'official_suspension_conflicts_with_market_observation' in gaps


@pytest.mark.parametrize('zero', [None, 0, '0.000'])
def test_absent_or_zero_trading_measures_do_not_invent_official_conflict(tmp_path, zero):
    _, security, rules, index = fixture(tmp_path, missing={'daily'})
    index.append(original(tmp_path, 'daily', {'trade_date': '20230103'},
        [{'ts_code': security['code'], 'trade_date': '20230103',
          'open': None, 'high': None, 'low': None, 'close': None, 'vol': zero, 'amount': zero}]))
    row, gaps = convert(tmp_path, security, rules, index, [interval(security)])
    assert row['suspended'] is True and row['opening_blocked'] is True
    assert row['suspension_resolution']['status'] == 'official_interval_verified'
    assert 'official_suspension_conflicts_with_market_observation' not in gaps


@pytest.mark.parametrize('mutation', ['wrong_source_hash', 'wrong_receipt_hash', 'claim_pit', 'wrong_authority', 'wrong_acquisition', 'wrong_url', 'missing_start_page', 'unreviewed_end_page'])
def test_official_loader_rejects_broken_chain(tmp_path, mutation):
    path = MODULE.ROOT / 'evidence/v04-readiness/official-suspension-intervals-v1/report.json'
    if not path.parent.is_dir():
        pytest.skip("精简交接包未附历史归档 evidence/v04-readiness/official-suspension-intervals-v1")
    review = deepcopy(json.loads(path.read_text()))
    source, item = review['sources'][0], review['intervals'][0]
    if mutation == 'wrong_source_hash': source['sha256'] = 'f' * 64
    if mutation == 'wrong_receipt_hash': source['receipt_sha256'] = 'f' * 64
    if mutation == 'claim_pit': review['historical_signal_visibility_granted'] = True
    if mutation == 'wrong_authority': source['authority'] = 'anonymous_message'
    if mutation == 'wrong_acquisition': source['acquired_at'] = '2015-05-20T00:00:00+00:00'
    if mutation == 'wrong_url': source['url'] = 'https://example.com/other.pdf'
    if mutation == 'missing_start_page': item['start_evidence']['physical_page'] = None
    if mutation == 'unreviewed_end_page': source['visual_reviewed_pages'] = []
    invalid = tmp_path / 'mutated-review.json'
    invalid.write_text(canonical(review))
    with pytest.raises(ResearchBlocked):
        MODULE.reviewed_suspensions([invalid], review['qualification_sha256'])
