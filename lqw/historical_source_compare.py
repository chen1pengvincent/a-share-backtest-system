"""Offline replay and explicit units for available supplementary observations."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import json

from .contracts import ResearchBlocked
from .multiyear_provider import validate_akshare, replay_akshare


def files(root, updates=()):
    root=Path(root)
    found=set()
    for directory in [root/'secondary',root/'purpose/secondary',*[Path(p)/'secondary' for p in updates]]:
        found.update(directory.glob('*.json'))
    # The STAR accepted package also retains a separately captured price check.
    bundle=root/'frozen-inputs-star-v1'
    manifest=json.loads((bundle/'manifest.json').read_bytes())
    found.update(bundle/item['path'] for item in manifest['secondary'] if item['format']=='multiyear_akshare')
    return sorted(found)


def load(root, updates=()):
    from .historical_data import sha_file,bit
    sources=[];seen=set();prices=defaultdict(dict);conflicts=defaultdict(int)
    observations=[]
    for path in files(root,updates):
        value=json.loads(path.read_bytes())
        if not {'id','call','http_receipts'}<=set(value):continue
        if value['id'] in seen:continue
        seen.add(value['id'])
        validate_akshare(value,path.parent)
        accepted=value['status']=='success'
        if accepted:replay_akshare(value,path.parent)
        sources.append({'id':value['id'],'provider':'akshare','call':value['call'],'status':value['status'],
            'receipt':{'path':str(path),'sha256':sha_file(path)},'captured_at':value['finished_at'],
            'original_bytes_integrity_checked':True,'wire_replayed_this_build':accepted,
            'independent_origin_certified':False})
        call=value['call'];params=call['params']
        if not accepted or call['function'] not in ('stock_zh_a_daily','stock_zh_a_hist'):continue
        if params.get('adjust')!='':raise ResearchBlocked('historical_secondary_adjusted','补充渠道须保留未复权口径。')
        symbol=params['symbol']
        if len(symbol)==8 and symbol[:2] in ('sz','sh','bj'):
            code=symbol[2:]+'.'+symbol[:2].upper()
        elif len(symbol)==6:
            code=symbol+('.SH' if symbol.startswith('6') else '.SZ' if symbol.startswith(('0','3')) else '.BJ')
        else:raise ResearchBlocked('historical_secondary_identity','补充资料查询代码未知。')
        observations.append((datetime.fromisoformat(value['finished_at']).timestamp(),code,value))
    for _,code,value in sorted(observations,key=lambda row:(row[0],row[2]['id'])):
        seen_dates=set();sina=value['call']['function']=='stock_zh_a_daily'
        for row in value['rows']:
            day=str(row.get('date',row.get('日期')))[:10]
            normalized={k:Decimal(str(row[k if sina else chinese])) for k,chinese in
                        [('open','开盘'),('high','最高'),('low','最低'),('close','收盘')]}
            normalized['volume']=Decimal(str(row['volume'] if sina else row['成交量']))*(1 if sina else 100)
            normalized['amount']=Decimal(str(row['amount'] if sina else row['成交额']))
            previous=prices[code].get(day)
            if day in seen_dates or previous and previous['values']!=normalized:
                conflicts[code] |= bit(day)
            seen_dates.add(day)
            prices[code][day]={'values':normalized,'source_id':value['id']}
    return sources,prices,conflicts


def compare(row, other):
    """Use the existing declared field tolerances; never average channels."""
    differences={k:Decimal(str(row[k]))-other[k] for k in ('open','high','low','close')}
    differences['volume']=Decimal(str(row['vol']))*100-other['volume']
    differences['amount']=Decimal(str(row['amount']))*1000-other['amount']
    return {'prices':any(abs(differences[k])>Decimal('.005') for k in ('open','high','low','close')),
        'volume':abs(differences['volume'])>100,'amount':abs(differences['amount'])>10,
        'differences':{k:str(v) for k,v in differences.items()}}
