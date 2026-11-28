"""构造两种具有相同免费页面显示的权益续序，检验显示精度的可辨识性。"""
from decimal import Decimal as D, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path

p=Path(__file__).resolve().parent
def rows(f):
    return [json.loads(line) for line in f.open('rb') if line.strip()]
evidence={}
cent=D('.01')
for source in sorted((p/'聚宽免费流水').glob('*/公开盈亏约束权益.jsonl')):
    folder=source.parent;bounds=rows(source);chart=rows(folder/'公开曲线.jsonl')
    native=rows(folder/'daily.jsonl');holdings=rows(folder/'持仓表完整日.jsonl')
    local=rows(p/'实测'/('指标39-'+folder.name)/'run/daily-run.jsonl')
    cutoff=max(native[-1]['date'],holdings[-1]['date'])
    start=next(i for i,r in enumerate(bounds) if r['date']==cutoff)
    anchor=(D(bounds[start]['lower'])+D(bounds[start]['upper']))/2
    limits=[(anchor,anchor)]
    eps=D('.0049999')
    for i in range(start+1,len(bounds)):
        r=bounds[i];gain=D(chart[i]['chart_profit'])
        a=max(D(r['lower']),limits[-1][0]+gain-eps)
        b=min(D(r['upper']),limits[-1][1]+gain+eps)
        assert a<=b
        limits.append((a,b))
    for i in range(len(limits)-2,-1,-1):
        gain=D(chart[start+i+1]['chart_profit']);a,b=limits[i];c,d=limits[i+1]
        limits[i]=(max(a,c-gain-eps),min(b,d-gain+eps))
        assert limits[i][0]<=limits[i][1]
    prefix=max(max(abs(D(l['equity'])/D(b[k])-1)*100 for k in ('lower','upper'))
               for l,b in zip(local[:start],bounds[:start],strict=True))
    witnesses=[]
    for w in (D('.25'),D('.75')):
        path=[a*(1-w)+b*w for a,b in limits]
        assert path[0]==anchor
        for i,x in enumerate(path):
            r=chart[start+i]
            assert ((x/100000-1)*100).quantize(cent,rounding=ROUND_HALF_UP)==D(r['return_pct'])
            if i:
                assert (x-path[i-1]).quantize(cent,rounding=ROUND_HALF_UP)==D(r['chart_profit'])
        maximum=max(abs(D(local[start+i]['equity'])/v-1)*100 for i,v in enumerate(path))
        assert maximum>prefix
        witnesses.append(dict(path_sha256=sha256('\n'.join(map(str,path)).encode()).hexdigest(),
                              max_daily_rel_pct=str(maximum),terminal_native_equity_yuan=str(path[-1]),
                              terminal_pp=str((D(local[-1]['equity'])-path[-1])/1000)))
    assert witnesses[0]['max_daily_rel_pct']!=witnesses[1]['max_daily_rel_pct'] and witnesses[0]['terminal_pp']!=witnesses[1]['terminal_pp']
    evidence[folder.name]=dict(cutoff=cutoff,common_anchor_yuan=str(anchor),suffix_dates=len(limits),
                               prefix_max_upper_bound_pct=str(prefix),two_compatible_numeric_continuations=witnesses,
                               verified_chart_days=len(chart),source_bounds_sha256=sha256(source.read_bytes()).hexdigest())
out=dict(purpose='对公开数值能否唯一反推的数学检验。两条示例续序均为构造值，两种续序共同使用全部已披露持仓与信号之后的同一个锚点。计算逐日复验每个展示收益与盈亏。',cases=evidence)
(p/'免费显示非唯一性核验.json').write_text(json.dumps(out,ensure_ascii=False,indent=2))
