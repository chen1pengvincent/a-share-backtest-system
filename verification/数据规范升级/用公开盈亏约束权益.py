"""用收益舍入箱、盈亏显示至分和已披露的账户真值，求逐日可行权益区间。"""
import hashlib,json
from decimal import Decimal as D
from pathlib import Path
p=Path(__file__).resolve().parent
def bounds(folder):
    def parse(f):return [json.loads(s) for s in (folder/f).read_text().splitlines()]
    chart=parse('公开曲线.jsonl')
    native={r['date']:D(r['equity']) for r in parse('daily.jsonl')}
    grid={}
    for r in parse('持仓表完整日.jsonl'):
        values=[D(v['value']) for v in r['positions'].values()]
        q=D(r['cash'])+sum(values)
        # 各持仓与现金分别显示至分，采用最不利的多项舍入和。
        tol=(len(values)+1)*D('.00500001')
        grid[r['date']]=q-tol,q+tol
    limits=[];daily_eps=D('.00500001');ret_eps=D('5.0000001');anchor=D(100000)
    prior=(anchor,anchor);gains=[]
    for r in chart:
        d=r['date'];q=D(r['equity_display']);gain=D(r['chart_profit']);gains.append(gain)
        a=max(q-ret_eps,prior[0]+gain-daily_eps)
        b=min(q+ret_eps,prior[1]+gain+daily_eps)
        if d in grid:
            a=max(a,grid[d][0]);b=min(b,grid[d][1])
        if d in native:
            assert a<=native[d]<=b,(folder,d,a,b,native[d])
            a=b=native[d]
        assert a<=b,(d,a,b)
        prior=(a,b);limits.append(prior)
    for i in range(len(limits)-2,-1,-1):
        a,b=limits[i];na,nb=limits[i+1];gain=gains[i+1]
        limits[i]=(max(a,na-gain-daily_eps),min(b,nb-gain+daily_eps))
        assert limits[i][0]<=limits[i][1]
    f=folder/'公开盈亏约束权益.jsonl'
    f.write_text(''.join(json.dumps(dict(date=r['date'],lower=str(a),upper=str(b)))+'\n' for r,(a,b) in zip(chart,limits)))
    return dict(sha256=hashlib.sha256(f.read_bytes()).hexdigest(),days=len(chart),terminal=[str(v) for v in limits[-1]],max_width_yuan=str(max(b-a for a,b in limits)))
if __name__=='__main__':
    for folder in sorted((p/'聚宽免费流水').iterdir()):
        try:res=bounds(folder)
        except AssertionError as exc:
            res=dict(valid=False,reason=str(exc))
        else:res['valid']=True
        (folder/'公开盈亏约束回执.json').write_text(json.dumps(res,ensure_ascii=False,indent=2));print(folder.name,res)
