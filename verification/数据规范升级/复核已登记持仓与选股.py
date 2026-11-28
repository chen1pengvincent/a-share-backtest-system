"""按已登记聚宽原始证券身份对照持仓，并核验含明确目标名单的调仓信号。"""
import hashlib
import json
import sys
from decimal import Decimal
from pathlib import Path

p=Path(__file__).resolve().parent
sys.path.insert(0,str(p/'冻结实测源码/source'))
from lqw.parity_streams import position_quantities


def read(f):
    return json.loads(f.read_bytes())


def sha(f):
    with f.open('rb') as s:
        return hashlib.file_digest(s,'sha256').hexdigest()


def lines(f):
    with f.open('rb') as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def check(family,registered,folder,manifest_digest):
    run=folder/'run'
    out=folder/'逐日持仓与选股.json'
    if out.is_file():
        old=read(out)
        if old.get('schema')==2 and old['local_manifest']==manifest_digest:
            return old
    if 'native_path' in registered:
        raw=p.parents[1]/registered['native_path']
        assert sha(raw)==registered['native_sha256']
        source=read(raw)
        daily,signals=source['daily'],source.get('signal_trace',[])
        hashes={'daily_and_signals':registered['native_sha256']}
    else:
        names=registered['native_originals'];hashes={}
        histories=[]
        for field in ('daily','signal_trace'):
            name=next(n for n in names if n.endswith('_'+field+'.jsonl'))
            raw=p.parent/'聚宽/研究原件'/name
            assert sha(raw)==names[name]['sha256']
            hashes[field]=names[name]['sha256']
            histories.append(list(lines(raw)))
        daily,signals=histories
    manifest=read(run/'run_manifest.json')
    assert sha(run/'run_manifest.json')==manifest_digest
    meta=read(Path(manifest['parameters']['data'])/'meta.json')
    symbols={s['code'].replace('.SH','.XSHG').replace('.SZ','.XSHE'):s['security_id'] for s in meta['securities']}
    for s in meta['securities']:
        symbols[s['security_id']]=s['security_id']
    dates=sets=qty=0
    jaccard=0.0
    first=None
    worst=None
    peak=Decimal('-1')
    for ref,local in zip(daily,lines(run/'daily-run.jsonl'),strict=True):
        assert ref['date']==local['date'] and 'positions' in ref
        a=position_quantities(local)
        b={symbols[k]:int(v['quantity']) for k,v in ref['positions'].items() if int(v['quantity'])>0}
        sa,sb=set(a),set(b)
        dates+=1;sets+=sa==sb;qty+=a==b
        jaccard+=len(sa&sb)/len(sa|sb) if sa|sb else 1.0
        if first is None and a!=b:
            first=ref['date']
        values={k:Decimal(str(local[k]))-Decimal(str(ref[k])) for k in ('cash','holdings_value','equity')}
        extra=values['equity']-values['cash']-values['holdings_value']
        diff=abs(values['equity'])*100/Decimal(str(ref['equity']))
        terminal=dict(date=ref['date'],cash_yuan=str(values['cash']),holdings_value_yuan=str(values['holdings_value']),
                      other_balance_yuan=str(extra),equity_yuan=str(values['equity']),quantity_identical=a==b)
        if diff>peak:
            worst=terminal;peak=diff
    assert dates==3582
    result=dict(schema=2,local_manifest=manifest_digest,native=hashes,days=dates,holding_set_equal=sets,
                holding_quantity_equal=qty,mean_holding_jaccard=jaccard/dates,first_quantity_difference=first,
                largest_daily_gap_components=worst,terminal_gap_components=terminal)
    targets={r['date']:r['security_ids'] for r in signals if r.get('rebalance') and 'security_ids' in r}
    if targets:
        exact=equal_sets=common_slots=all_slots=0
        matched=set()
        additional=[]
        for row in lines(run/'decisions-run.jsonl'):
            ev=row.get('evaluation') or {}
            state=ev.get('state',{}).get('entry_by_version',{}).get(ev.get('strategy_version'),{})
            if not state.get('rebalance'):
                continue
            day=row['date']
            if day not in targets:
                additional.append(day)
                continue
            actual=state['selected'];wanted=targets[day]
            assert day not in matched and len(set(actual))==len(actual) and len(set(wanted))==len(wanted)
            matched.add(day);exact+=actual==wanted;equal_sets+=set(actual)==set(wanted)
            common_slots+=len(set(actual)&set(wanted));all_slots+=len(wanted)
        result['targets']=dict(native_rebalances=len(targets),matched_dates=len(matched),order_equal=exact,set_equal=equal_sets,
                               common_slots=common_slots,native_slots=all_slots,extra_local_dates=additional,
                               missing_local_dates=sorted(set(targets)-matched))
    tmp=out.with_suffix('.tmp')
    tmp.write_text(json.dumps(result,ensure_ascii=False,indent=2))
    tmp.replace(out)
    return result
