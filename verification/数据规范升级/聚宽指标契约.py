from jqdata import *
from jqlib import technical_analysis as ta
import inspect,json
public={}
for k in ['KDJ','KD','MACD','RSI','BOLL','MA','EMA','STD','ATR']:
    f=getattr(ta,k,None)
    if callable(f):
        record={'signature':str(inspect.signature(f))}
        try:
            actual=f(['000001.XSHE'],check_date='2024-03-29')
            record['observed']=str(actual)[:500]
        except Exception as exc:record['error']=str(exc)[:250]
        public[k]=record
print(json.dumps(public,ensure_ascii=False))
