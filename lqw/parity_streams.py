"""Export reproducible economic records from a complete local daily run."""
from contextlib import ExitStack
from collections import Counter
from decimal import Decimal
import hashlib
from itertools import zip_longest
import json
from pathlib import Path
import tempfile


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def emit(stream, value):
    stream.write(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n')


def position_quantities(day):
    output = {}
    claim_value, claim_quantity = Counter(), Counter()
    for claim in day.get('conversion_claims', ()):
        sid = claim['target_security_id']
        claim_value[sid] += Decimal(claim['value'])
        claim_quantity[sid] += int(claim['quantity'])
    if claim_quantity.keys() - day['position_weights'].keys():
        raise ValueError('换股权益未计入组合权重')
    for sid, weight in day['position_weights'].items():
        ordinary_value = Decimal(weight) * Decimal(day['equity']) - claim_value[sid]
        if sid not in day['valuation_prices']:
            if not claim_quantity[sid] or abs(ordinary_value) > Decimal('0.0000001'):
                raise ValueError(f'持仓缺少可核实估价 {sid}')
            output[sid] = claim_quantity[sid]
            continue
        price = Decimal(day['valuation_prices'][sid]['price'])
        quantity = ordinary_value / price
        lots = quantity.to_integral_value()
        if abs(quantity - lots) > Decimal('0.0000001'):
            raise ValueError(f'无法唯一还原持仓 {sid} {quantity}')
        if lots or claim_quantity[sid]:
            output[sid] = int(lots) + claim_quantity[sid]
    return output


def export(run, destination):
    manifest=json.loads((run/'run_manifest.json').read_bytes())
    destination.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage=Path(temp)/'streams'
        stage.mkdir()
        with ExitStack() as stack:
            writers={name:stack.enter_context((stage/(name+'.jsonl')).open('w',encoding='utf-8')) for name in ('daily','orders','trades','signal_trace')}
            def rows(name):
                entry=manifest['files'][name]
                path=run/entry['path']
                if path.parent.resolve()!=run.resolve() or digest(path)!=entry['sha256']:
                    raise ValueError('原始文件路径或摘要异常: '+name)
                return (json.loads(line) for line in stack.enter_context(path.open(encoding='utf-8')))
            for record in rows('trades'):
                emit(writers['trades'],record)
            outcomes={}
            for record in rows('execution_outcomes'):
                if record['date'] in outcomes: raise ValueError('重复撮合日期')
                outcomes[record['date']]=record['outcomes']
            decisions=iter(rows('decisions'))
            decision=next(decisions,None)
            for date,day in zip_longest(manifest['calendar'],rows('daily')):
                if not day or day['date']!=date:raise ValueError('日历和流水不一致')
                emit(writers['daily'],dict(day,position_quantities=position_quantities(day)))
                plan=None
                if decision and decision['date']==date:
                    plan=decision['plan'].copy()
                    plan.pop('calculation_completed_at',None)
                    proof=plan.get('commit_proof',{}).copy()
                    for key in ('proof_recorded_at','plan_sha256'):proof.pop(key,None)
                    if 'commit_proof' in plan:plan['commit_proof']=proof
                    evaluation=decision.get('evaluation')
                    if evaluation:
                        for invocation in evaluation.get('python_runs',[]):
                            prov=invocation.get('provenance') or {}
                            for key in ('started_at','finished_at','elapsed_seconds','input_preparation_seconds',
                                        'peak_rss_sampled_bytes','working_directory'):
                                prov.pop(key,None)
                    emit(writers['signal_trace'],{k:v for k,v in decision.items() if k!='plan'})
                    decision=next(decisions,None)
                emit(writers['orders'],dict(date=date,plan=plan,execution_outcomes=outcomes.pop(date,[])))
            if decision or outcomes:raise ValueError('存在日历外或未对齐的交易记录')
        hashes={f.name:digest(f) for f in sorted(stage.iterdir())}
        (stage/'SHA256SUMS').write_text(''.join(h+'  '+n+'\n' for n,h in hashes.items()))
        if destination.exists():
            if {p.name:digest(p) for p in destination.iterdir()} != {p.name:digest(p) for p in stage.iterdir()}:
                raise ValueError('已有经济流水与本次原件导出不一致')
        else:
            stage.rename(destination)
    return hashes

