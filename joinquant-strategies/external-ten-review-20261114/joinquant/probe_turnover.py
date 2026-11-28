q=query(valuation.code,valuation.turnover_ratio,valuation.circulating_market_cap).filter(valuation.code.in_(['000001.XSHE','600000.XSHG']))
x=get_fundamentals_continuously(q,end_date='2012-01-04',count=3,panel=False)
print('TURNOVER_RESPONSE',type(x),x.to_json() if hasattr(x,'to_json') else str(x))
print('ALGORITHM',get_backtest.__name__)
