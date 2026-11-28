# -*- coding: utf-8 -*-
"""Independent native JoinQuant matrix strategy and ledger evidence.

No local prices, signals, orders or account values enter this program. The
declared security identities and strategy definitions are the shared experiment.
Signals use completed daily bars; orders are sized and cash-reserved at that
close, then attempted at the next 09:30. The simulator owns every cash/share
change, including its dividend treatment. Attribution never changes NAV.

Each generated source binds one case, native account, output path and run token.
Only this audit copy is changed; the PR#1 production baseline remains frozen.
"""
from jqdata import *
from builtins import any, all, sum, min, max
from jqdata import finance
import pandas as pd
import hashlib
import json
import math
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP


# Replaced by build_cases.py with one immutable experiment contract.
CASE = {'id': 'F01_BP', 'kind': 'bp', 'strategy': {'name': '华泰净资产市值比 BP', 'family_id': 'external-ten-F01_BP', 'kind': 'python', 'purpose': '外部来源策略精度核验；规则及适配见冻结protocol.json', 'price_basis': 'adjusted', 'universe': {'markets': ['SSE', 'SZSE'], 'exclude_st': True, 'exclude_delisting': True, 'min_circ_mv_yuan': None, 'include_codes': ['000001.SZ', '000060.SZ', '000423.SZ', '000623.SZ', '000725.SZ', '000800.SZ', '000927.SZ', '002001.SZ', '002142.SZ', '002405.SZ', '600009.SH', '600031.SH', '600089.SH', '600125.SH', '600177.SH', '600256.SH', '600316.SH', '600395.SH', '600500.SH', '600549.SH', '600642.SH', '600717.SH', '600811.SH', '600879.SH', '600999.SH', '601111.SH', '601288.SH', '601558.SH', '601717.SH', '601898.SH']}, 'entry': {'window': 80, 'threshold': '0'}, 'portfolio': {'target_weight': '0.30', 'max_single_weight': '1', 'max_positions': 3, 'max_buy_securities': 30, 'add_to_existing': False, 'cross_lot_policy': 'explicit_lots_only'}, 'exit': {'stop_loss_multiple': None, 'stop_loss_anchor': 'signal_low', 'take_profit_multiple': None, 'max_hold_days': 20, 'trend_exit': False, 'risk_exit': True, 'paused_policy': 'count_days_wait', 'conflict': 'exit_priority', 'pending': 'until_fill', 'known_true_exit': 'proceed'}, 'execution': {'model': 'strict_b', 'cash_policy': 'shrink_before_publish', 'commission_rate': '0.0001', 'minimum_commission': '5', 'slippage_bps': '7.5', 'quantity_reference': 'signal_close', 'reserve': 'known_upper_price_plus_fees', 'price_rounding': 'nearest'}, 'buy_conditions': None, 'factor_layers': [], 'missing_policy': 'block_affected', 'tie_break': 'security_id', 'unused_exit_types': ['trailing_stop'], 'state_policy': 'explicit_json', 'parameters': {'case_id': 'F01_BP', 'signal_start': '2012-01-04', 'last_signal': '2026-09-30', 'weight': '0.30', 'direction': 1, 'security_ids': ['CN_A_SZ_SDB_1991', 'VENDOR_IDENTITY_SZSE_000060_19970123', 'VENDOR_IDENTITY_SZSE_000423_19960729', 'VENDOR_IDENTITY_SZSE_000623_19961028', 'VENDOR_IDENTITY_SZSE_000725_20010112', 'VENDOR_IDENTITY_SZSE_000800_19970618', 'VENDOR_IDENTITY_SZSE_000927_19990727', 'VENDOR_IDENTITY_SZSE_002001_20040625', 'VENDOR_IDENTITY_SZSE_002142_20070719', 'VENDOR_IDENTITY_SZSE_002405_20100518', 'VENDOR_IDENTITY_SSE_600009_19980218', 'VENDOR_IDENTITY_SSE_600031_20030703', 'VENDOR_IDENTITY_SSE_600089_19970618', 'VENDOR_IDENTITY_SSE_600125_19980511', 'VENDOR_IDENTITY_SSE_600177_19981119', 'VENDOR_IDENTITY_SSE_600256_20000526', 'VENDOR_IDENTITY_SSE_600316_20001215', 'VENDOR_IDENTITY_SSE_600395_20010531', 'VENDOR_IDENTITY_SSE_600500_20000301', 'VENDOR_IDENTITY_SSE_600549_20021107', 'VENDOR_IDENTITY_SSE_600642_19930416', 'VENDOR_IDENTITY_SSE_600717_19960614', 'VENDOR_IDENTITY_SSE_600811_19940106', 'VENDOR_IDENTITY_SSE_600879_19951115', 'VENDOR_IDENTITY_SSE_600999_20091117', 'VENDOR_IDENTITY_SSE_601111_20060818', 'VENDOR_IDENTITY_SSE_601288_20100715', 'VENDOR_IDENTITY_SSE_601558_20110113', 'VENDOR_IDENTITY_SSE_601717_20100803', 'VENDOR_IDENTITY_SSE_601898_20080201']}, 'source': 'import math\n\ndef evaluate(context, parameters, state):\n    day=context["date"]\n    phase=context["phase"]\n    if day > parameters["last_signal"]:\n        return {"candidates":[],"exits":[],"state":{}}\n    state={"date":day,"values":{},"ranked":[]}\n    candidates=[]\n    actions={}\n    for sid in context["securities"]:\n        row=context["current"].get(sid)\n        rows=context["history"].get(sid) or []\n        if not row or row.get("suspended") or not rows or rows[-1]["date"]!=day:\n            continue\n        if context["membership"][sid]["status"]!="included":\n            continue\n        if any(rows[0]["date"] <= gap <= day for gap in context["history_gaps"].get(sid,[])):\n            continue\n        if any(x.get("close") is None or x.get("adj_factor") is None for x in rows):\n            continue\n        anchor=float(rows[-1]["adj_factor"])\n        prices=[float(x["close"])*float(x["adj_factor"])/anchor for x in rows]\n        value=None\n        action=0\n        if row.get("pb_ratio") is not None and float(row["pb_ratio"])!=0:\n            value=1.0/float(row["pb_ratio"])\n        if value is not None and math.isfinite(value):\n            state["values"][sid]=value\n            if not row.get("st") and not row.get("delisting"):\n                candidates.append({"security_id":sid,"score":str(value*parameters["direction"]),"target_weight":"0.30","anchors":{"signal_date":day,"signal_close":row["close"],"signal_low":row["low"]},"reason":parameters["case_id"]})\n    candidates.sort(key=lambda x:(-float(x["score"]),x["security_id"]))\n    state["ranked"]=[x["security_id"] for x in candidates]\n    count=sum(parameters["signal_start"]<=d<=day for d in context["calendar_through_date"])-1\n    rebalance=count>=0 and count%21==0\n    state["rebalance"]=rebalance\n    if not rebalance:\n        state={"date":day,"rebalance":False}\n    return {"candidates":candidates if rebalance and phase=="new_opportunities" else [],"exits":[],"state":state}\n', 'schema_version': 'v04-strategy-1', 'version': '89d89e4a14bc26ed6d6b75cbf4ee08fb7dd5bdb2da6a967f6b5c968b20d42319'}, 'jq_codes': ['000001.XSHE', '000060.XSHE', '000423.XSHE', '000623.XSHE', '000725.XSHE', '000800.XSHE', '000927.XSHE', '002001.XSHE', '002142.XSHE', '002405.XSHE', '600009.XSHG', '600031.XSHG', '600089.XSHG', '600125.XSHG', '600177.XSHG', '600256.XSHG', '600316.XSHG', '600395.XSHG', '600500.XSHG', '600549.XSHG', '600642.XSHG', '600717.XSHG', '600811.XSHG', '600879.XSHG', '600999.XSHG', '601111.XSHG', '601288.XSHG', '601558.XSHG', '601717.XSHG', '601898.XSHG'], 'security_ids': {'000001.XSHE': 'CN_A_SZ_SDB_1991', '000060.XSHE': 'VENDOR_IDENTITY_SZSE_000060_19970123', '000423.XSHE': 'VENDOR_IDENTITY_SZSE_000423_19960729', '000623.XSHE': 'VENDOR_IDENTITY_SZSE_000623_19961028', '000725.XSHE': 'VENDOR_IDENTITY_SZSE_000725_20010112', '000800.XSHE': 'VENDOR_IDENTITY_SZSE_000800_19970618', '000927.XSHE': 'VENDOR_IDENTITY_SZSE_000927_19990727', '002001.XSHE': 'VENDOR_IDENTITY_SZSE_002001_20040625', '002142.XSHE': 'VENDOR_IDENTITY_SZSE_002142_20070719', '002405.XSHE': 'VENDOR_IDENTITY_SZSE_002405_20100518', '600009.XSHG': 'VENDOR_IDENTITY_SSE_600009_19980218', '600031.XSHG': 'VENDOR_IDENTITY_SSE_600031_20030703', '600089.XSHG': 'VENDOR_IDENTITY_SSE_600089_19970618', '600125.XSHG': 'VENDOR_IDENTITY_SSE_600125_19980511', '600177.XSHG': 'VENDOR_IDENTITY_SSE_600177_19981119', '600256.XSHG': 'VENDOR_IDENTITY_SSE_600256_20000526', '600316.XSHG': 'VENDOR_IDENTITY_SSE_600316_20001215', '600395.XSHG': 'VENDOR_IDENTITY_SSE_600395_20010531', '600500.XSHG': 'VENDOR_IDENTITY_SSE_600500_20000301', '600549.XSHG': 'VENDOR_IDENTITY_SSE_600549_20021107', '600642.XSHG': 'VENDOR_IDENTITY_SSE_600642_19930416', '600717.XSHG': 'VENDOR_IDENTITY_SSE_600717_19960614', '600811.XSHG': 'VENDOR_IDENTITY_SSE_600811_19940106', '600879.XSHG': 'VENDOR_IDENTITY_SSE_600879_19951115', '600999.XSHG': 'VENDOR_IDENTITY_SSE_600999_20091117', '601111.XSHG': 'VENDOR_IDENTITY_SSE_601111_20060818', '601288.XSHG': 'VENDOR_IDENTITY_SSE_601288_20100715', '601558.XSHG': 'VENDOR_IDENTITY_SSE_601558_20110113', '601717.XSHG': 'VENDOR_IDENTITY_SSE_601717_20100803', '601898.XSHG': 'VENDOR_IDENTITY_SSE_601898_20080201'}, 'start': '2012-01-04', 'end': '2026-10-08', 'initial_cash': '1000000', 'seed_sessions': 400, 'seed_start': None, 'output_prefix': 'extten_F01_BP_662925137dde_observerv2', 'baseline_commit': '2ecfbd9', 'execution_config': {'cost_profile': 'joinquant_fixed', 'signal_time': 'session_close', 'execution_time': 'next_session_open', 'quantity_mode': 'jq_100', 'terminal_signal': 'not_evaluated'}, 'local_history_contract': 'max(80,entry.window) effective unpaused bars'}
STRATEGY = CASE['strategy']
CODES = CASE['jq_codes']
SECURITY_IDS = CASE['security_ids']
START_DATE, END_DATE = CASE['start'], CASE['end']
RUN_TOKEN = '662925137dde'
BUILD_SHA256 = '3c68f5ccf2088eb118f75c7ef4a19c187a9fe02c812fc941e56ac443dc0a1efa'
INITIAL_CASH = str(CASE['initial_cash'])
SEED_SESSIONS = int(CASE.get('seed_sessions', 400))
SEED_START = CASE.get('seed_start')
KDJ_MODE = CASE.get('kdj_mode')
WINDOW = max(80, int(STRATEGY['entry']['window']) + 1,
             max([1] + [int(layer['factor']['window']) + 1 for layer in STRATEGY['factor_layers']]))
J_THRESHOLD = float(STRATEGY['entry'].get('j_threshold', -13))
MAX_HOLD = STRATEGY['exit']['max_hold_days']
MAX_POSITIONS = int(STRATEGY['portfolio']['max_positions'])
MAX_BUY = int(STRATEGY['portfolio']['max_buy_securities'])
TARGET_WEIGHT = Decimal(STRATEGY['portfolio']['target_weight'])
COMMISSION = Decimal(STRATEGY['execution']['commission_rate'])
MIN_COMMISSION = Decimal(STRATEGY['execution']['minimum_commission'])
STAMP_TAX_SELL = Decimal('0.0005')
DIVIDEND_TAX = Decimal('0.20')
SLIPPAGE_BPS = Decimal(STRATEGY['execution']['slippage_bps'])
POSITION_GROUPING = 'acquisition_lot_with_bonus_descendants_v1'
ZERO = Decimal(0)
OUTPUT_PREFIX = CASE['output_prefix']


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
    return CASE['execution_config']


def initialize(context):
    set_option('use_real_price', True)
    set_option('avoid_future_data', True)
    set_option('order_volume_ratio', 1)
    set_benchmark('000300.XSHG')
    set_order_cost(OrderCost(open_tax=0, close_tax=float(STAMP_TAX_SELL),
                            open_commission=float(COMMISSION), close_commission=float(COMMISSION),
                            min_commission=float(MIN_COMMISSION), close_today_commission=0), type='stock')
    # JoinQuant's spread is shared between buy and sell: 0.0015 / 2 = 7.5 bp.
    set_slippage(PriceRelatedSlippage(float(SLIPPAGE_BPS * 2 / 10000)))
    g.codes = list(CODES)
    g.extra = {}
    g.cap_history = {}
    g.history = {code: [] for code in CODES}
    g.raw_history = {code: [] for code in CODES}
    g.strategy_state = {'entry': {}, 'management': {}}
    g.signal_trace = []
    g.list_dates = {}
    g.python_evaluate = None
    if STRATEGY['kind'] == 'python':
        namespace = {}
        exec(compile(STRATEGY['source'], 'declared_strategy.py', 'exec'), namespace)
        g.python_evaluate = namespace['evaluate']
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
                  'seed_sessions': SEED_SESSIONS, 'seed_start_requested': SEED_START, 'case_id': CASE['id'],
                  'baseline_commit': CASE['baseline_commit'], 'kdj_definition': KDJ_MODE,
                  'local_history_contract': CASE.get('local_history_contract'), 'price_input': 'raw_ohlc_times_post_factor',
                  'fees_source': 'native_cash_change_around_each_synchronous_order',
                  'win_rate_rule': 'closed_position_net_pnl_v1', 'position_grouping': POSITION_GROUPING,
                  'simulator_settings': {'use_real_price': True, 'avoid_future_data': True,
                                         'order_volume_ratio': 1, 'price_related_slippage': str(SLIPPAGE_BPS * 2 / 10000)}}
    if cents(_cash(context)) != cents(INITIAL_CASH) or context.portfolio.positions:
        raise ValueError('Run requires the declared initial cash and an empty portfolio')
    seed_day = daystr(context.previous_date)
    listed = _listed(seed_day)
    seed_count = len(get_trade_days(start_date=SEED_START, end_date=seed_day)) if SEED_START else SEED_SESSIONS
    _fetch_and_absorb([code for code in CODES if code in listed], seed_day, seed_count, seed=True)
    g.metadata['seed_observed'] = {code: {'effective_bars': g.bar_count[code],
        'last_effective_date': g.raw_history[code][-1]['date'] if g.raw_history[code] else None}
        for code in CODES}
    g.metadata['seed_query_sessions'] = seed_count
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
    for code in observed.index:
        g.list_dates[str(code)] = daystr(observed.loc[code, 'start_date'])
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
        g.raw_history[code].append(dict(record))
        g.raw_history[code] = g.raw_history[code][-WINDOW:]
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
    if not seed:
        observed_today = {str(row['code']) for row in raw_rows if daystr(row['time']) == day}
        for code in sorted(set(codes) - observed_today):
            g.gaps[code] = day
            _issue(day, 'requested_daily_price_row_missing', code=code)
    if seed:
        observed = {}
        for code in codes:
            valid = [row for row in raw_rows if str(row['code']) == code and finite(row.get('close')) and float(row['close']) > 0]
            dates = sorted(set(daystr(row['time']) for row in valid))
            observed[code] = {'first_date': dates[0] if dates else None, 'last_date': dates[-1] if dates else None,
                              'observed_sessions': len(dates), 'effective_bars': g.bar_count[code]}
        g.metadata['seed_observed_dates'] = observed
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
            'max_order_quantity': 100000 if _is_star(code) else (300000 if _is_chinext(code) and g.planning_execute_day >= '2020-08-24' else 1000000)}


def legal_buy(code, maximum):
    rule = quantity_rule(code)
    maximum = min(int(maximum), rule['max_order_quantity'])
    return 0 if maximum < rule['buy_min'] else rule['buy_min'] + (maximum - rule['buy_min']) // rule['step'] * rule['step']


def buy_reserve(price, quantity):
    notional = cents(price * quantity)
    return notional + cents(max(notional * COMMISSION, MIN_COMMISSION))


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
    execute_day = g.planning_execute_day
    # Ordinary board limits are known at T. IPO no-limit sessions cannot be
    # sized against an invented finite ceiling and are recorded as exclusions.
    list_day = g.list_dates.get(code)
    registration = (_is_star(code) or (_is_chinext(code) and list_day and list_day >= '2020-08-24')
                    or (not _is_chinext(code) and not _is_star(code) and list_day and list_day >= '2023-04-10'))
    if registration and len(get_trade_days(start_date=list_day, end_date=execute_day)) <= 5:
        return None
    ratio = Decimal('0.20') if _is_star(code) or (_is_chinext(code) and execute_day >= '2020-08-24') else Decimal('0.10')
    upper, lower = cents(reference * (1 + ratio)), cents(reference * (1 - ratio))
    upper = max(upper, reference + Decimal('0.01'))
    lower = max(Decimal('0.01'), min(lower, reference - Decimal('0.01')))
    conditions = STRATEGY['buy_conditions']
    terms = {'reference_close': str(close), 'reference_price': str(reference), 'upper_price': str(upper),
             'lower_price': str(lower), 'quantity_factor': str(factor),
             'corporate_revisions': [event['revision'] for event in matching],
             'corporate_event_ids': [event['event_id'] for event in matching],
             'quantity_price': str(reference if matching else close)}
    if conditions:
        terms['buy_open_min'] = str(dec(raw['low']) * dec(conditions['gap_guard']) * reference / close)
        terms['buy_open_max'] = str(reference + (upper - reference) * dec(conditions['open_gain_fraction']))
    return terms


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
        if terms is None:
            excluded.append({'code': code, 'reason': 'no_finite_limit_known_at_signal'})
            continue
        weight = dec(candidate.get('target_weight', TARGET_WEIGHT))
        if weight > dec(STRATEGY['portfolio']['max_single_weight']):
            excluded.append({'code': code, 'reason': 'max_single_weight'})
            continue
        target = int((dec(equity) * weight / dec(terms['quantity_price'])).to_integral_value(rounding=ROUND_FLOOR))
        desired = legal_buy(code, target)
        quantity = affordable(code, desired, remaining, dec(terms['upper_price']))
        if not quantity:
            excluded.append({'code': code, 'reason': 'cash_or_minimum'})
            continue
        reserve = buy_reserve(dec(terms['upper_price']), quantity)
        result.append({'code': code, 'signal_date': day, 'execute_date': execute_day,
                       'quantity': quantity, 'desired_quantity': desired, 'target_quantity': target,
                       'target_equity': str(equity), 'reserve': str(reserve), 'rank_market_cap_yuan': candidate.get('market_cap_yuan'),
                       'strategy_score': candidate.get('score'), 'target_weight': str(weight),
                       'signal_low': str(raw['low']), 'signal_factor': str(raw['factor']),
                       'rule': quantity_rule(code), **terms})
        remaining -= reserve
        occupied.add(code)
    return result, excluded


def _market_caps(day, codes):
    if not codes:
        return {}
    columns = [valuation.code, valuation.circulating_market_cap]
    if CASE['kind'] == 'bp':
        columns += [valuation.pb_ratio]
    if CASE['kind'] == 'debt':
        columns += [balance.total_assets, balance.total_liability]
    frame = get_fundamentals(query(*columns).filter(valuation.code.in_(codes)), date=day)
    if frame is not None:
        for extra in frame.to_dict('records'):
            g.extra[str(extra['code'])] = plain(extra)
            g.cap_history[(str(extra['code']), day)] = extra.get('circulating_market_cap')
    if CASE['kind'] == 'turnover' and not getattr(g, 'caps_seeded', False):
        seed = get_fundamentals_continuously(query(valuation.code,valuation.circulating_market_cap).filter(valuation.code.in_(codes)),end_date=day,count=80,panel=False)
        seed_rows = seed.to_dict('records')
        for extra in seed_rows:
            g.cap_history[(str(extra['code']),daystr(extra['day']))]=extra.get('circulating_market_cap')
        _remember_input(day,'seed_daily_market_caps',_compact(seed_rows),{'end_date':day,'count':80,'codes':codes})
        g.caps_seeded=True
    rows = frame.to_dict('records') if frame is not None and not frame.empty else []
    _remember_input(day, 'market_caps', _compact(rows), {'codes': codes, 'date': day})
    return {str(row['code']): dec(row['circulating_market_cap']) * Decimal(100000000)
            for row in rows if finite(row.get('circulating_market_cap'))}


def _security_sort_key(code):
    # Native security_id order compares the exchange before its numeric code.
    return SECURITY_IDS[code]


def _choose_candidates(day, listed, caps, current):
    held = {lot['code'] for lot in g.lots.values() if lot['quantity'] > 0}
    selling = {g.lots[identity]['code'] for identity in g.pending_sells if identity in g.lots}
    rows, trace = [], {'date': day, 'kind': STRATEGY['kind'], 'signals': []}
    if STRATEGY['kind'] == 'python':
        output = g.python_evaluate(_python_context(day, listed, current, 'new_opportunities'),
                                   STRATEGY.get('parameters', {}), dict(g.strategy_state['entry']))
        g.strategy_state['entry'] = output.get('state', {})
        lookup = {sid: code for code, sid in SECURITY_IDS.items()}
        for proposed in output['candidates']:
            code = lookup[proposed['security_id']]
            if _candidate_is_eligible(code, day, listed, caps, current):
                rows.append({'code': code, 'score': proposed.get('score', '0'),
                             'target_weight': proposed['target_weight'], 'raw': g.latest[code],
                             'anchors': proposed.get('anchors', {})})
        trace['state'] = plain(g.strategy_state['entry'])
    else:
        for code in g.codes:
            if not _candidate_is_eligible(code, day, listed, caps, current):
                continue
            raw, history = g.latest.get(code), g.history[code]
            score, hit, values = None, False, {}
            if STRATEGY['kind'] == 'bbi_pullback':
                if len(history) < 60 or history[-1]['date'] != day or (g.gaps.get(code) and g.gaps[code] >= history[0]['date']):
                    continue
                bbi, ma60 = _bbi(code)
                j = g.j[code] if KDJ_MODE == 'full' else _window_j(code)
                score = caps.get(code)
                hit = bbi is not None and bbi > ma60 and j is not None and j < J_THRESHOLD
                values = {'bbi': repr(bbi), 'ma60': repr(ma60), 'j': str(j)}
            else:
                kind = 'ma_gap' if STRATEGY['kind'] == 'price_above_ma' else 'momentum'
                score = _factor_value(code, kind, STRATEGY['entry']['window'], STRATEGY['price_basis'])
                hit = score is not None and score > dec(STRATEGY['entry']['threshold'])
                values = {'entry_value': str(score)}
            trace['signals'].append({'code': code, 'hit': bool(hit), **values})
            if hit:
                rows.append({'code': code, 'score': str(score), 'target_weight': str(TARGET_WEIGHT),
                             'market_cap_yuan': str(caps.get(code)), 'raw': raw, **values})
    rows.sort(key=lambda row: (-dec(row['score']), _security_sort_key(row['code'])))
    for layer in STRATEGY['factor_layers']:
        selected = []
        for row in rows:
            factor = layer['factor']
            value = _factor_value(row['code'], factor['kind'], factor['window'], factor['price_basis'])
            if value is None:
                continue
            if 'filter' in layer['uses'] and not _compare_factor(value, layer['filter']):
                continue
            if 'rank' in layer['uses']:
                row['rank_score'] = str(value)
            if 'position' in layer['uses']:
                policy = layer['position']
                row['target_weight'] = str(max(dec(policy['min']), min(dec(policy['max']), dec(policy['intercept']) + dec(policy['slope']) * value)))
            selected.append(row)
        rows = selected
        if 'rank' in layer['uses']:
            sign = -1 if layer['direction'] == 'descending' else 1
            rows.sort(key=lambda row: (sign * dec(row['rank_score']), _security_sort_key(row['code'])))
    trace['ranked_candidates'] = [row['code'] for row in rows]
    g.signal_trace.append(trace)
    return [row for row in rows if row['code'] not in held | selling]


def _queue_exits(day, current):
    rules = STRATEGY['exit']
    for identity, lot in g.lots.items():
        if lot['quantity'] <= 0:
            continue
        code, raw = lot['code'], g.latest.get(lot['code'])
        if not raw or raw['date'] != day:
            _issue(day, 'held_exit_input_missing', code=code, lot_id=identity)
            continue
        root, reasons = g.roots[lot['root_id']], []
        basis = STRATEGY['price_basis']
        if raw['factor'] is not None and raw['close'] is not None and (raw['paused'] or raw['low'] is not None):
            factor = dec(raw['factor']) if basis == 'adjusted' else Decimal(1)
            close = dec(raw['close'])
            low = close if raw['paused'] else dec(raw['low'])
            source_factor = dec(root['signal_factor']) if basis == 'adjusted' else Decimal(1)
            if rules['stop_loss_multiple'] is not None and low < dec(root['signal_low']) * source_factor / factor * dec(rules['stop_loss_multiple']):
                reasons.append('stop_loss')
            bought_adjusted = root['buy_price_weighted'] * (dec(root['buy_factor']) if basis == 'adjusted' else Decimal(1))
            if rules['take_profit_multiple'] is not None and close * factor >= bought_adjusted * dec(rules['take_profit_multiple']):
                reasons.append('take_profit')
        if rules['trend_exit']:
            bbi, ma60 = _bbi(code)
            if bbi is not None and bbi < ma60:
                reasons.append('trend')
        held_days = sum(root['open_date'] <= value <= day for value in g.session_days)
        if MAX_HOLD is not None and held_days >= MAX_HOLD:
            reasons.append('time')
        security = current[code]
        if rules['risk_exit'] and (security.is_st or '退' in str(security.name)):
            reasons.append('risk_state')
        if reasons and identity not in g.pending_sells:
            g.pending_sells[identity] = {'lot_id': identity, 'code': code, 'signal_date': day,
                                        'quantity': lot['quantity'], 'reasons': reasons}
    if STRATEGY['kind'] == 'python' and any(lot['quantity'] > 0 for lot in g.lots.values()):
        listed = {code for code in g.codes if code in g.list_dates and g.latest.get(code, {}).get('date') == day}
        output = g.python_evaluate(_python_context(day, listed, current, 'position_management'),
                                   STRATEGY.get('parameters', {}), dict(g.strategy_state['management']))
        for proposal in output.get('exits', []):
            identity = proposal['lot_id']
            lot = g.lots[identity]
            if int(proposal['quantity']) != int(lot['quantity']):
                raise ValueError('This review only declares full-lot exits')
            if identity not in g.pending_sells:
                g.pending_sells[identity] = {'lot_id': identity, 'code': lot['code'],
                    'signal_date': day, 'quantity': lot['quantity'], 'reasons': [proposal.get('reason', 'external source exit')]}

        g.strategy_state['management'] = output.get('state', {})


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


def _native_cash_parts_from_cost(cash_parts, before, after, delta_cash):
    """Attribute simultaneous distributions using independent per-code basis deltas.

    Called at 09:30 before this strategy submits any order. The native 08:00
    corporate-action log shows avg_cost_before * shares_before minus
    avg_cost_after * shares_after equals gross cash, including bonus shares.
    Only a unique event per code, unchanged registered shares, expected share
    change, and an aggregate fixed20 cash match make attribution provable.
    """
    tolerance = Decimal('0.0000001')
    by_code = {}
    for item in cash_parts:
        by_code.setdefault(item['event']['code'], []).append(item)
    if not by_code:
        return None
    result = []
    for code, parts in by_code.items():
        old, new = before.get(code), after.get(code)
        if not old or not new or len({item['event']['event_id'] for item in parts}) != 1:
            return None
        quantity = sum(item['lot']['quantity'] for item in parts)
        if quantity != old['quantity'] or not quantity:
            return None
        event = parts[0]['event']
        expected_shares = int((dec(quantity) * dec(event['quantity_factor'])).to_integral_value(rounding=ROUND_FLOOR))
        if new['quantity'] != expected_shares:
            return None
        gross = dec(old['avg_cost']) * quantity - dec(new['avg_cost']) * new['quantity']
        if gross < -tolerance:
            return None
        gross = max(gross, ZERO)
        allocated = _allocate_amount(gross, [(index, dec(item['lot']['quantity'])) for index, item in enumerate(parts)])
        for index, item in enumerate(parts):
            updated = dict(item)
            updated['finance_gross'] = str(item['gross'])
            updated['native_cost_basis'] = {'before': dict(old), 'after': dict(new),
                                          'gross_delta': str(gross)}
            updated['gross'] = allocated[index]
            updated['tax'] = updated['gross'] * DIVIDEND_TAX
            updated['net'] = updated['gross'] - updated['tax']
            updated['source'] = 'native_position_cost_delta_fixed20_reconciled_cash'
            result.append(updated)
    for code in set(before) | set(after):
        if code in by_code:
            continue
        old, new = before.get(code), after.get(code)
        if not old or not new:
            return None
        change = dec(old['avg_cost']) * old['quantity'] - dec(new['avg_cost']) * new['quantity']
        if abs(change) > tolerance:
            return None
    expected = sum((item['net'] for item in result), ZERO)
    if abs(expected - delta_cash) > tolerance:
        return None
    # Distribute only the reconciled floating-point residual, never an economic gap.
    assigned = _allocate_amount(delta_cash, [(index, item['net']) for index, item in enumerate(result)])
    for index, item in enumerate(result):
        item['net'] = assigned[index]
        item['tax'] = item['gross'] - item['net']
    return result


def _release_absent_native_position(code, day):
    removed = 0
    for lot_id, lot in g.lots.items():
        if lot['code'] == code and lot['quantity'] > 0:
            removed += lot['quantity']
            lot['quantity'] = 0
            g.pending_sells.pop(lot_id, None)
            g.roots[lot['root_id']]['close_date'] = day
    return removed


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
            if new == 0 and old > 0:
                # The native account has removed the entire position outside
                # our submitted orders (e.g. automatic delisting settlement).
                # Read actual ownership for future selection; do not fabricate
                # a trade or assign the wallet change to an unproved event.
                removed = _release_absent_native_position(code, day)
                observations['allocations'].append({'kind':'native_position_removed',
                    'code':code,'quantity':removed,'source':'observed_native_position_zero',
                    'cash_attribution':'unresolved; actual native cash retained'})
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
        native_parts = _native_cash_parts_from_cost(cash_parts, g.last_positions, actual, delta_cash)
        if native_parts is not None:
            cash_parts = native_parts
        elif len(identities) == 1 and delta_cash >= 0:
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
                                             'finance_gross': item.get('finance_gross'),
                                             'native_cost_basis': item.get('native_cost_basis'),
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
        if (intent.get('buy_open_min') is not None and price < dec(intent['buy_open_min'])) or (intent.get('buy_open_max') is not None and price > dec(intent['buy_open_max'])):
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
    input_file = {'path': OUTPUT_PREFIX + '_inputs.json',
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
    body['strategy_state'] = plain(g.strategy_state)
    body['signal_trace'] = plain(g.signal_trace)
    write_file_chunks(OUTPUT_PREFIX + '_result.json', canonical(plain(body)))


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
    if len(g.session_days) % 100 == 0 or day == g.expected_days[-1]:
        log.info('MATRIX_PROGRESS ' + canonical({'case': CASE['id'], **mark}))
    if day != g.expected_days[-1]:
        sessions = [daystr(value) for value in get_trade_days(start_date=day, count=2)]
        if len(sessions) != 2 or sessions[0] != day:
            raise ValueError('Cannot identify the next exchange session')
        execute_day = sessions[1]
        g.planning_execute_day = execute_day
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
    if day == g.expected_days[-1]:
        _export(context)


def _factor_value(code, kind, window, basis):
    rows = g.raw_history[code]
    needed = int(window) + (1 if kind == 'momentum' else 0)
    if len(rows) < needed or rows[-1]['date'] != g.session_days[-1]:
        return None
    rows = rows[-needed:]
    if g.gaps.get(code) and g.gaps[code] >= rows[0]['date']:
        return None
    anchor = dec(rows[-1]['factor']) if basis == 'adjusted' else Decimal(1)
    prices = [dec(row['close']) * (dec(row['factor']) / anchor if basis == 'adjusted' else Decimal(1)) for row in rows]
    if kind == 'momentum':
        return prices[-1] / prices[0] - 1
    if kind == 'ma_gap':
        return prices[-1] / (sum(prices) / len(prices)) - 1
    raise ValueError('Unsupported declared factor ' + kind)


def _window_j(code):
    rows = g.raw_history[code][-80:]
    anchor = dec(rows[-1]['factor'])
    series = [{field: dec(row[field]) * dec(row['factor']) / anchor for field in ('high', 'low', 'close')} for row in rows]
    k, d, j = Decimal(50), Decimal(50), None
    for index, row in enumerate(series):
        window = series[max(0, index - 8):index + 1]
        high, low = max(item['high'] for item in window), min(item['low'] for item in window)
        if high == low:
            continue
        k = ((row['close'] - low) / (high - low) * 100 + 2 * k) / 3
        d = (k + 2 * d) / 3
        j = 3 * k - 2 * d
    return j


def _python_context(day, listed, current, phase):
    identities = list(CODES)
    held = {lot['code'] for lot in g.lots.values() if lot['quantity'] > 0}
    if phase == 'new_opportunities':
        identities = [code for code in identities if not (code in held and g.latest.get(code, {}).get('paused'))]
    else:
        identities = [code for code in identities if code in held]
    cur, histories, membership, gaps = {}, {}, {}, {}
    for code in identities:
        sid = SECURITY_IDS[code]
        row = g.latest.get(code)
        membership[sid] = {'status': 'included' if code in listed else 'excluded'}
        cur[sid] = None if not row or row['date'] != day else {**g.extra.get(code, {}),
            'date': day, 'security_id': sid, 'suspended': row['paused'],
            'st': bool(current[code].is_st), 'delisting': '退' in str(current[code].name),
            'adj_factor': str(row['factor']),
            **{field: str(row[field]) if row[field] is not None else None for field in ('open','high','low','close')}}
        histories[sid] = [{'date': item['date'], 'adj_factor': str(item['factor']),
                           'volume':str(item['volume']), 'circ_mv':g.cap_history.get((code,item['date'])), 'circ_mv_unit':'yi_yuan',
                           **{field: str(item[field]) for field in ('open','high','low','close')}}
                          for item in g.raw_history[code]]
        gaps[sid] = [g.gaps[code]] if code in g.gaps else []
    lots = [dict(plain(lot), security_id=SECURITY_IDS[lot['code']]) for lot in g.lots.values() if lot['quantity'] > 0]
    return {'phase': phase, 'date': day, 'securities': sorted(SECURITY_IDS[code] for code in identities),
            'current': cur, 'history': histories, 'membership': membership, 'history_gaps': gaps,
            'lots': lots if phase == 'position_management' else [],
            'calendar_through_date': list(g.session_days)}


def _candidate_is_eligible(code, day, listed, caps, current):
    raw = g.latest.get(code)
    if code not in listed or not raw or raw['date'] != day or raw['paused']:
        return False
    security = current[code]
    if STRATEGY['universe']['exclude_st'] and security.is_st:
        return False
    if STRATEGY['universe']['exclude_delisting'] and '退' in str(security.name):
        return False
    minimum = STRATEGY['universe']['min_circ_mv_yuan']
    return minimum is None or (caps.get(code) is not None and caps[code] >= dec(minimum))


def _compare_factor(value, condition):
    threshold = dec(condition['threshold'])
    return {'>': value > threshold, '>=': value >= threshold,
            '<': value < threshold, '<=': value <= threshold, '==': value == threshold}[condition['operator']]
