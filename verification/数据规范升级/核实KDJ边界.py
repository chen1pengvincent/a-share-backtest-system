from pathlib import Path
from fractions import Fraction
from datetime import date,timedelta
import json,sys
import numpy as np
p=Path(__file__).resolve().parent
src=p.parents[1]/'股票系统交接包-v3.1.1/source';sys.path[:0]=[str(src),str(src/'audit/rebuild')]
from indicators import continuous_rsv,kdj_full
from lqw.technical_bars import TechnicalStream,week_key
from lqw.v04_strategy import bbi_indicators
def run(seq):
    k=d=rsv=Fraction(50);oracle=[];stream=TechnicalStream();bars=[];daily=[]
    for i,(h,l,c) in enumerate(seq):
        day=(date(2020,1,1)+timedelta(days=i)).isoformat()
        r=dict(date=day,open=c,high=h,low=l,close=c,volume=1,amount=c,adj_factor=1,suspended=False)
        bars.append(r);daily.append(stream.add(r)['j'])
        if i<8:oracle.append(None);continue
        hi=max(r[0] for r in seq[i-8:i+1]);lo=min(r[1] for r in seq[i-8:i+1])
        if hi>lo:rsv=Fraction(100*(c-lo),hi-lo)
        k=(2*k+rsv)/3;d=(2*d+k)/3;oracle.append(float(3*k-2*d))
    high,low,close=np.asarray(seq,dtype=float).T
    j=kdj_full(continuous_rsv(high,low,close))[2]
    assert np.isnan(j[:8]).all() and daily[:8]==[None]*8
    err=max(abs(j[8:]-np.asarray(oracle[8:])))
    err=max(err,max(abs(a-b) for a,b in zip(oracle[8:],daily[8:])))
    bulk=bbi_indicators(bars,bars[-1]['date'],price_basis='raw')
    assert bulk['status']=='known'
    err=max(err,abs(float(bulk['j'])-oracle[-1]))
    assert err<1e-10
    return dict(bars=len(seq),last_j=oracle[-1],max_abs_error=err)
regular=[(10+(i%5),5,7+(i%4)) for i in range(90)]
result={'flat_from_listing':run([(5,5,5)]*100),'flat_after_prices':run(regular+[(8,8,8)]*13),'nonflat':run(regular)}
(p/'KDJ独立边界回执.json').write_text(json.dumps(result,indent=2))
print(result)
