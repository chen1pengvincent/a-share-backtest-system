"""历史版本保留严式流水核对，现行版按经济实质、单源反事实及证书条件分别判定。"""
import hashlib,json,re
from collections import defaultdict
from decimal import Decimal as D
from itertools import zip_longest
from pathlib import Path
p=Path(__file__).resolve().parent
root=p.parents[1]
def read(path):return json.loads(path.read_bytes())
def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def find_previous(previous,expected):
    if 'source' in previous:
        at=(root/previous['source']).parent
        candidates=[at/'run_manifest.json',at/'run/run_manifest.json']
    else:
        candidates=(p.parent/'市场实验').glob('**/run_manifest.json')
    for f in candidates:
        if f.is_file() and sha(f)==expected:return f.parent
    raise ValueError('找不到原成绩单绑定的运行清单 '+expected)
def decision_digest(f):
    # actual selection, signal state and investment intent; exclude elapsed time and process provenance
    h=hashlib.sha256()
    for line in f.open('rb'):
        r=json.loads(line);ev=r.get('evaluation') or {};state=ev.get('state') or {}
        plan=dict(r.get('plan') or {});plan.pop('calculation_completed_at',None);proof=plan.pop('commit_proof',{})
        obj=[r['date'],r.get('candidates'),r.get('exit_checks'),state.get('entry_by_version'),plan]
        h.update(json.dumps(obj,sort_keys=True,separators=(',',':')).encode()+b'\n')
    return h.hexdigest()
def same_linked_records(old_file,new_file,links):
    # Compare every economic field. Generated IDs may differ but must retain one-to-one relationships.
    def equal(a,b):
        if type(a)!=type(b):return False
        if isinstance(a,dict):return a.keys()==b.keys() and all(equal(v,b[k]) for k,v in a.items())
        if isinstance(a,list):return len(a)==len(b) and all(equal(x,y) for x,y in zip(a,b))
        if isinstance(a,str):
            pattern=r'(v04-(?:plan|lot|fill)-|open-target-)[0-9a-f]{64}(:[0-9]+)?'
            x,y=re.fullmatch(pattern,a),re.fullmatch(pattern,b)
            if not x and not y:return a==b
            if not x or not y or x.groups()!=y.groups():return False
            left,right=a.split(':')[0],b.split(':')[0]
            forward,reverse=links
            return forward.setdefault(left,right)==right and reverse.setdefault(right,left)==left
        return a==b
    with old_file.open('rb') as left,new_file.open('rb') as right:
        return all(x and y and equal(json.loads(x),json.loads(y)) for x,y in zip_longest(left,right))
def verify(previous,run,grade):
    expected=previous.get('after_local_manifest') or previous.get('after_manifest') or previous.get('local_manifest')
    prevgrade=previous.get('economic_grade',previous['after'])
    if grade!='D' or prevgrade!='C':return dict(grade=grade)
    cached=run.parent/'旧证书适用性.json'
    if cached.exists():
        v=read(cached)
        if v.get('schema')==4 and v['old_manifest']==expected and v['new_manifest']==sha(run/'run_manifest.json'):return v
    try:old=find_previous(previous,expected)
    except ValueError:return dict(grade=grade,old_manifest=expected,reason='旧运行清单未在保留的目录中定位')
    a,b=read(old/'run_manifest.json'),read(run/'run_manifest.json')
    result=dict(schema=4,grade=grade,old_manifest=expected,new_manifest=sha(run/'run_manifest.json'),prior_proofs=[],same={})
    proofs=previous.get('semantic_proofs',[])
    if previous.get('economic_proof'):
        expected_proof=previous.get('economic_proof_sha256') or previous.get('proof_sha256')
        proofs=[dict(path=previous['economic_proof'],sha256=expected_proof)] if expected_proof else []
    for proof in proofs:
        f=Path(proof['path']);f=next((x for x in (root/f,p.parent/f) if x.is_file()),None)
        if f and sha(f)==proof['sha256']:result['prior_proofs'].append(proof)
    links=({}, {})
    for k in ('daily','trades','execution_outcomes','decisions'):
        x,y=a['files'][k],b['files'][k]
        if k=='decisions' and False in result['same'].values():break
        f1,f2=old/x['path'],run/y['path']
        assert sha(f2)==y['sha256']
        if not f1.is_file():
            result['unavailable_prior_file']=str(f1);result['same'][k]=None;break
        if sha(f1)!=x['sha256']:
            result['mismatched_prior_file']=str(f1);result['same'][k]=None;break
        if k=='decisions':result['same'][k]=decision_digest(f1)==decision_digest(f2)
        elif k in ('daily','trades','execution_outcomes') and x['sha256']!=y['sha256']:
            result['same'][k]=same_linked_records(f1,f2,links)
        else:result['same'][k]=x['sha256']==y['sha256']
    if result['prior_proofs'] and len(result['same'])==4 and all(result['same'].values()):result['grade']='C'
    cached.write_text(json.dumps(result,ensure_ascii=False,indent=2))
    return result


def _orders(path,account):
    """Order identifiers contain the account UUID. Preserve split suffix and order occurrence within the same instrument and side."""
    totals = defaultdict(lambda: [D(0)]*5)
    identities = defaultdict(dict)
    for line in path.open('rb'):
        trade = json.loads(line)
        group = trade['date'], trade['security_id'], trade['side']
        oid = trade['order_id']
        parent, separator, suffix = oid.rpartition(':')
        parent, suffix = (parent, suffix) if separator and suffix.isdigit() else (oid, '')
        # opening_targets derives this ID solely from account, day, security and side.
        # All other order classes retain their actual identifiers.
        if re.fullmatch(r'open-target-[0-9a-f]{64}',parent):
            identity=json.dumps([account,*group],ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
            if parent!='open-target-'+hashlib.sha256(identity.encode()).hexdigest():
                raise ValueError('开盘母单 ID 与签发账户、日期、证券、方向不一致')
            if identities[group] and parent not in identities[group]:
                raise ValueError('同日同证券同向出现两个确定性开盘母单')
            identities[group][parent]=0
            idx='open-target'
        else:
            idx=parent
        fees = trade['fees']
        values = (trade['quantity'], trade['notional'], fees['commission'], fees['transfer_fee'], fees['stamp_tax'])
        dest = totals[(*group, idx, suffix)]
        for j, v in enumerate(values):
            dest[j] += D(str(v))
    return totals


def _bound_file(run, manifest, key):
    signed = manifest['files'][key]
    file = run/signed['path']
    if not file.is_file() or sha(file) != signed['sha256']:
        raise ValueError('账户原件缺失或摘要不符 '+str(file))
    return file


def economic_equivalence(old, new):
    a, b = (read(x/'run_manifest.json') for x in (old,new))
    assert a['calendar'] == b['calendar'] and len(b['calendar']) == 3582
    assert a['initial_cash'] == b['initial_cash'] and a['strategy_sha256'] == b['strategy_sha256']
    fields = ('equity','cash','holdings_value')
    peaks = {k:D(0) for k in fields}
    files=[_bound_file(directory,man,'daily') for directory,man in ((old,a),(new,b))]
    with files[0].open('rb') as left, files[1].open('rb') as right:
        for day, x, y in zip(b['calendar'],left,right,strict=True):
            l, r = json.loads(x), json.loads(y)
            assert l['date'] == r['date'] == day
            for k in fields:
                peaks[k] = max(peaks[k], abs(D(l[k])-D(r[k])))
    orders=[_orders(_bound_file(directory,man,'trades'),read(_bound_file(directory,man,'summary'))['account_id'])
            for directory,man in ((old,a),(new,b))]
    keys=orders[0].keys()|orders[1].keys()
    mismatches=sum(orders[0].get(k)!=orders[1].get(k) for k in keys)
    return dict(days=3582,maximum_yuan={k:str(v) for k,v in peaks.items()},orders_before=len(orders[0]),
                orders_after=len(orders[1]),different_orders=mismatches,
                equivalent=max(peaks.values())<=D('1e-9') and mismatches==0)


def verified_prior_proofs(previous, native):
    refs=list(previous.get('semantic_proofs',[]))
    if previous.get('economic_proof'):
        refs.append(dict(path=previous['economic_proof'],sha256=previous.get('economic_proof_sha256') or previous.get('proof_sha256')))
    answer=[]
    key=previous.get('key','')
    for ref in refs:
        target=Path(ref['path'])
        file=next((f for f in (root/target,p.parent/target) if f.is_file()),None)
        if file is None or sha(file)!=ref['sha256']:continue
        body=read(file)
        for row in body if isinstance(body,list) else [body]:
            if row.get('case') not in (key,previous['case'],key.replace(':','-')):continue
            if row.get('proof') is False:continue
            binding=row.get('native_sha256') or row.get('native_daily_sha256')
            if binding!=native:continue
            old_manifest=previous.get('after_local_manifest') or previous.get('after_manifest') or previous.get('local_manifest')
            inputs={row.get('production_manifest'),row.get('final_manifest')}
            if isinstance(row.get('ledger'),list):
                inputs.update(entry.get('manifest_sha256') for entry in row['ledger'] if isinstance(entry,dict))
            if old_manifest not in inputs:continue
            answer.append(ref)
            break
    return answer


def business_grade(previous, run, result, *, counterfactual=None, ledger=None):
    """Apply business acceptance separately from raw precision; keep inherited claims scoped."""
    numeric=result['numeric_grade']
    out=dict(grade=numeric,numeric_grade=numeric,rule='数值',residual_grade=numeric,
             residual_daily=result['metrics']['max_daily_rel_pct'],residual_terminal=result['metrics']['terminal_pp'],
             scope='聚宽原始账户全窗',reason='数值达到门槛')
    summary=read(run/'summary-run.json')
    min_cash=D(result['min_cash'])
    if not summary['run_complete'] or summary.get('failure') or min_cash<0:
        return dict(out,grade='D',rule='D',reason='运行不完整或出现现金透支')
    if numeric in ('A','B'):
        if counterfactual:
            assert counterfactual['production_manifest']==result['manifest'] and counterfactual['native']==result['native_sha256']
            return dict(out,residual_grade=counterfactual['counterfactual_grade'],residual_daily=counterfactual['daily'],
                        residual_terminal=counterfactual['terminal'],scope='独立单源对照；生产曲线直接达到数值门槛')
        return dict(out,residual_grade='原值直验 '+numeric,residual_daily=None,residual_terminal=None,
                    scope='两端原始曲线直接达标，未另测同源净值')
    out.update(rule='D',residual_grade='未证',residual_daily=None,residual_terminal=None,
               reason='高于 B 档，尚缺同口径归因',scope='未独立测得')
    if counterfactual:
        cf=counterfactual
        assert cf['production_manifest']==result['manifest'] and cf['native']==result['native_sha256']
        out.update(residual_grade=cf['counterfactual_grade'],residual_daily=cf['daily'],residual_terminal=cf['terminal'],
                   scope='同一冻结引擎，仅替换回执指定字段',counterfactual=cf)
        if cf['counterfactual_grade'] in ('A','B') and D(cf['counterfactual_min_cash'])>=0:
            return dict(out,grade='C',rule='C-3',reason='单源反事实进入 A/B')
    certified=verified_prior_proofs(previous,result['native_sha256'])
    before=previous.get('economic_grade',previous['after'])
    expected=previous.get('after_local_manifest') or previous.get('after_manifest') or previous.get('local_manifest')
    if before=='C' and certified:
        old=find_previous(previous,expected)
        eq=economic_equivalence(old,run)
        out.update(prior_proofs=certified,old_manifest=expected,equivalence=eq)
        if eq['equivalent']:
            return dict(out,grade='C',rule='C-1',scope='旧证书；逐日账户和逐单经济实质等价',
                        residual_grade='等价通过',reason='3,582 日三项账户原值和每单量、金额、三项费用等价')
    if ledger:
        assert ledger['new_manifest']==result['manifest'] and ledger['original_sha256']==result['native_sha256']
        if ledger['proved'] and ledger['dates_missing_native_factors']==0:
            return dict(out,grade='C',rule='C-3',scope='逐信号替换复权；两端分别从初始现金独立记账',
                        residual_grade='双账通过',reason='换入聚宽因子后全窗排名一致，两端订单和权益独立复算通过',
                        factor_orders=ledger)
    if before=='C' and certified:
        d,t=D(result['metrics']['max_daily_rel_pct']),abs(D(result['metrics']['terminal_pp']))
        od,ot=D(previous['after_daily']),abs(D(previous['after_terminal']))
        old_summary=read(old/'summary-run.json')
        exceptions=('unknown_execution_days','corporate_deferred_sessions','rule_deferred_sessions','exit_deferred_resume')
        unexplained={k:[old_summary.get(k,0),summary.get(k,0)] for k in exceptions
                     if (summary.get(k) or 0)>(old_summary.get(k) or 0)}
        for name,count in (summary.get('exit_unknown') or {}).items():
            prior_count=(old_summary.get('exit_unknown') or {}).get(name,0)
            if count>prior_count:unexplained['exit_unknown/'+name]=[prior_count,count]
        out['new_unexplained_events']=unexplained
        if not unexplained and (d<od or t<ot or (d==od and t==ot)):
            return dict(out,grade='C',rule='C-2',scope='历史证书与精度改善的业务继承',
                        residual_grade='证书继承',reason='已有同策略归因证书，最大日差或绝对期末差改善或两者持平')
    return out
