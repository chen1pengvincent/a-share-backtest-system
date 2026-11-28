"""Exercise the independent script without importing the local strategy engine."""
import importlib.util
import json
import pathlib
import sys
import types
from copy import deepcopy
from decimal import Decimal

import pytest
import numpy as np

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / 'joinquant' / 'bbi_independent.py'


@pytest.fixture(params=["standard", "joinquant_numpy_exports"])
def jq(monkeypatch, request):
    stub = types.ModuleType('jqdata')
    stub.finance = types.SimpleNamespace()
    if request.param == "joinquant_numpy_exports":
        # Observed on the platform: star-import exports NumPy's any/sum.
        # Re-run the real price/distribution/ledger cases in that namespace.
        stub.any, stub.sum = np.any, np.sum
    monkeypatch.setitem(sys.modules, 'jqdata', stub)
    spec = importlib.util.spec_from_file_location('independent_jq_test', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.g = types.SimpleNamespace(codes=[], history={}, latest={}, last_ingest={}, gaps={}, k={}, d={}, j={},
                                    bar_count={}, roots={}, lots={}, pending_sells={}, pending_buys=[],
                                    order_intents={}, trade_ids=set(), trades=[], orders=[], issues=[],
                                    inputs=[], input_blocks=[], corporate=[], snapshots=[], registrations={},
                                    session_days=[], events={}, corporate_unknown={}, accounting_complete=True)
    module.log = types.SimpleNamespace(info=lambda *args: None)
    return module


def prepare_code(jq, code):
    jq.g.codes.append(code)
    jq.g.history[code] = []
    jq.g.k[code] = jq.g.d[code] = 50.
    jq.g.j[code] = None
    jq.g.bar_count[code] = 0


def candidate(code='600000.XSHG', close=10):
    return {'code': code, 'market_cap_yuan': '10000000000',
            'raw': {'close': close, 'low': close, 'factor': 2}}


def account(cash='1000', positions=None):
    return types.SimpleNamespace(portfolio=types.SimpleNamespace(available_cash=Decimal(cash), locked_cash=0,
                                 positions=positions or {}))


def root_record(identity='a', code='600000.XSHG'):
    return {'position_id': identity, 'security_id': code, 'code': code, 'open_date': '2024-01-02',
            'close_date': '2024-01-04', 'buy_notional': Decimal(1000), 'sell_notional': Decimal(1100),
            'fees': Decimal(10), 'cash_distributions': Decimal(0), 'dividend_tax': Decimal(0),
            'bought_quantity': 100, 'sold_quantity': 100, 'bonus_quantity': 0, 'lot_ids': [identity],
            'fill_ids': [], 'distribution_event_ids': [], 'signal_low': '9', 'signal_factor': '2',
            'buy_factor': '2', 'buy_price_weighted': Decimal('12')}


def test_declared_pool_and_strategy_are_exact_and_not_runtime_filters(jq):
    codes = (SCRIPT.parents[1] / 'examples' / 'acceptance_codes.txt').read_text().splitlines()
    assert len(jq.CODES) == len(set(jq.CODES)) == 298
    assert jq.STRATEGY['universe']['include_codes'] == sorted(codes)
    assert jq.STRATEGY['execution']['price_rounding'] == 'nearest'
    assert jq.STRATEGY['execution']['slippage_bps'] == '7.5'
    assert jq.START_DATE == '2023-06-01' and jq.END_DATE == '2026-09-30'


def test_raw_times_factor_and_paused_outlier_cannot_change_kdj(jq):
    code = '600000.XSHG'
    prepare_code(jq, code)
    raw = [{'code': code, 'time': '2024-01-02', 'open': 10, 'high': 11, 'low': 9, 'close': 10.1,
            'volume': 100, 'paused': 0}]
    factors = [{'code': code, 'time': '2024-01-02', 'factor': 1.234567}]
    jq._absorb_rows(raw, factors)
    assert jq.g.history[code][-1]['close'] == 10.1 * 1.234567
    before = (jq.g.k[code], jq.g.d[code], jq.g.j[code], deepcopy(jq.g.history[code]))
    raw = [dict(raw[0], time='2024-01-03', paused=1, close=9999, high=9999)]
    jq._absorb_rows(raw, [dict(factors[0], time='2024-01-03')])
    assert before == (jq.g.k[code], jq.g.d[code], jq.g.j[code], jq.g.history[code])
    assert jq.g.latest[code]['paused'] is True


def test_close_freeze_reserves_upper_price_and_does_not_count_future_sale(jq):
    candidates = [candidate('60000%d.XSHG' % number) for number in range(3)]
    buys, excluded = jq.freeze_buys(candidates, day='2024-01-02', execute_day='2024-01-03',
                                     equity='100000', cash='25000', occupied=[], events=[])
    assert [item['quantity'] for item in buys] == [1000, 1000, 200]
    assert sum(Decimal(item['reserve']) for item in buys) == Decimal('24215')
    assert all(Decimal(item['upper_price']) == Decimal('11') for item in buys)
    buys, _ = jq.freeze_buys(candidates, day='2024-01-02', execute_day='2024-01-03',
                             equity='100000', cash='1', occupied=[], events=[])
    assert buys == []
    buys, _ = jq.freeze_buys(candidates, day='2024-01-02', execute_day='2024-01-03',
                             equity='100000', cash='100000', occupied=list(range(9)), events=[])
    assert len(buys) == 1


def test_known_ex_date_quantity_uses_rounded_execution_reference(jq):
    event = {'code': '600000.XSHG', 'event_id': 'e', 'revision': 'r', 'quantity_factor': '1.4',
             'cash_gross_per_share': '1'}
    terms = jq.planning_terms('600000.XSHG', candidate()['raw'], [event])
    assert terms['reference_price'] == '6.43'
    assert terms['upper_price'] == '7.07'
    buys, _ = jq.freeze_buys([candidate()], day='2024-01-02', execute_day='2024-01-03',
                             equity='100000', cash='100000', occupied=[], events=[event])
    assert buys[0]['quantity'] == 1500  # not 1000 signal-date shares times 1.4
    assert buys[0]['corporate_revisions'] == ['r']


def test_star_step_minimum_and_native_order_cap_are_separate(jq):
    assert jq.legal_buy('688301.XSHG', 199) == 0
    assert jq.legal_buy('688301.XSHG', 299) == 200
    assert jq.legal_buy('688301.XSHG', 100001) == 100000
    assert jq.legal_buy('300001.XSHE', 400000) == 300000
    assert jq.legal_buy('600000.XSHG', 1100000) == 1000000


def test_preplan_date_is_not_an_implementation_announcement(jq):
    event = {'id': 1, 'code': '600000.XSHG', 'board_plan_pub_date': '2024-01-01',
             'implementation_pub_date': '2024-01-04', 'a_registration_date': '2024-01-04',
             'a_xr_date': '2024-01-05', 'bonus_ratio_rmb': 10, 'dividend_ratio': None, 'transfer_ratio': 4}
    assert jq._event_terms(event, '2024-01-03') is None
    terms = jq._event_terms(event, '2024-01-04')
    assert terms['cash_gross_per_share'] == '1'
    assert terms['bonus_ratio'] == '0.4'
    assert terms['null_components_treated_as_zero'] == ['dividend_ratio']
    broken = dict(event, bonus_ratio_rmb=None, dividend_ratio=None, transfer_ratio=None)
    with pytest.raises(ValueError):
        jq._event_terms(broken, '2024-01-04')


def test_sixty_effective_bars_are_sufficient_with_an_eighty_bar_cap(jq):
    code, day = '600000.XSHG', '2024-06-01'
    prepare_code(jq, code)
    jq.g.history[code] = [{'date': day, 'close': 20., 'factor': 2.}] * 60
    jq.g.latest[code] = {'date': day, 'close': 10, 'low': 9, 'factor': 2, 'paused': False}
    jq.g.j[code] = -20
    jq._bbi = lambda code: (10, 9)
    current = {code: types.SimpleNamespace(is_st=False, name='company')}
    assert len(jq._choose_candidates(day, {code}, {code: Decimal('10000000000')}, current)) == 1
    jq.g.history[code].pop()
    assert jq._choose_candidates(day, {code}, {code: Decimal('10000000000')}, current) == []


def test_real_fill_price_controls_take_profit_and_calendar_controls_hold(jq):
    code = '600000.XSHG'
    prepare_code(jq, code)
    jq.g.history[code] = [{'date': '2024-01-04', 'close': 23., 'factor': 2.}]
    jq.g.latest[code] = {'date': '2024-01-04', 'close': 11.5, 'low': 11, 'factor': 2, 'paused': False}
    jq.g.lots['a'] = {'lot_id': 'a', 'root_id': 'a', 'code': code, 'quantity': 100}
    jq.g.roots['a'] = root_record()
    jq.g.session_days = ['2024-01-02', '2024-01-03', '2024-01-04']
    jq._bbi = lambda code: (10, 9)
    current = {code: types.SimpleNamespace(is_st=False, name='company')}
    jq._queue_exits('2024-01-04', current)
    assert jq.g.pending_sells == {}  # 11.5 is above signal 10*1.1 but below actual fill 12*1.1
    jq.g.latest[code]['close'] = 13.2
    jq._queue_exits('2024-01-04', current)
    assert 'take_profit' in jq.g.pending_sells['a']['reasons']
    jq.g.pending_sells = {}
    jq.g.latest[code].update(close=11.5, paused=True)
    jq.g.session_days = ['2024-01-02'] * 63  # every exchange session counts, even while this stock is halted
    jq._queue_exits('2024-01-04', current)
    assert 'time' in jq.g.pending_sells['a']['reasons']


def test_failed_sell_retains_obligation_and_frozen_buy_quantity(jq):
    code = '600000.XSHG'
    jq.g.lots['a'] = {'lot_id': 'a', 'root_id': 'a', 'code': code, 'quantity': 100}
    jq.g.pending_sells['a'] = {'lot_id': 'a', 'code': code, 'quantity': 100}
    jq._corporate_query = lambda *args, **kwargs: []
    jq._observe_native_corporate = lambda *args: None
    jq._check_shares = lambda *args: None
    row = {'open': 10, 'high_limit': 11, 'low_limit': 9, 'paused': 0}
    jq._opening_rows = lambda *args: ({code: row}, {code: 2})
    jq._submit = lambda *args: 0
    context = account(positions={code: types.SimpleNamespace(closeable_amount=100)})
    context.current_dt = '2024-01-03'
    jq.open_trade(context)
    assert 'a' in jq.g.pending_sells and jq.g.lots['a']['quantity'] == 100
    def sell(*args):
        jq.g.lots['a']['quantity'] = 0
        return 100
    jq._submit = sell
    context.current_dt = '2024-01-04'
    jq.open_trade(context)
    assert jq.g.pending_sells == {}
    seen = []
    jq._submit = lambda context, day, intent, row, factor: seen.append(intent['quantity'])
    jq.g.pending_buys = [{'code': code, 'quantity': 300, 'execute_date': '2024-01-04',
                         'corporate_revisions': [], 'buy_open_min': '0.01', 'buy_open_max': '100'}]
    jq.open_trade(context)
    assert seen == [300]


def test_native_cash_difference_preserves_subcent_fees_without_trade_security(jq):
    code = '600000.XSHG'
    context = account('10000')
    native = {}
    jq.get_trades = lambda: native
    def submit(code, quantity):
        native['trade1'] = types.SimpleNamespace(order_id='order1', amount=100, price=10.3, time='2024-01-03 09:30:00')
        context.portfolio.available_cash = Decimal('8964.87655')
        return types.SimpleNamespace(order_id='order1', status='held', filled=100)
    jq.order = submit
    jq.cancel_order = lambda order: None
    count = jq._submit(context, '2024-01-03', {'code': code, 'side': 'buy', 'quantity': 100,
                                            'signal_low': '9.9', 'signal_factor': '2'},
                       {'open': 10.3, 'high_limit': 11, 'low_limit': 9}, 2)
    assert count == 100
    assert Decimal(jq.g.trades[0]['fees']) == Decimal('5.12345')
    assert jq.g.trades[0]['code'] == code
    assert next(iter(jq.g.roots.values()))['buy_price_weighted'] == Decimal('10.3')


def test_native_bonus_after_original_sale_keeps_one_root_and_cash_entitlement(jq):
    code = '600000.XSHG'
    jq.g.lots['a'] = {'lot_id': 'a', 'root_id': 'a', 'code': code, 'quantity': 0, 'buy_date': '2024-01-02'}
    jq.g.roots['a'] = root_record()
    registered_lot = dict(jq.g.lots['a'], quantity=100)
    jq.g.snapshots = [{'date': '2024-01-03', 'lots': [registered_lot]}]
    jq.g.last_positions = {}
    jq.g.last_cash = Decimal('1000')
    event = {'event_id': 'distribution', 'code': code, 'record_date': '2024-01-03',
             'ex_date': '2024-01-05', 'bonus_ratio': '0.2', 'cash_gross_per_share': '1'}
    context = account('1080', {code: types.SimpleNamespace(total_amount=20, closeable_amount=20,
                                                         avg_cost=0, price=9, value=180)})
    jq._observe_native_corporate(context, '2024-01-05', [event])
    assert jq.g.accounting_complete
    assert jq.g.lots['a:distribution']['quantity'] == 20
    assert jq.g.roots['a']['cash_distributions'] == Decimal('100')
    assert jq.g.roots['a']['dividend_tax'] == Decimal('20')
    assert jq._closed_positions()[0] == []
    jq.g.lots['a:distribution']['quantity'] = 0
    jq.g.roots['a']['close_date'] = '2024-01-08'
    closed = jq._closed_positions()[0]
    assert len(closed) == 1 and closed[0]['lot_ids'] == ['a', 'a:distribution']


def test_source_matrix_can_be_rehashed_without_the_platform(jq):
    rows = [{'code': 'a', 'close': 1.234567, 'date': '2024-01-02'},
            {'code': 'b', 'close': float('nan'), 'date': '2024-01-02'}]
    jq._remember_input('2024-01-02', 'prices', jq._compact(rows), {'fq': None})
    encoded = jq.canonical({'blocks': jq.g.input_blocks})
    blocks = json.loads(encoded)['blocks']
    assert jq.sha(blocks[0]) == jq.g.inputs[0]['content_sha256']
    assert blocks[0]['data']['rows'][1][0] is None


def test_chunked_export_preserves_unicode_bytes_and_replaces_previous_file(jq):
    content = '{"name":"沪市🙂","price":1.234567}\n' * 19
    saved, requests = {'result.json': 'old result'}, []
    def write_file(path, part, append):
        requests.append((part, append))
        saved[path] = (saved.get(path, '') if append else '') + part
    jq.write_file = write_file
    jq.write_file_chunks('result.json', content, chunk_chars=7)
    assert saved['result.json'].encode('utf-8') == content.encode('utf-8')
    assert requests[0][1] is False and all(append is True for _, append in requests[1:])
    assert all(len(part.encode('utf-8')) <= 7 * 4 for part, _ in requests)
    assert len(requests) > 1


def test_empty_chunked_export_clears_old_file_once(jq):
    requests = []
    jq.write_file = lambda path, content, append: requests.append((path, content, append))
    jq.write_file_chunks('empty.json', '')
    assert requests == [('empty.json', '', False)]
