"""Causal daily and completed ISO-week indicators for OHLC, volume in shares and amount in yuan."""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP


def week_key(day):
    year, week, _ = date.fromisoformat(day).isocalendar()
    return year, week


def anchored_price(raw, factor, anchor, mode='precise'):
    if mode not in ('precise','jq_pre_2dp'):
        raise ValueError('未知复权价格模式')
    raw,factor,anchor=(Decimal(str(x)) for x in (raw,factor,anchor))
    if min(raw,factor,anchor)<=0 or not all(v.is_finite() for v in (raw,factor,anchor)):
        raise ValueError('价格和复权锚点应为正数')
    answer=raw*factor/anchor
    return answer if mode=='precise' else answer.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)


def merge_bar(bar, item):
    if bar is None:return dict(item)
    return dict(date=item['date'],open=bar['open'],high=max(bar['high'],item['high']),
                low=min(bar['low'],item['low']),close=item['close'],
                volume=bar['volume']+item['volume'],amount=bar['amount']+item['amount'])


def weekly_bars(rows, decision_day, anchor, *, mode='precise', include_current=False):
    """Previous calendar weeks by default. include_current emits a through-T partial bar."""
    result=[];last_week=None;current=None
    for row in rows:
        if row['date']>decision_day:break
        if row.get('suspended') is True:continue
        if row.get('suspended') is not False:raise ValueError('未证实交易状态')
        w=week_key(row['date'])
        if not include_current and w==week_key(decision_day):continue
        if last_week!=w:
            if current is not None:result.append(current)
            current=None;last_week=w
        item={k:anchored_price(row[k],row['adj_factor'],anchor,mode) for k in ('open','high','low','close')}
        item.update(date=row['date'],volume=row['volume'],amount=row['amount'])
        current=merge_bar(current,item)
    if current is not None:result.append(current)
    return result


def initial_recursive():
    return dict(highs=[],lows=[],k=50.0,d=50.0,rsv=50.0,n=0,fast=None,slow=None,dea=0.0)


def update_recursive(state, bar):
    """Explicit convention: full nine-bar window, last valid RSV (neutral 50 before first)."""
    highs,lows=state['highs'],state['lows'];h,l,c=(float(bar[k]) for k in ('high','low','close'))
    highs.append(h);lows.append(l)
    if len(highs)>9:highs.pop(0);lows.pop(0)
    state['n']+=1
    if state['fast'] is None:state['fast']=state['slow']=c
    else:
        state['fast']+=(2.0/13)*(c-state['fast'])
        state['slow']+=(2.0/27)*(c-state['slow'])
    dif=state['fast']-state['slow'];state['dea']+=.2*(dif-state['dea'])
    j=None
    if len(highs)==9:
        high,low=max(highs),min(lows)
        if high>low:state['rsv']=100.0*(c-low)/(high-low)
        state['k']=(2*state['k']+state['rsv'])/3
        state['d']=(2*state['d']+state['k'])/3
        j=3*state['k']-2*state['d']
    return dict(k=state['k'] if j is not None else None,d=state['d'] if j is not None else None,
                j=j,dif=dif,dea=state['dea'],bars=state['n'])


class TechnicalStream:
    """The positive common price scale cancels in RSV. Divide MACD by the decision factor."""
    def __init__(self):
        self.daily=initial_recursive();self.weekly=initial_recursive()
        self.week=None;self.week_bar=None;self.last_week=None;self.last_date=None
    def add(self,row):
        day=row['date']
        if self.last_date and day<=self.last_date:raise ValueError('日线重复或乱序')
        self.last_date=day;w=week_key(day)
        if self.week!=w:
            if self.week_bar is not None:self.last_week=update_recursive(self.weekly,self.week_bar)
            self.week=w;self.week_bar=None
        factor=float(row['adj_factor'])
        if factor<=0:raise ValueError('无有效复权因子')
        item={k:float(row[k])*factor for k in ('open','high','low','close')}
        if min(item.values())<=0:raise ValueError('无有效价格')
        item.update(date=day,volume=row['volume'],amount=row['amount'])
        current=update_recursive(self.daily,item);self.week_bar=merge_bar(self.week_bar,item)
        return current
    def completed_week(self):
        # Preview the current week only at an independently scheduled last market session.
        if self.week_bar is None:return self.last_week
        state=dict(self.weekly,highs=list(self.weekly['highs']),lows=list(self.weekly['lows']))
        return update_recursive(state,self.week_bar)
