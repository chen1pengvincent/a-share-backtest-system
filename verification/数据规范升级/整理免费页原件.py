"""校验月流水原始字节，并独立保存全窗图表的观测精度和可比日期。"""
import base64
import hashlib
import json
import re
import zlib
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path

p=Path(__file__).resolve().parent
def read(f):return json.loads(f.read_bytes())
def digest(f):return hashlib.sha256(f.read_bytes()).hexdigest()
def lines(f):return [json.loads(v) for v in f.read_text().splitlines() if v.strip()]
def save(f,data):f.write_text(json.dumps(data,ensure_ascii=False,indent=2))
def jsonl(f,data):f.write_text(''.join(json.dumps(v,ensure_ascii=False)+'\n' for v in data))
def convert(folder):
    family=folder.name
    chart=p/(family+'-收益图原件.json')
    series={r['name']:r['points'] for r in read(chart)['series']}
    dates=[datetime.fromtimestamp(x/1000,timezone.utc).date().isoformat() for x,y in series['策略收益']]
    assert len(dates)==len(set(dates))==3582 and dates==sorted(dates)
    for name in ('当日盈利','当日亏损'):
        assert [x for x,y in series[name]]==[x for x,y in series['策略收益']]
    instr=folder/'log-页面.jsonl';grid=folder/'holdings-页面.jsonl'
    assert digest(instr)==read(folder/'log-回执.json')['sha256'] and digest(grid)==read(folder/'holdings-回执.json')['sha256']
    headers={};parts=defaultdict(dict)
    for line in lines(instr):
        match=re.search(r'INDICATOR_(EMBED|FILE) (\d{4}-\d\d) ([0-9a-f]{64}) (\d+)$',line)
        if match:
            _,month,h,n=match.groups();head=(h,int(n));assert month not in headers or headers[month]==head;headers[month]=head
        match=re.search(r'INDICATOR_PART (\d{4}-\d\d) (\d+) ([A-Za-z0-9+/=]+)$',line)
        if match:
            month,i,value=match.groups();i=int(i);assert i not in parts[month] or parts[month][i]==value;parts[month][i]=value
    streams={k:[] for k in ('daily','orders','trades','signal_trace')};months={};unavailable=[]
    for month,(h,n) in sorted(headers.items()):
        chunks=parts[month];pos=0;buf=''
        for i,v in sorted(chunks.items()):
            if i!=pos:break
            buf+=v;pos+=len(v)
        stream=zlib.decompressobj()
        raw=stream.decompress(base64.b64decode(buf,validate=True))
        if not stream.eof:
            unavailable.append(month);continue
        assert not stream.unused_data and hashlib.sha256(raw).hexdigest()==h and len(raw)==n
        (folder/(month+'-原件.json')).write_bytes(raw);data=json.loads(raw)
        assert [r['date'] for r in data['daily']]==[d for d in dates if d.startswith(month)]
        for k,rows in streams.items():rows.extend(data[k])
        months[month]={'sha256':h,'bytes':n}
    for k,v in streams.items():jsonl(folder/(k+'.jsonl'),v)
    holdings=defaultdict(dict);cashes={}
    for row in lines(grid):
        d=row['date']
        if 'label-cash' in row['stock']:
            assert d not in cashes;cashes[d]=str(row['value'])
        else:
            code=re.search(r'\(([^)]+)\)$',row['stock']).group(1)
            assert code not in holdings[d]
            holdings[d][code]={'quantity':int(row['amount'].removesuffix('股')),'value':str(row['value'])}
    # 现金是每天在所有证券之后的末行。丢弃没有读到现金的末日。
    jsonl(folder/'持仓表完整日.jsonl',({'date':d,'positions':holdings[d],'cash':cash} for d,cash in sorted(cashes.items())))
    native={r['date']:r for r in streams['daily']};display=[];chart_residual=[];pnl_residual=[];grid_residual=[];acc=D(100000)
    for i,d in enumerate(dates):
        ret=D(str(series['策略收益'][i][1]));chart_eq=D(100000)*(1+ret/100)
        gain=D(str(series['当日盈利'][i][1]))+D(str(series['当日亏损'][i][1]));acc+=gain
        display.append(dict(date=d,return_pct=str(ret),equity_display=str(chart_eq),chart_profit=str(gain),equity_from_displayed_profit=str(acc)))
        if d in native:
            actual=D(native[d]['equity']);chart_residual.append(abs(chart_eq-actual));pnl_residual.append(abs(acc-actual))
            if d in cashes:
                grid_residual.append(abs(actual-(D(cashes[d])+sum(D(v['value']) for v in holdings[d].values()))))
    jsonl(folder/'公开曲线.jsonl',display)
    out=dict(strategy=family,chart_sha256=digest(chart),log_sha256=digest(instr),holdings_sha256=digest(grid),chart_days=len(display),verified_months=months,
             incomplete_months=unavailable,stream_rows={k:len(v) for k,v in streams.items()},stream_sha256={k:digest(folder/(k+'.jsonl')) for k in streams},
             holdings_complete_dates=len(cashes),holdings_last=max(cashes),chart_terminal_return_pct=display[-1]['return_pct'],
             chart_vs_native_equity_max_yuan=str(max(chart_residual,default=None)),summed_pnl_vs_native_max_yuan=str(max(pnl_residual,default=None)),
             holdings_vs_native_equity_max_yuan=str(max(grid_residual,default=None)),complete=len(native)==len(dates),chart_dates_sha256=digest(folder/'公开曲线.jsonl'))
    save(folder/'原件索引.json',out);return out
if __name__=='__main__':
    for folder in sorted((p/'聚宽免费流水').iterdir()):
        reg=convert(folder);print(folder.name,reg['stream_rows'],reg['holdings_complete_dates'],reg['chart_vs_native_equity_max_yuan'],reg['summed_pnl_vs_native_max_yuan'])
