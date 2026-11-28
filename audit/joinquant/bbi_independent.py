# -*- coding: utf-8 -*-
"""Independent JoinQuant BBI daily strategy and native-ledger evidence.

No local prices, signals, orders or account values enter this program. The
declared 298-stock pool and strategy parameters are the shared experiment.
Signals use completed daily bars; orders are sized and cash-reserved at that
close, then attempted at the next 09:30. The simulator owns every cash/share
change, including its dividend treatment. Attribution never changes NAV.

Run with 10,000,000 initial cash, daily frequency, 2023-06-01..2026-09-30.
At the final close, bbi_independent_result.json contains all execution evidence.
"""
from jqdata import *
from builtins import any, all, sum, min, max
from jqdata import finance
import pandas as pd
import hashlib
import json
import math
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP


CODES = ['000001.XSHE', '000019.XSHE', '000038.XSHE', '000065.XSHE', '000158.XSHE', '000501.XSHE', '000520.XSHE', '000538.XSHE', '000576.XSHE', '000597.XSHE', '000617.XSHE', '000637.XSHE', '000667.XSHE', '000687.XSHE', '000709.XSHE', '000729.XSHE', '000758.XSHE', '000785.XSHE', '000805.XSHE', '000826.XSHE', '000858.XSHE', '000886.XSHE', '000909.XSHE', '000929.XSHE', '000957.XSHE', '000977.XSHE', '001201.XSHE', '001221.XSHE', '001248.XSHE', '001285.XSHE', '001317.XSHE', '001356.XSHE', '001388.XSHE', '002004.XSHE', '002022.XSHE', '002040.XSHE', '002058.XSHE', '002076.XSHE', '002094.XSHE', '002112.XSHE', '002130.XSHE', '002148.XSHE', '002166.XSHE', '002184.XSHE', '002202.XSHE', '002220.XSHE', '002238.XSHE', '002256.XSHE', '002275.XSHE', '002293.XSHE', '002311.XSHE', '002329.XSHE', '002347.XSHE', '002365.XSHE', '002383.XSHE', '002401.XSHE', '002419.XSHE', '002437.XSHE', '002455.XSHE', '002473.XSHE', '002491.XSHE', '002509.XSHE', '002528.XSHE', '002546.XSHE', '002564.XSHE', '002582.XSHE', '002600.XSHE', '002618.XSHE', '002636.XSHE', '002654.XSHE', '002672.XSHE', '002690.XSHE', '002709.XSHE', '002729.XSHE', '002748.XSHE', '002768.XSHE', '002787.XSHE', '002807.XSHE', '002826.XSHE', '002846.XSHE', '002865.XSHE', '002884.XSHE', '002903.XSHE', '002923.XSHE', '002943.XSHE', '002963.XSHE', '002983.XSHE', '003002.XSHE', '003021.XSHE', '003041.XSHE', '300015.XSHE', '300033.XSHE', '300051.XSHE', '300070.XSHE', '300088.XSHE', '300106.XSHE', '300125.XSHE', '300143.XSHE', '300161.XSHE', '300179.XSHE', '300197.XSHE', '300215.XSHE', '300233.XSHE', '300251.XSHE', '300269.XSHE', '300287.XSHE', '300305.XSHE', '300323.XSHE', '300341.XSHE', '300359.XSHE', '300378.XSHE', '300396.XSHE', '300414.XSHE', '300432.XSHE', '300450.XSHE', '300468.XSHE', '300486.XSHE', '300504.XSHE', '300522.XSHE', '300541.XSHE', '300560.XSHE', '300579.XSHE', '300597.XSHE', '300615.XSHE', '300633.XSHE', '300652.XSHE', '300670.XSHE', '300688.XSHE', '300707.XSHE', '300726.XSHE', '300747.XSHE', '300767.XSHE', '300785.XSHE', '300804.XSHE', '300822.XSHE', '300840.XSHE', '300858.XSHE', '300877.XSHE', '300895.XSHE', '300913.XSHE', '300933.XSHE', '300953.XSHE', '300972.XSHE', '300991.XSHE', '301009.XSHE', '301028.XSHE', '301048.XSHE', '301068.XSHE', '301088.XSHE', '301108.XSHE', '301128.XSHE', '301155.XSHE', '301175.XSHE', '301195.XSHE', '301215.XSHE', '301234.XSHE', '301263.XSHE', '301285.XSHE', '301305.XSHE', '301323.XSHE', '301353.XSHE', '301373.XSHE', '301396.XSHE', '301468.XSHE', '301510.XSHE', '301536.XSHE', '301569.XSHE', '301596.XSHE', '301628.XSHE', '301677.XSHE', '600001.XSHG', '600021.XSHG', '600050.XSHG', '600068.XSHG', '600086.XSHG', '600104.XSHG', '600122.XSHG', '600145.XSHG', '600166.XSHG', '600185.XSHG', '600205.XSHG', '600225.XSHG', '600243.XSHG', '600265.XSHG', '600284.XSHG', '600303.XSHG', '600323.XSHG', '600346.XSHG', '600367.XSHG', '600387.XSHG', '600409.XSHG', '600438.XSHG', '600469.XSHG', '600491.XSHG', '600512.XSHG', '600532.XSHG', '600555.XSHG', '600575.XSHG', '600593.XSHG', '600611.XSHG', '600629.XSHG', '600647.XSHG', '600665.XSHG', '600683.XSHG', '600701.XSHG', '600719.XSHG', '600737.XSHG', '600755.XSHG', '600773.XSHG', '600791.XSHG', '600809.XSHG', '600827.XSHG', '600845.XSHG', '600864.XSHG', '600882.XSHG', '600900.XSHG', '600935.XSHG', '600970.XSHG', '600990.XSHG', '601010.XSHG', '601066.XSHG', '601112.XSHG', '601162.XSHG', '601222.XSHG', '601326.XSHG', '601512.XSHG', '601606.XSHG', '601678.XSHG', '601798.XSHG', '601869.XSHG', '601921.XSHG', '601990.XSHG', '603010.XSHG', '603029.XSHG', '603051.XSHG', '603071.XSHG', '603091.XSHG', '603111.XSHG', '603130.XSHG', '603161.XSHG', '603181.XSHG', '603200.XSHG', '603219.XSHG', '603239.XSHG', '603275.XSHG', '603297.XSHG', '603318.XSHG', '603336.XSHG', '603363.XSHG', '603386.XSHG', '603416.XSHG', '603499.XSHG', '603533.XSHG', '603580.XSHG', '603607.XSHG', '603637.XSHG', '603669.XSHG', '603698.XSHG', '603725.XSHG', '603776.XSHG', '603810.XSHG', '603843.XSHG', '603880.XSHG', '603903.XSHG', '603936.XSHG', '603976.XSHG', '603997.XSHG', '605056.XSHG', '605116.XSHG', '605178.XSHG', '605268.XSHG', '605339.XSHG', '605566.XSHG', '688011.XSHG', '688031.XSHG', '688055.XSHG', '688075.XSHG', '688093.XSHG', '688113.XSHG', '688132.XSHG', '688157.XSHG', '688177.XSHG', '688196.XSHG', '688216.XSHG', '688235.XSHG', '688260.XSHG', '688281.XSHG', '688301.XSHG', '688320.XSHG', '688339.XSHG', '688363.XSHG', '688383.XSHG', '688409.XSHG', '688450.XSHG', '688496.XSHG', '688517.XSHG', '688543.XSHG', '688566.XSHG']
STRATEGY = {'buy_conditions': {'gap_guard': '0.98', 'open_gain_fraction': '0.35'}, 'entry': {'j_threshold': '-13', 'window': 80}, 'execution': {'cash_policy': 'shrink_before_publish', 'commission_rate': '0.0001', 'minimum_commission': '5', 'model': 'strict_b', 'quantity_reference': 'signal_close', 'reserve': 'known_upper_price_plus_fees', 'slippage_bps': '7.5', 'price_rounding': 'nearest'}, 'exit': {'conflict': 'exit_priority', 'known_true_exit': 'proceed', 'max_hold_days': 63, 'paused_policy': 'count_days_wait', 'pending': 'until_fill', 'risk_exit': True, 'stop_loss_anchor': 'signal_low', 'stop_loss_multiple': '0.98', 'take_profit_multiple': '1.10', 'trend_exit': True}, 'factor_layers': [], 'family_id': 'bbi-test', 'kind': 'bbi_pullback', 'missing_policy': 'block_affected', 'name': 'BBI-MA60 严格B适配测试', 'portfolio': {'add_to_existing': False, 'cross_lot_policy': 'explicit_lots_only', 'max_buy_securities': 5, 'max_positions': 10, 'max_single_weight': '0.1', 'target_weight': '0.1'}, 'price_basis': 'adjusted', 'purpose': 'engineering_test', 'schema_version': 'v04-strategy-1', 'state_policy': 'explicit_json', 'tie_break': 'security_id', 'universe': {'exclude_delisting': True, 'exclude_st': True, 'markets': ['SSE', 'SZSE'], 'min_circ_mv_yuan': '5000000000', 'include_codes': ['000001.SZ', '000019.SZ', '000038.SZ', '000065.SZ', '000158.SZ', '000501.SZ', '000520.SZ', '000538.SZ', '000576.SZ', '000597.SZ', '000617.SZ', '000637.SZ', '000667.SZ', '000687.SZ', '000709.SZ', '000729.SZ', '000758.SZ', '000785.SZ', '000805.SZ', '000826.SZ', '000858.SZ', '000886.SZ', '000909.SZ', '000929.SZ', '000957.SZ', '000977.SZ', '001201.SZ', '001221.SZ', '001248.SZ', '001285.SZ', '001317.SZ', '001356.SZ', '001388.SZ', '002004.SZ', '002022.SZ', '002040.SZ', '002058.SZ', '002076.SZ', '002094.SZ', '002112.SZ', '002130.SZ', '002148.SZ', '002166.SZ', '002184.SZ', '002202.SZ', '002220.SZ', '002238.SZ', '002256.SZ', '002275.SZ', '002293.SZ', '002311.SZ', '002329.SZ', '002347.SZ', '002365.SZ', '002383.SZ', '002401.SZ', '002419.SZ', '002437.SZ', '002455.SZ', '002473.SZ', '002491.SZ', '002509.SZ', '002528.SZ', '002546.SZ', '002564.SZ', '002582.SZ', '002600.SZ', '002618.SZ', '002636.SZ', '002654.SZ', '002672.SZ', '002690.SZ', '002709.SZ', '002729.SZ', '002748.SZ', '002768.SZ', '002787.SZ', '002807.SZ', '002826.SZ', '002846.SZ', '002865.SZ', '002884.SZ', '002903.SZ', '002923.SZ', '002943.SZ', '002963.SZ', '002983.SZ', '003002.SZ', '003021.SZ', '003041.SZ', '300015.SZ', '300033.SZ', '300051.SZ', '300070.SZ', '300088.SZ', '300106.SZ', '300125.SZ', '300143.SZ', '300161.SZ', '300179.SZ', '300197.SZ', '300215.SZ', '300233.SZ', '300251.SZ', '300269.SZ', '300287.SZ', '300305.SZ', '300323.SZ', '300341.SZ', '300359.SZ', '300378.SZ', '300396.SZ', '300414.SZ', '300432.SZ', '300450.SZ', '300468.SZ', '300486.SZ', '300504.SZ', '300522.SZ', '300541.SZ', '300560.SZ', '300579.SZ', '300597.SZ', '300615.SZ', '300633.SZ', '300652.SZ', '300670.SZ', '300688.SZ', '300707.SZ', '300726.SZ', '300747.SZ', '300767.SZ', '300785.SZ', '300804.SZ', '300822.SZ', '300840.SZ', '300858.SZ', '300877.SZ', '300895.SZ', '300913.SZ', '300933.SZ', '300953.SZ', '300972.SZ', '300991.SZ', '301009.SZ', '301028.SZ', '301048.SZ', '301068.SZ', '301088.SZ', '301108.SZ', '301128.SZ', '301155.SZ', '301175.SZ', '301195.SZ', '301215.SZ', '301234.SZ', '301263.SZ', '301285.SZ', '301305.SZ', '301323.SZ', '301353.SZ', '301373.SZ', '301396.SZ', '301468.SZ', '301510.SZ', '301536.SZ', '301569.SZ', '301596.SZ', '301628.SZ', '301677.SZ', '600001.SH', '600021.SH', '600050.SH', '600068.SH', '600086.SH', '600104.SH', '600122.SH', '600145.SH', '600166.SH', '600185.SH', '600205.SH', '600225.SH', '600243.SH', '600265.SH', '600284.SH', '600303.SH', '600323.SH', '600346.SH', '600367.SH', '600387.SH', '600409.SH', '600438.SH', '600469.SH', '600491.SH', '600512.SH', '600532.SH', '600555.SH', '600575.SH', '600593.SH', '600611.SH', '600629.SH', '600647.SH', '600665.SH', '600683.SH', '600701.SH', '600719.SH', '600737.SH', '600755.SH', '600773.SH', '600791.SH', '600809.SH', '600827.SH', '600845.SH', '600864.SH', '600882.SH', '600900.SH', '600935.SH', '600970.SH', '600990.SH', '601010.SH', '601066.SH', '601112.SH', '601162.SH', '601222.SH', '601326.SH', '601512.SH', '601606.SH', '601678.SH', '601798.SH', '601869.SH', '601921.SH', '601990.SH', '603010.SH', '603029.SH', '603051.SH', '603071.SH', '603091.SH', '603111.SH', '603130.SH', '603161.SH', '603181.SH', '603200.SH', '603219.SH', '603239.SH', '603275.SH', '603297.SH', '603318.SH', '603336.SH', '603363.SH', '603386.SH', '603416.SH', '603499.SH', '603533.SH', '603580.SH', '603607.SH', '603637.SH', '603669.SH', '603698.SH', '603725.SH', '603776.SH', '603810.SH', '603843.SH', '603880.SH', '603903.SH', '603936.SH', '603976.SH', '603997.SH', '605056.SH', '605116.SH', '605178.SH', '605268.SH', '605339.SH', '605566.SH', '688011.SH', '688031.SH', '688055.SH', '688075.SH', '688093.SH', '688113.SH', '688132.SH', '688157.SH', '688177.SH', '688196.SH', '688216.SH', '688235.SH', '688260.SH', '688281.SH', '688301.SH', '688320.SH', '688339.SH', '688363.SH', '688383.SH', '688409.SH', '688450.SH', '688496.SH', '688517.SH', '688543.SH', '688566.SH']}, 'unused_exit_types': ['trailing_stop'], 'version': 'dab65f33583ec6566741e890a2aad81acc83f0d8bf46b409e17eee06999cce7c'}
START_DATE = '2023-06-01'
END_DATE = '2026-09-30'
RUN_TOKEN = 'af9d7c86-95e5-4b34-baed-1a4c016ae587'
BUILD_SHA256 = '6b0435e41db23a126920a662f523989b658ad911abdba67f7ffde17597433316'
INITIAL_CASH = '10000000'
SEED_SESSIONS = 400
WINDOW = 80
J_THRESHOLD = -13.0
MAX_HOLD = 63
MAX_POSITIONS = 10
MAX_BUY = 5
TARGET_WEIGHT = Decimal('0.1')
GAP_GUARD = Decimal('0.98')
OPEN_GAIN_FRACTION = Decimal('0.35')
TAKE_PROFIT = Decimal('1.10')
STOP_LOSS = Decimal('0.98')
MIN_CAP_YUAN = Decimal('5000000000')
COMMISSION = Decimal('0.0001')
MIN_COMMISSION = Decimal('5')
STAMP_TAX_SELL = Decimal('0.0005')
DIVIDEND_TAX = Decimal('0.20')
POSITION_GROUPING = 'acquisition_lot_with_bonus_descendants_v1'
ZERO = Decimal(0)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def sha(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def dec(value):
    return Decimal(str(value))


def cents(value):
    return dec(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def finite(value):
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def daystr(value):
    if value is None or str(value) in ('NaT', 'nan', 'None', ''):
        return None
    return str(value)[:10]


def plain(value):
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, float):
        return value if finite(value) else None
    if hasattr(value, 'item'):
        return plain(value.item())
    return str(value)


def execution_configuration():
    return {
        'schema_version': 'daily-execution-v1', 'execution': STRATEGY['execution'],
        'kdj_mode': 'full', 'fill_model': 'full', 'participation': None,
        'exit_policy': 'frozen_close', 'dividend_tax': 'jq',
        'corporate_profile': 'joinquant_fixed20', 'quantity_mode': 'jq_100',
        'cost_profile': 'joinquant_fixed', 'stamp_tax_sell': '0.0005', 'transfer_fee': '0',
        'position_grouping': POSITION_GROUPING, 'signal_time': 'session_close',
        'execution_time': 'next_session_open', 'terminal_signal': 'not_evaluated',
        'initial_holdings': 'empty',
    }


def initialize(context):
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    set_option('order_volume_ratio', 1)
    set_benchmark('000300.XSHG')
    set_order_cost(OrderCost(open_tax=0, close_tax=float(STAMP_TAX_SELL),
                            open_commission=float(COMMISSION), close_commission=float(COMMISSION),
                            min_commission=float(MIN_COMMISSION), close_today_commission=0), type='stock')
    # JoinQuant's spread is shared between buy and sell: 0.0015 / 2 = 7.5 bp.
    set_slippage(PriceRelatedSlippage(0.0015))
    g.codes = list(CODES)
    g.history = {code: [] for code in CODES}
    g.latest = {}
    g.last_ingest = {}
    g.gaps = {}
    g.k = {code: 50.0 for code in CODES}
    g.d = {code: 50.0 for code in CODES}
    g.j = {code: None for code in CODES}
    g.bar_count = {code: 0 for code in CODES}
    g.lots, g.roots, g.pending_sells = {}, {}, {}
    g.pending_buys = []
    g.trade_ids, g.order_intents = set(), {}
    g.events, g.registrations = {}, {}
    g.corporate_unknown = {}
    g.daily, g.trades, g.orders, g.plans = [], [], [], []
    g.snapshots, g.corporate, g.inputs, g.input_blocks, g.issues = [], [], [], [], []
    g.session_days = []
    g.expected_days = [daystr(value) for value in get_trade_days(start_date=START_DATE, end_date=END_DATE)]
    g.last_cash = dec(_cash(context))
    g.last_positions = {}
    g.accounting_complete = True
    g.metadata = {'origin': 'joinquant', 'execution_mode': 'independent', 'postprocessed': False,
                  'run_token': RUN_TOKEN, 'source_build_sha256': BUILD_SHA256,
                  'initial_cash': INITIAL_CASH, 'start': START_DATE, 'end': END_DATE,
                  'strategy': STRATEGY, 'execution_config': execution_configuration(),
                  'strategy_sha256': sha(STRATEGY),
                  'execution_config_sha256': sha(execution_configuration()),
                  'seed_sessions': SEED_SESSIONS, 'price_input': 'raw_ohlc_times_post_factor',
                  'fees_source': 'native_cash_change_around_each_synchronous_order',
                  'win_rate_rule': 'closed_position_net_pnl_v1', 'position_grouping': POSITION_GROUPING,
                  'simulator_settings': {'use_real_price': True, 'avoid_future_data': True,
                                         'order_volume_ratio': 1, 'price_related_slippage': '0.0015'}}
    if cents(_cash(context)) != cents(INITIAL_CASH) or context.portfolio.positions:
        raise ValueError('Run requires the declared initial cash and an empty portfolio')
    seed_day = daystr(context.previous_date)
    listed = _listed(seed_day)
    _fetch_and_absorb([code for code in CODES if code in listed], seed_day, SEED_SESSIONS, seed=True)
    run_daily(open_trade, time='09:30')
    run_daily(after_close, time='after_close')


def _issue(day, kind, **details):
    row = {'date': day, 'kind': kind, **plain(details)}
    g.issues.append(row)
    log.info('EVIDENCE_ISSUE ' + canonical(row))


def _listed(day):
    frame = get_all_securities(types=['stock'], date=day)
    observed = frame.loc[[code for code in CODES if code in frame.index]].copy()
    observed['code'] = observed.index
    _remember_input(day, 'listed_securities', _compact(observed.to_dict('records')),
                    {'date': day, 'types': ['stock'], 'declared_pool_only': True})
    return set(str(code) for code in frame.index)


def _compact(rows):
    columns = sorted({key for row in rows for key in row})
    return {'columns': columns, 'rows': [[plain(row.get(key)) for key in columns] for row in rows]}


def _remember_input(day, kind, payload, arguments=None):
    block = {'date': day, 'kind': kind, 'arguments': arguments or {}, 'data': plain(payload)}
    g.inputs.append({'date': day, 'kind': kind, 'block_index': len(g.input_blocks),
                     'content_sha256': sha(block)})
    g.input_blocks.append(block)


def _frame(codes, end, count, fields, fq):
    if not codes:
        return pd.DataFrame()
    # Backtest get_price does not accept round=False; factor itself retains its
    # provider precision. Adjusted prices rounded to cents are never used.
    try:
        frame = get_price(codes, end_date=end, count=count, frequency='daily', fields=fields,
                          skip_paused=False, fq=fq, panel=False)
    except Exception as error:
        if len(codes) == 1:
            _issue(end, 'price_query_failed', code=codes[0], fields=fields, error=str(error))
            return pd.DataFrame()
        middle = len(codes) // 2
        parts = [_frame(codes[:middle], end, count, fields, fq),
                 _frame(codes[middle:], end, count, fields, fq)]
        return pd.concat([item for item in parts if not item.empty], ignore_index=True) if any(not item.empty for item in parts) else pd.DataFrame()
    if frame is None or len(frame) == 0:
        return pd.DataFrame()
    frame = frame.copy()
    if 'time' not in frame.columns:
        frame['time'] = frame.index
    if 'code' not in frame.columns:
        if len(codes) != 1:
            raise ValueError('Multi-security price response omitted code')
        frame['code'] = codes[0]
    return frame


def _absorb_rows(raw_rows, factor_rows, seed=False):
    factors = {(str(row['code']), daystr(row['time'])): row['factor'] for row in factor_rows}
    for raw in sorted(raw_rows, key=lambda row: (daystr(row['time']), str(row['code']))):
        code, day = str(raw['code']), daystr(raw['time'])
        if code not in g.history or (code in g.last_ingest and day <= g.last_ingest[code]):
            continue
        g.last_ingest[code] = day
        factor = factors.get((code, day))
        paused = raw.get('paused')
        if not finite(paused):
            g.gaps[code] = day
            continue
        record = {'date': day, 'code': code, 'paused': bool(paused),
                  'factor': float(factor) if finite(factor) and float(factor) > 0 else None}
        for key in ('open', 'high', 'low', 'close', 'volume', 'pre_close', 'high_limit', 'low_limit'):
            value = raw.get(key)
            record[key] = float(value) if finite(value) else None
        g.latest[code] = record
        if record['paused']:
            # A filled pause bar must never advance K/D or the 80-bar window.
            continue
        if not record['factor'] or any(record[key] is None or record[key] <= 0 for key in ('open', 'high', 'low', 'close')):
            g.gaps[code] = day
            continue
        adjusted = {'date': day, 'factor': record['factor'],
                    **{key: record[key] * record['factor'] for key in ('open', 'high', 'low', 'close')}}
        g.history[code].append(adjusted)
        g.history[code] = g.history[code][-WINDOW:]
        g.bar_count[code] += 1
        recent = g.history[code][-9:]
        top, bottom = max(row['high'] for row in recent), min(row['low'] for row in recent)
        if top > bottom:
            rsv = (adjusted['close'] - bottom) / (top - bottom) * 100.0
            g.k[code] = (rsv + 2.0 * g.k[code]) / 3.0
            g.d[code] = (g.k[code] + 2.0 * g.d[code]) / 3.0
            g.j[code] = 3.0 * g.k[code] - 2.0 * g.d[code]


def _fetch_and_absorb(codes, day, count, seed=False):
    raw = _frame(codes, day, count, ['open', 'high', 'low', 'close', 'volume', 'paused',
                                   'pre_close', 'high_limit', 'low_limit'], None)
    factor = _frame(codes, day, count, ['factor'], 'post')
    raw_rows = raw.to_dict('records') if not raw.empty else []
    factor_rows = factor.to_dict('records') if not factor.empty else []
    _absorb_rows(raw_rows, factor_rows, seed=seed)
    _remember_input(day, 'seed_prices' if seed else 'daily_prices',
                    {'raw': _compact(raw_rows), 'factor': _compact(factor_rows)},
                    {'codes': codes, 'count': count, 'end_date': day, 'frequency': 'daily',
                     'skip_paused': False, 'raw_fq': None, 'factor_fq': 'post'})
    return raw_rows


def _bbi(code):
    bars = g.history[code]
    if len(bars) < 60:
        return None, None
    closes = [bar['close'] for bar in bars]
    means = [sum(closes[-period:]) / period for period in (3, 6, 12, 24)]
    return sum(means) / 4.0, sum(closes[-60:]) / 60.0


def _cash(context):
    portfolio = context.portfolio
    return dec(portfolio.available_cash) + dec(getattr(portfolio, 'locked_cash', 0))


def _positions(context):
    result = {}
    for code, position in context.portfolio.positions.items():
        if int(position.total_amount) <= 0:
            continue
        result[code] = {'quantity': int(position.total_amount), 'closeable_quantity': int(position.closeable_amount),
                        'avg_cost': str(position.avg_cost), 'price': str(position.price),
                        'value': str(position.value)}
    return result


def _is_star(code):
    return code.startswith(('688', '689'))


def _is_chinext(code):
    return code.startswith(('300', '301', '302'))


def quantity_rule(code):
    return {'buy_min': 200 if _is_star(code) else 100, 'step': 100,
            'sell_min': 200 if _is_star(code) else 100,
            'max_order_quantity': 100000 if _is_star(code) else 300000 if _is_chinext(code) else 1000000}


def legal_buy(code, maximum):
    rule = quantity_rule(code)
    maximum = min(int(maximum), rule['max_order_quantity'])
    return 0 if maximum < rule['buy_min'] else rule['buy_min'] + (maximum - rule['buy_min']) // rule['step'] * rule['step']


def buy_reserve(price, quantity):
    notional = price * quantity
    return notional + max(notional * COMMISSION, MIN_COMMISSION)


def affordable(code, desired, cash, upper):
    rule = quantity_rule(code)
    count = (desired - rule['buy_min']) // rule['step'] if desired >= rule['buy_min'] else -1
    low, high, best = 0, count, 0
    while low <= high:
        middle = (low + high) // 2
        quantity = rule['buy_min'] + middle * rule['step']
        if buy_reserve(upper, quantity) <= cash:
            best, low = quantity, middle + 1
        else:
            high = middle - 1
    return best


def _event_terms(raw, asof):
    published = daystr(raw.get('implementation_pub_date'))
    cancelled = daystr(raw.get('bonus_cancel_pub_date'))
    if not published or published > asof or (cancelled and cancelled <= asof):
        return None
    record, ex = daystr(raw.get('a_registration_date')), daystr(raw.get('a_xr_date'))
    if not record or not ex or record >= ex:
        raise ValueError('Implemented distribution lacks valid record/ex dates')
    component_fields = ('bonus_ratio_rmb', 'dividend_ratio', 'transfer_ratio')
    present = {name: dec(raw[name]) for name in component_fields if finite(raw.get(name))}
    if not present or any(value < 0 for value in present.values()):
        raise ValueError('Implemented distribution lacks explicit economic terms')
    # STK_XR_XD is sparse: an implemented cash-only scheme has null share
    # components, and a share-only scheme has null cash. Preserve this evidence.
    cash = present.get('bonus_ratio_rmb', ZERO) / 10
    bonus = (present.get('dividend_ratio', ZERO) + present.get('transfer_ratio', ZERO)) / 10
    if cash == 0 and bonus == 0:
        return None
    terms = {'code': str(raw['code']), 'record_date': record, 'ex_date': ex,
             'implementation_pub_date': published, 'cash_gross_per_share': str(cash),
             'bonus_ratio': str(bonus), 'quantity_factor': str(1 + bonus),
             'null_components_treated_as_zero': sorted(set(component_fields) - set(present)),
             'provider_row_id': plain(raw.get('id'))}
    terms['event_id'] = 'jq-corporate-' + sha({'code': terms['code'], 'record_date': record,
                                             'ex_date': ex, 'provider_row_id': terms['provider_row_id']})[:24]
    terms['revision'] = sha(terms)
    return terms


def _corporate_query(asof, ex_day=None, record_day=None):
    table = finance.STK_XR_XD
    conditions = [table.code.in_(g.codes), table.implementation_pub_date <= asof]
    if ex_day is not None:
        conditions.append(table.a_xr_date == ex_day)
    if record_day is not None:
        conditions.append(table.a_registration_date == record_day)
    frame = finance.run_query(query(table).filter(*conditions))
    rows = frame.to_dict('records') if frame is not None and not frame.empty else []
    selected = []
    if ex_day is not None:
        g.corporate_unknown[ex_day] = set()
    for raw in rows:
        try:
            terms = _event_terms(raw, asof)
        except (ValueError, ArithmeticError) as error:
            _issue(asof, 'corporate_terms_unknown', code=str(raw.get('code')), error=str(error), raw=plain(raw))
            affected_date = daystr(raw.get('a_xr_date')) or ex_day
            if affected_date:
                g.corporate_unknown.setdefault(affected_date, set()).add(str(raw.get('code')))
            continue
        if terms is not None:
            g.events[terms['event_id']] = terms
            selected.append(terms)
    _remember_input(asof, 'corporate_query', {'raw': _compact(rows), 'parsed': selected},
                    {'implementation_pub_date_lte': asof, 'ex_date': ex_day, 'record_date': record_day})
    return selected


def planning_terms(code, raw, events):
    close = dec(raw['close'])
    matching = [event for event in events if event['code'] == code]
    factor, reference = Decimal(1), close
    for event in sorted(matching, key=lambda item: item['event_id']):
        factor *= dec(event['quantity_factor'])
        reference = (reference - dec(event['cash_gross_per_share'])) / dec(event['quantity_factor'])
    reference = cents(reference)
    if reference <= 0:
        raise ValueError('Ex-date reference is not positive')
    ratio = Decimal('0.20') if _is_star(code) or _is_chinext(code) else Decimal('0.10')
    upper, lower = cents(reference * (1 + ratio)), cents(reference * (1 - ratio))
    upper = max(upper, reference + Decimal('0.01'))
    lower = max(Decimal('0.01'), min(lower, reference - Decimal('0.01')))
    return {'reference_close': str(close), 'reference_price': str(reference), 'upper_price': str(upper),
            'lower_price': str(lower), 'buy_open_min': str(dec(raw['low']) * GAP_GUARD * reference / close),
            'buy_open_max': str(reference + (upper - reference) * OPEN_GAIN_FRACTION),
            'quantity_factor': str(factor), 'corporate_revisions': [event['revision'] for event in matching],
            'corporate_event_ids': [event['event_id'] for event in matching],
            'quantity_price': str(reference if matching else close)}


def freeze_buys(candidates, *, day, execute_day, equity, cash, occupied, events):
    result, excluded = [], []
    remaining = dec(cash)
    occupied = set(occupied)
    for candidate in candidates:
        code, raw = candidate['code'], candidate['raw']
        if len(result) >= MAX_BUY or len(occupied) >= MAX_POSITIONS:
            excluded.append({'code': code, 'reason': 'portfolio_limit'})
            continue
        terms = planning_terms(code, raw, events)
        target = int((dec(equity) * TARGET_WEIGHT / dec(terms['quantity_price'])).to_integral_value(rounding=ROUND_FLOOR))
        desired = legal_buy(code, target)
        quantity = affordable(code, desired, remaining, dec(terms['upper_price']))
        if not quantity:
            excluded.append({'code': code, 'reason': 'cash_or_minimum'})
            continue
        reserve = buy_reserve(dec(terms['upper_price']), quantity)
        result.append({'code': code, 'signal_date': day, 'execute_date': execute_day,
                       'quantity': quantity, 'desired_quantity': desired, 'target_quantity': target,
                       'target_equity': str(equity), 'reserve': str(reserve), 'rank_market_cap_yuan': candidate['market_cap_yuan'],
                       'signal_low': str(raw['low']), 'signal_factor': str(raw['factor']),
                       'rule': quantity_rule(code), **terms})
        remaining -= reserve
        occupied.add(code)
    return result, excluded


def _market_caps(day, codes):
    if not codes:
        return {}
    frame = get_fundamentals(query(valuation.code, valuation.circulating_market_cap).filter(valuation.code.in_(codes)), date=day)
    rows = frame.to_dict('records') if frame is not None and not frame.empty else []
    _remember_input(day, 'market_caps', _compact(rows), {'codes': codes, 'date': day})
    return {str(row['code']): dec(row['circulating_market_cap']) * Decimal(100000000)
            for row in rows if finite(row.get('circulating_market_cap'))}


def _security_sort_key(code):
    # Native security_id order compares the exchange before its numeric code.
    return ('SH' if code.endswith('.XSHG') else 'SZ', code[:6])


def _choose_candidates(day, listed, caps, current):
    held = {lot['code'] for lot in g.lots.values() if lot['quantity'] > 0}
    selling = {g.lots[identity]['code'] for identity in g.pending_sells if identity in g.lots}
    rows = []
    for code in g.codes:
        raw, history = g.latest.get(code), g.history[code]
        if code not in listed or code in held | selling or not raw or raw['date'] != day or raw['paused']:
            continue
        # 80 is the trailing-window cap. The longest MA needs 60 effective bars,
        # which is also the native strategy's first eligible observation.
        if len(history) < 60 or history[-1]['date'] != day or not raw['factor'] or (g.gaps.get(code) and g.gaps[code] >= history[0]['date']):
            continue
        security = current[code]
        if security.is_st or '退' in str(security.name):
            continue
        cap = caps.get(code)
        if cap is None or cap < MIN_CAP_YUAN:
            continue
        bbi, ma60 = _bbi(code)
        j = g.j[code]
        if bbi is not None and bbi > ma60 and j is not None and j < J_THRESHOLD:
            rows.append({'code': code, 'market_cap_yuan': str(cap), 'bbi': repr(bbi),
                         'ma60': repr(ma60), 'j': repr(j), 'raw': raw})
    rows.sort(key=lambda row: (-dec(row['market_cap_yuan']), _security_sort_key(row['code'])))
    return rows


def _queue_exits(day, current):
    for identity, lot in g.lots.items():
        if lot['quantity'] <= 0:
            continue
        code = lot['code']
        raw = g.latest.get(code)
        if not raw or raw['date'] != day or not g.history[code]:
            _issue(day, 'held_exit_input_missing', code=code, lot_id=identity)
            continue
        root = g.roots[lot['root_id']]
        history = g.history[code]
        reasons = []
        if raw['factor'] is not None and raw['close'] is not None and (raw['paused'] or raw['low'] is not None):
            factor, close = dec(raw['factor']), dec(raw['close'])
            low = close if raw['paused'] else dec(raw['low'])
            if low < dec(root['signal_low']) * dec(root['signal_factor']) / factor * STOP_LOSS:
                reasons.append('stop_loss')
            bought_adjusted = root['buy_price_weighted'] * dec(root['buy_factor'])
            if close * factor >= bought_adjusted * TAKE_PROFIT:
                reasons.append('take_profit')
        bbi, ma60 = _bbi(code)
        if bbi is not None and bbi < ma60:
            reasons.append('trend')
        held_days = sum(root['open_date'] <= value <= day for value in g.session_days)
        if held_days >= MAX_HOLD:
            reasons.append('time')
        security = current[code]
        if security.is_st or '退' in str(security.name):
            reasons.append('risk_state')
        if reasons and identity not in g.pending_sells:
            g.pending_sells[identity] = {'lot_id': identity, 'code': code, 'signal_date': day,
                                        'quantity': lot['quantity'], 'reasons': reasons}


def _registration(event):
    identity = event['event_id']
    if identity in g.registrations:
        return g.registrations[identity]
    record_day = event['record_date']
    snapshot = next((item for item in reversed(g.snapshots) if item['date'] == record_day), None)
    if snapshot is None:
        if record_day < START_DATE:
            return []
        _issue(event['ex_date'], 'record_snapshot_missing', event_id=identity, record_date=record_day)
        g.accounting_complete = False
        return []
    return [item for item in snapshot['lots'] if item['code'] == event['code'] and item['quantity'] > 0]


def _allocate_amount(amount, weighted):
    total = sum((weight for _, weight in weighted), ZERO)
    result, assigned, cumulative = {}, ZERO, ZERO
    for index, (identity, weight) in enumerate(weighted):
        cumulative += weight
        allocation = amount if index == len(weighted) - 1 else amount * cumulative / total if total else ZERO
        result[identity] = allocation - assigned
        assigned = allocation
    return result


def _observe_native_corporate(context, day, events):
    actual, cash = _positions(context), _cash(context)
    delta_cash = cash - g.last_cash
    observations = {'date': day, 'cash_before': str(g.last_cash), 'cash_after': str(cash),
                    'cash_delta': str(delta_cash), 'positions_before': g.last_positions,
                    'positions_after': actual, 'events': events, 'allocations': []}
    by_code = {}
    for event in events:
        by_code.setdefault(event['code'], []).append(event)
    cash_expected, cash_parts = ZERO, []
    for code in sorted(set(actual) | set(g.last_positions)):
        old = g.last_positions.get(code, {}).get('quantity', 0)
        new = actual.get(code, {}).get('quantity', 0)
        extra = new - old
        if not extra:
            continue
        entitled = []
        for event in by_code.get(code, []):
            for lot in _registration(event):
                weight = dec(lot['quantity']) * dec(event['bonus_ratio'])
                if weight > 0:
                    entitled.append((lot, event, weight))
        if extra < 0 or not entitled:
            g.accounting_complete = False
            _issue(day, 'native_share_change_unattributed', code=code, quantity_delta=extra)
            continue
        total_weight, assigned, cumulative = sum((item[2] for item in entitled), ZERO), 0, ZERO
        for original, event, weight in entitled:
            cumulative += weight
            total = int((dec(extra) * cumulative / total_weight).to_integral_value(rounding=ROUND_FLOOR))
            quantity, assigned = total - assigned, total
            if not quantity:
                continue
            parent_id = original['lot_id']
            lot_id = parent_id + ':' + event['event_id']
            parent = g.lots[parent_id]
            g.lots[lot_id] = {'lot_id': lot_id, 'root_id': parent['root_id'], 'parent_lot_id': parent_id,
                             'code': code, 'quantity': quantity, 'buy_date': parent['buy_date'],
                             'created_date': day, 'sellable_date': day}
            root = g.roots[parent['root_id']]
            root['bonus_quantity'] += quantity
            root['lot_ids'].append(lot_id)
            root['distribution_event_ids'].append(event['event_id'])
            if parent_id in g.pending_sells:
                g.pending_sells[lot_id] = {**g.pending_sells[parent_id], 'lot_id': lot_id, 'quantity': quantity}
            observations['allocations'].append({'kind': 'bonus', 'event_id': event['event_id'],
                                                 'lot_id': lot_id, 'parent_lot_id': parent_id,
                                                 'quantity': quantity, 'expected_quantity': str(weight)})
    for event in events:
        cash_per_share = dec(event['cash_gross_per_share'])
        for lot in _registration(event):
            gross = cash_per_share * lot['quantity']
            if gross:
                tax = gross * DIVIDEND_TAX
                cash_expected += gross - tax
                cash_parts.append({'event': event, 'lot': lot, 'gross': gross, 'tax': tax, 'net': gross - tax})
    if abs(delta_cash - cash_expected) <= Decimal('0.0000001') and cash_parts:
        native_net = _allocate_amount(delta_cash, [(index, item['net']) for index, item in enumerate(cash_parts)])
        for index, item in enumerate(cash_parts):
            item['net'] = native_net[index]
            item['tax'] = item['gross'] - item['net']
            item['source'] = 'finance_terms_reconciled_native_cash_float_residual_allocated'
    elif delta_cash != cash_expected:
        # A single distribution can be proved from the native wallet delta.
        # Multiple differing distributions cannot be assigned by assumption.
        identities = {(item['event']['event_id'], item['lot']['root_id']) for item in cash_parts}
        if len(identities) == 1 and delta_cash >= 0:
            for item in cash_parts:
                item['net'] = delta_cash
                item['gross'] = delta_cash / (1 - DIVIDEND_TAX)
                item['tax'] = item['gross'] - delta_cash
                item['source'] = 'single_native_cash_delta_fixed20'
                break
            if len(cash_parts) > 1:
                # One root can contain several registered lots: allocate once.
                first = cash_parts[0]
                cash_parts = [first]
        else:
            g.accounting_complete = False
            _issue(day, 'native_dividend_cash_unattributed', observed=str(delta_cash), expected=str(cash_expected),
                   events=[item['event']['event_id'] for item in cash_parts])
            cash_parts = []
    for item in cash_parts:
        lot, event = item['lot'], item['event']
        root = g.roots[lot['root_id']]
        root['cash_distributions'] += item['gross']
        root['dividend_tax'] += item['tax']
        root['distribution_event_ids'].append(event['event_id'])
        observations['allocations'].append({'kind': 'cash', 'root_id': lot['root_id'], 'lot_id': lot['lot_id'],
                                             'event_id': event['event_id'], 'gross': str(item['gross']),
                                             'tax': str(item['tax']), 'amount': str(item['net']),
                                             'source': item.get('source', 'finance_terms_reconciled_to_native_cash')})
    if delta_cash or any(item['quantity'] != g.last_positions.get(code, {}).get('quantity', 0)
                         for code, item in actual.items()) or events:
        g.corporate.append(observations)
    for event in events:
        g.registrations.pop(event['event_id'], None)
    _check_shares(context, day)


def _check_shares(context, day):
    expected = {}
    for lot in g.lots.values():
        if lot['quantity']:
            expected[lot['code']] = expected.get(lot['code'], 0) + lot['quantity']
    actual = {code: row['quantity'] for code, row in _positions(context).items()}
    if expected != actual:
        g.accounting_complete = False
        _issue(day, 'share_ledger_mismatch', expected=expected, actual=actual)


def _raw_trade(identity, trade, day, code=None):
    intent = g.order_intents.get(day + ':' + str(trade.order_id), {})
    return {'trade_id': day + ':' + str(identity), 'native_trade_id': str(identity),
            'order_id': day + ':' + str(trade.order_id), 'native_order_id': str(trade.order_id),
            'code': code or intent.get('code') or str(getattr(trade, 'security', 'unknown')),
            'quantity': int(trade.amount), 'price': str(trade.price),
            'time': str(trade.time), 'date': day,
            'native_fields': {name: plain(getattr(trade, name)) for name in
                              ('commission', 'tax', 'fee', 'side', 'is_buy') if hasattr(trade, name)}}


def _apply_fill(trade, intent, fee, factor):
    side, code, quantity = intent['side'], intent['code'], trade['quantity']
    notional = dec(trade['price']) * quantity
    if side == 'buy':
        lot_id = 'jq-lot-' + trade['order_id']
        if lot_id not in g.lots:
            g.lots[lot_id] = {'lot_id': lot_id, 'root_id': lot_id, 'code': code, 'quantity': 0,
                             'buy_date': trade['date'], 'created_date': trade['date'], 'sellable_date': None}
            g.roots[lot_id] = {'position_id': lot_id, 'security_id': code, 'code': code,
                              'open_date': trade['date'], 'close_date': None,
                              'buy_notional': ZERO, 'sell_notional': ZERO, 'fees': ZERO,
                              'cash_distributions': ZERO, 'dividend_tax': ZERO,
                              'bought_quantity': 0, 'bonus_quantity': 0, 'sold_quantity': 0,
                              'buy_price_weighted': ZERO, 'buy_factor': str(factor),
                              'signal_low': intent['signal_low'], 'signal_factor': intent['signal_factor'],
                              'lot_ids': [lot_id], 'fill_ids': [], 'distribution_event_ids': []}
        lot, root = g.lots[lot_id], g.roots[lot_id]
        lot['quantity'] += quantity
        root['buy_notional'] += notional
        root['bought_quantity'] += quantity
        root['buy_price_weighted'] = root['buy_notional'] / root['bought_quantity']
    else:
        lot_id = intent['lot_id']
        lot = g.lots[lot_id]
        root = g.roots[lot['root_id']]
        if quantity > lot['quantity']:
            raise ValueError('Native fill exceeds the explicitly selected lot')
        lot['quantity'] -= quantity
        root['sell_notional'] += notional
        root['sold_quantity'] += quantity
        root['close_date'] = trade['date']
    root['fees'] += fee
    root['fill_ids'].append(trade['trade_id'])
    row = {**trade, 'side': side, 'lot_id': lot_id, 'root_id': lot['root_id'],
           'notional': str(notional), 'fees': str(fee), 'factor': str(factor)}
    g.trades.append(row)
    g.trade_ids.add(trade['trade_id'])
    log.info('FILL ' + canonical(row))


def _submit(context, day, intent, opening, factor):
    code, side, quantity = intent['code'], intent['side'], int(intent['quantity'])
    before_cash = _cash(context)
    before_ids = {day + ':' + str(key) for key in get_trades()}
    if _is_star(code):
        protect = cents(min(dec(opening['high_limit']), dec(opening['open']) * Decimal('1.02')) if side == 'buy'
                        else max(dec(opening['low_limit']), dec(opening['open']) * Decimal('0.98')))
        submitted = order(code, quantity if side == 'buy' else -quantity, style=MarketOrderStyle(float(protect)))
    else:
        submitted = order(code, quantity if side == 'buy' else -quantity)
    after_cash = _cash(context)
    native_id = str(submitted.order_id) if submitted is not None else None
    order_id = day + ':' + native_id if native_id is not None else None
    row = {'date': day, 'intent': plain(intent), 'opening': opening, 'native_order_id': native_id,
           'order_id': order_id, 'cash_before': str(before_cash), 'cash_after': str(after_cash),
           'status': str(submitted.status) if submitted is not None else 'no_order',
           'filled': int(submitted.filled) if submitted is not None else 0}
    g.orders.append(row)
    if submitted is None:
        return 0
    g.order_intents[order_id] = intent
    new = [_raw_trade(key, value, day, code=code) for key, value in get_trades().items()
           if day + ':' + str(key) not in before_ids and str(value.order_id) == native_id]
    notional = sum((dec(trade['price']) * trade['quantity'] for trade in new), ZERO)
    cash_change = after_cash - before_cash
    fee = -cash_change - notional if side == 'buy' else notional - cash_change
    if fee < 0 or sum(trade['quantity'] for trade in new) != int(submitted.filled):
        g.accounting_complete = False
        _issue(day, 'native_fill_not_synchronous_or_cash_unexplained', order=row, trades=new, fee=str(fee))
        return 0
    allocated = _allocate_amount(fee, [(trade['trade_id'], dec(trade['price']) * trade['quantity']) for trade in new])
    for trade in new:
        _apply_fill(trade, intent, allocated[trade['trade_id']], factor)
    if int(submitted.filled) < quantity:
        cancel_order(submitted)
    return sum(trade['quantity'] for trade in new)


def _opening_rows(day, codes):
    if not codes:
        return {}, {}
    # Only fields that exist at the opening auction are requested for E.
    frame = _frame(codes, day, 1, ['open', 'pre_close', 'high_limit', 'low_limit', 'paused'], None)
    factor = _frame(codes, day, 1, ['factor'], 'post')
    rows = frame.to_dict('records') if not frame.empty else []
    factors = factor.to_dict('records') if not factor.empty else []
    _remember_input(day, 'opening_terms', {'raw': _compact(rows), 'factor': _compact(factors)},
                    {'codes': codes, 'date': day, 'time': '09:30', 'count': 1})
    mapped = {str(row['code']): {key: float(row[key]) for key in ('open', 'pre_close', 'high_limit', 'low_limit', 'paused')
                                if finite(row.get(key))}
              for row in rows if daystr(row['time']) == day}
    fmapped = {str(row['code']): float(row['factor']) for row in factors
              if daystr(row['time']) == day and finite(row.get('factor')) and float(row['factor']) > 0}
    return mapped, fmapped


def _can_attempt(row, side):
    if not row or any(not finite(row.get(key)) or row[key] <= 0 for key in ('open', 'high_limit', 'low_limit')):
        return False
    if row.get('paused') != 0:
        return False
    return row['open'] < row['high_limit'] if side == 'buy' else row['open'] > row['low_limit']


def open_trade(context):
    day = daystr(context.current_dt)
    if not START_DATE <= day <= END_DATE:
        return
    events = _corporate_query(day, ex_day=day)
    _observe_native_corporate(context, day, events)
    codes = sorted({intent['code'] for intent in g.pending_buys} |
                   {intent['code'] for intent in g.pending_sells.values()})
    market, factors = _opening_rows(day, codes)
    for lot_id in list(g.pending_sells):
        intent, lot = g.pending_sells[lot_id], g.lots[lot_id]
        if lot['quantity'] <= 0:
            g.pending_sells.pop(lot_id)
            continue
        code = intent['code']
        row = market.get(code)
        if code in g.corporate_unknown.get(day, set()) or not _can_attempt(row, 'sell') or code not in factors:
            continue
        position = context.portfolio.positions.get(code)
        if position is None or int(position.closeable_amount) < lot['quantity']:
            continue
        _submit(context, day, {**intent, 'side': 'sell', 'quantity': lot['quantity']}, row, factors[code])
        if lot['quantity'] == 0:
            g.pending_sells.pop(lot_id, None)
        else:
            g.pending_sells[lot_id]['quantity'] = lot['quantity']
    for intent in g.pending_buys:
        code, row = intent['code'], market.get(intent['code'])
        if (intent['execute_date'] != day or code in g.corporate_unknown.get(day, set())
                or not _can_attempt(row, 'buy') or code not in factors):
            continue
        today_revisions = {event['revision'] for event in events if event['code'] == code}
        if today_revisions - set(intent['corporate_revisions']):
            g.orders.append({'date': day, 'intent': intent, 'status': 'cancelled',
                             'reason': 'corporate_event_not_in_frozen_inputs'})
            continue
        price = dec(row['open'])
        if price < dec(intent['buy_open_min']) or price > dec(intent['buy_open_max']):
            continue
        # Quantity never grows or shrinks at E; insufficient cash is a rejection.
        _submit(context, day, {**intent, 'side': 'buy'}, row, factors[code])
    g.pending_buys = []
    _check_shares(context, day)


def _closed_positions():
    pending_roots = {lot['root_id'] for rows in g.registrations.values() for lot in rows}
    closed, opened = [], []
    for identity, root in g.roots.items():
        remaining = sum(g.lots[lot_id]['quantity'] for lot_id in root['lot_ids'])
        row = {key: value for key, value in root.items() if key not in
               ('buy_price_weighted', 'buy_factor', 'signal_low', 'signal_factor')}
        row['remaining_quantity'] = remaining
        row['pending_registered_rights'] = identity in pending_roots
        row['distribution_event_ids'] = sorted(set(row['distribution_event_ids']))
        row['net_pnl'] = root['sell_notional'] - root['buy_notional'] - root['fees'] + root['cash_distributions'] - root['dividend_tax']
        if not remaining and identity not in pending_roots:
            closed.append(plain(row))
        else:
            row['net_cash_flow'] = row.pop('net_pnl')
            row['last_sell_date'] = row.pop('close_date')
            opened.append(plain(row))
    closed.sort(key=lambda item: (item['close_date'], item['position_id']))
    return closed, opened


def write_file_chunks(path, content, chunk_chars=4 * 1024 * 1024):
    """Preserve one UTF-8 file while staying below JQ's per-call size limit."""
    if not content:
        write_file(path, '', append=False)
        return
    for index, offset in enumerate(range(0, len(content), chunk_chars)):
        write_file(path, content[offset:offset + chunk_chars], append=index > 0)


def _export(context):
    closed, opened = _closed_positions()
    expected_cash = dec(INITIAL_CASH) + sum((root['sell_notional'] - root['buy_notional'] - root['fees']
                    + root['cash_distributions'] - root['dividend_tax'] for root in g.roots.values()), ZERO)
    if cents(expected_cash) != cents(_cash(context)):
        g.accounting_complete = False
        _issue(daystr(context.current_dt), 'cash_ledger_mismatch', expected=str(expected_cash), actual=str(_cash(context)))
    input_body = canonical({'schema_version': 'joinquant-independent-inputs-v1', 'blocks': g.input_blocks})
    input_file = {'path': 'bbi_independent_inputs.json',
                  'sha256': hashlib.sha256(input_body.encode('utf-8')).hexdigest(),
                  'blocks': len(g.input_blocks), 'bytes': len(input_body.encode('utf-8'))}
    write_file_chunks(input_file['path'], input_body)
    body = {'schema_version': 'joinquant-independent-evidence-v1', 'metadata': g.metadata,
            'calendar': g.session_days, 'daily': g.daily, 'trades': g.trades, 'orders': g.orders,
            'plans': g.plans, 'corporate': g.corporate, 'position_snapshots': g.snapshots,
            'closed_trades': closed, 'open_positions': opened,
            'closed_trades_complete': g.accounting_complete, 'inputs': g.inputs, 'issues': g.issues,
            'input_file': input_file, 'data_sha256': sha(g.inputs),
            'last_completed_date': g.session_days[-1] if g.session_days else None,
            'run_complete': g.session_days == g.expected_days}
    write_file_chunks('bbi_independent_result.json', canonical(plain(body)))


def after_close(context):
    day = daystr(context.current_dt)
    if not START_DATE <= day <= END_DATE:
        return
    # The daily model does not leave platform orders alive overnight. Our
    # explicit sell obligation survives cancellation and is retried next open.
    for native_order in get_open_orders().values():
        cancel_order(native_order)
    unrecorded = [_raw_trade(key, value, day) for key, value in get_trades().items()
                  if day + ':' + str(key) not in g.trade_ids]
    if unrecorded:
        g.accounting_complete = False
        _issue(day, 'unrecorded_native_trades', trades=unrecorded)
    g.session_days.append(day)
    listed = _listed(day)
    active_codes = [code for code in g.codes if code in listed or code in context.portfolio.positions]
    _fetch_and_absorb(active_codes, day, 1)
    positions, cash = _positions(context), _cash(context)
    snapshot = {'date': day, 'cash': str(cash), 'positions': positions,
                'lots': [plain(lot) for lot in g.lots.values() if lot['quantity'] > 0]}
    g.snapshots.append(snapshot)
    registered = _corporate_query(day, record_day=day)
    for event in registered:
        g.registrations[event['event_id']] = [dict(lot) for lot in snapshot['lots'] if lot['code'] == event['code']]
    mark = {'date': day, 'equity': str(context.portfolio.total_value), 'cash': str(cash),
            'holdings_value': str(context.portfolio.positions_value), 'positions': positions}
    g.daily.append(mark)
    g.last_cash, g.last_positions = cash, positions
    _check_shares(context, day)
    log.info('NAV ' + canonical(mark))
    if day != END_DATE:
        sessions = [daystr(value) for value in get_trade_days(start_date=day, count=2)]
        if len(sessions) != 2 or sessions[0] != day:
            raise ValueError('Cannot identify the next exchange session')
        execute_day = sessions[1]
        current = get_current_data()
        _remember_input(day, 'current_risk_state',
                        [{'code': code, 'is_st': bool(current[code].is_st), 'name': str(current[code].name),
                          'paused': bool(current[code].paused)} for code in active_codes],
                        {'observed_at': str(context.current_dt)})
        _queue_exits(day, current)
        caps = _market_caps(day, active_codes)
        candidates = _choose_candidates(day, listed, caps, current)
        events = _corporate_query(day, ex_day=execute_day)
        blocked = g.corporate_unknown.get(execute_day, set())
        candidates = [item for item in candidates if item['code'] not in blocked]
        buys, excluded = freeze_buys(candidates, day=day, execute_day=execute_day,
                                    equity=dec(context.portfolio.total_value), cash=cash,
                                    occupied=positions, events=events)
        g.pending_buys = buys
        g.plans.append({'signal_date': day, 'execute_date': execute_day, 'frozen_cash': str(cash),
                        'frozen_equity': str(context.portfolio.total_value), 'candidates': candidates,
                        'buys': buys, 'sells': plain(list(g.pending_sells.values())), 'excluded': excluded})
    if day == END_DATE:
        _export(context)
