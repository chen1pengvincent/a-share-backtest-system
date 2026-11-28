"""Reporting definitions shared by saved reports and the local web UI."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
import math


def benchmark_statistics(daily, initial, meta):
    from .v04_reports import _benchmark_comparisons

    calendar = meta.get('calendar', [])
    first = calendar.index(daily[0]['date']) if daily and daily[0]['date'] in calendar else 0
    baseline = calendar[first - 1] if first else None
    complete = bool(daily) and all(row.get('equity') is not None for row in daily)
    summaries, comparisons = _benchmark_comparisons(
        meta.get('benchmarks', {}), daily, initial, complete, baseline)
    titles = {'CSI300': '沪深300', 'CSI_ALL': '中证全指'}
    kinds = {'price_index': '价格指数', 'total_return': '全收益指数'}
    gaps = [titles[series] + kinds[kind] + '缺少本区间完整序列'
            for series, summary in summaries.items()
            for kind in summary.get('unavailable_kinds', summary.get('missing_kinds', []))]
    for row in comparisons:
        row['title'] = titles[row['series_id']] + kinds.get(row.get('kind'), '未知口径')
    return {'benchmark_summaries': summaries, 'benchmark_comparisons': comparisons,
            'benchmark_gaps': gaps,
            'benchmark_definition': '以前一交易日收盘为起点；累计超额为账户累计收益减指数累计收益。价格与全收益分别比较。'}


def segment(rows, initial):
    values = [float(row['equity']) for row in rows]
    if not values:
        return {'sessions': 0, 'total_return': None, 'max_drawdown': None}
    peak, drawdown = float(initial), 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    return {'start': rows[0]['date'], 'end': rows[-1]['date'], 'sessions': len(rows),
            'initial': float(initial), 'final': values[-1],
            'total_return': values[-1] / float(initial) - 1, 'max_drawdown': drawdown}


def research_statistics(daily, trades, closed, corporate, initial, metrics):
    fees = sum((sum(Decimal(str(value)) for value in trade['fees'].values()) for trade in trades), Decimal(0))
    tax = sum((Decimal(item['tax']) for day in corporate for item in day.get('cash', [])), Decimal(0))
    pnls = [Decimal(row['net_pnl']) for row in closed]
    wins, losses = [x for x in pnls if x > 0], [x for x in pnls if x < 0]
    calendar = {row['date']: i for i, row in enumerate(daily)}
    holding = [calendar[row['close_date']] - calendar[row['open_date']] for row in closed]
    average_equity = sum(float(row['equity']) for row in daily) / len(daily)
    years = len(daily) / 252
    gross_profit = Decimal(daily[-1]['equity']) - Decimal(str(initial)) + fees + tax
    annual = defaultdict(list)
    for row in daily:
        annual[row['date'][:4]].append(row)
    segments, previous = [], initial
    for year, rows in sorted(annual.items()):
        segments.append({'year': year, **segment(rows, previous)})
        previous = rows[-1]['equity']
    before = [row for row in daily if row['date'] <= '2021-12-31']
    after = [row for row in daily if row['date'] > '2021-12-31']
    parts = [dict(label='截至2021年', **segment(before, initial)),
             dict(label='2022年起', **segment(after, before[-1]['equity'] if before else initial))]
    drawdown, cagr = metrics.get('max_drawdown'), metrics.get('cagr')
    return {'metric_definition_version': 'daily-research-metrics-v1',
            'calmar': cagr / drawdown if cagr is not None and drawdown else None,
            'payoff_ratio': float((sum(wins) / len(wins)) / (-sum(losses) / len(losses))) if wins and losses else None,
            'profit_factor': float(sum(wins) / -sum(losses)) if losses else None,
            'average_holding_sessions': sum(holding) / len(holding) if holding else None,
            'annual_two_way_turnover': sum(float(t['notional']) for t in trades) / average_equity / years if average_equity > 0 else None,
            'total_transaction_fees': str(fees), 'total_dividend_tax': str(tax),
            'fees_to_positive_gross_profit': float(fees / gross_profit) if gross_profit > 0 else None,
            'annual': segments, 'continuous_account_segments': parts,
            'definitions': {'calmar': '日历日年化收益 / 最大回撤；回撤为零时不适用',
                'payoff_ratio': '已平仓盈利持仓平均盈利 / 已平仓亏损持仓平均亏损绝对值；缺任一类时不适用',
                'holding_sessions': '买入至最后卖出经过的交易日数；不含买入日',
                'turnover': '买卖成交额之和 / 日均权益 × 252 / 交易日数（双边）',
                'segments': '沿用连续账户；分段起始资产为上一段期末资产',
                'fees_ratio': '费用 / 扣费前盈利；扣费前盈利非正时不适用'},
            'research_label': '最新历史序列探索；模拟账户，不是券商到账认证'}
