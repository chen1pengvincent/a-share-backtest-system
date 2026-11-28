import json,inspect,sys
from jqdata import *
print('PYTHON',sys.version)
print('BACKTEST_API',str(inspect.signature(create_backtest)),str(inspect.signature(get_backtest)))
print('CALENDAR',str(get_trade_days(start_date='2026-09-28',end_date='2026-10-09')))
print('PRICE_SAMPLE',get_price('000001.XSHE',start_date='2011-12-28',end_date='2012-01-06',frequency='daily',fields=['close','volume','money','factor'],fq=None).to_json())
print('BASIC_SAMPLE',get_fundamentals(query(valuation.code,valuation.pb_ratio,valuation.pe_ratio,valuation.turnover_ratio,valuation.circulating_market_cap,balance.total_liability,balance.total_assets).filter(valuation.code=='000001.XSHE'),date='2012-01-04').to_json())
print('DONE_PROBE')
