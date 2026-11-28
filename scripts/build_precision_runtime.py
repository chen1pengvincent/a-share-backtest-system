"""Build a new Tushare-precision runtime from checksum-bound receipts and an existing price panel."""
import argparse
from bisect import bisect_left
from collections import Counter,defaultdict
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from zipfile import ZipFile,ZipInfo,ZIP_DEFLATED
import numpy as np

from enrich_research_dataset import Archive
from lqw.financial_valuation import equity_timeline
from lqw.data_integrity import sha256
from lqw.data import canonical
from precision_equity import ReportedBPS, ShareHistory, evaluate, issuer_events
from stage_release_increment import visible_in_window

def read(path):
    return json.loads(path.read_bytes())

def save(path,obj):
    path.write_bytes(canonical(obj))

def exact_factor(value):
    f=Decimal(str(value))
    scaled=f*10000
    if not f.is_finite() or f<=0 or scaled!=scaled.to_integral_value() or scaled>2147483647:
        raise ValueError('复权因子超出正四位小数契约')
    return int(scaled)

def archived_pages(paths,api):
    for path in paths:
        window_file=path/'visible-window.json'
        window=read(window_file) if window_file.is_file() else None
        for request,rows,digest in Archive(path).observations(api,exact_decimal=True):
            if window:
                rows=[row for row in rows if visible_in_window(row,window)]
            yield request,rows,digest

def index_factors(archive,meta,out,*,increment_roots=(),seed_index=None):
    codes=sorted({a['code'] for s in meta['securities'] for a in s.get('provider_addresses',[])}|{s['code'] for s in meta['securities']})
    days=meta['calendar'];ci={c:i for i,c in enumerate(codes)};di={d.replace('-',''):i for i,d in enumerate(days)}
    factors=np.zeros((len(codes),len(days)),dtype=np.int32)
    receipts={};count=0
    archives=[r/'market' for r in increment_roots]
    if seed_index is None:
        archives.insert(0,archive)
    else:
        seed=read(seed_index/'factor_index.json')
        units=seed_index/'factor_units.npy'
        n=len(seed['days'])
        if sha256(units)!=seed['matrix_sha256'] or days[:n]!=seed['days']:
            raise ValueError('已签发因子矩阵或历史前缀不符')
        old=np.load(units,mmap_mode='r')
        if old.shape!=(len(seed['codes']),n) or old.dtype!=np.int32 or not set(seed['codes'])<=set(ci):
            raise ValueError('因子矩阵形状或证券身份不符')
        for i,code in enumerate(seed['codes']):
            factors[ci[code],:n]=old[i]
        receipts=dict(seed['source_sha256']);count=seed['rows']
    for req,rows,digest in archived_pages(archives,'adj_factor'):
        d=req['params']['trade_date'];i=di[d];receipts.setdefault(d,[]).append(digest)
        if seed_index is not None and i<n:raise ValueError('增量因子覆盖了历史')
        for r in rows:
            if r['trade_date']!=d:raise ValueError('复权返回其他分区')
            c=ci.get(r['ts_code'])
            if c is None:continue
            v=exact_factor(r['adj_factor'])
            if factors[c,i] and factors[c,i]!=v:raise ValueError('同日同证券复权冲突')
            factors[c,i]=v;count+=1
    if set(receipts)!=set(di):raise ValueError('复权日历不完整')
    np.save(out/'factor_units.npy',factors)
    save(out/'factor_index.json',dict(codes=codes,days=days,source_sha256=receipts,rows=count,
                                      matrix_sha256=sha256(out/'factor_units.npy')))

def index_balances(archive,out,base,issuer_dataset,bps_archive,*,increment_roots=()):
    by_code=defaultdict(list);partitions=set();n=0
    seed_partitions={req['params']['period'] for req in Archive(archive).plan if req['api']=='balancesheet_vip'}
    extras=[r/'financial' for r in increment_roots]
    for req,rows,digest in archived_pages([archive,*extras],'balancesheet_vip'):
        period=req['params']['period'];partitions.add(period)
        for row in rows:
            if row['end_date']!=period or str(row['report_type'])!='1':raise ValueError('财报分区不符')
            by_code[row['ts_code']].append(dict(row,source_sha256=digest));n+=1
    if len(seed_partitions)!=71:raise ValueError('财报基准分区不足')
    issuers,issuer_info=issuer_events(issuer_dataset)
    shares=ShareHistory(base)
    bps=ReportedBPS(bps_archive) if bps_archive else None
    for request,rows,_ in archived_pages(extras,'fina_indicator_vip'):
        period=request['params']['period']
        bps.periods.add(period)
        for row in rows:
            if row['end_date']!=period:
                raise ValueError('每股净资产跨期返回')
            if row['bps'] is not None:
                bps.rows[row['ts_code'],period,row['ann_date']].add(row['bps'])
    if bps and bps.periods != partitions:
        raise ValueError('每股净资产与资产负债表的报告期不一致')
    controls=Counter();raw_hits=Counter();guarded_hits=Counter();examples={};checked_errors=[]
    def resolve(row):
        if 'issuer_status' in row:
            return row['total_hldr_eqy_exc_min_int'],row['oth_eqt_tools'],row['issuer_status']
        return evaluate(row,shares,bps=bps)[:3]
    for code,extra in issuers.items():
        by_code[code].extend(extra)
    timelines={};counts=Counter()
    for code,rows in by_code.items():
        for row in rows:
            other=row['oth_eqt_tools']
            if 'issuer_status' in row or other is None or other<=0:continue
            controls['known_positive']+=1
            _,guessed,why,raw=evaluate(row,shares,masked=True,bps=bps)
            if raw:
                raw_hits[raw]+=1
                if why not in ('explicit_subinstrument','unconfirmed_investment_loss'):guarded_hits[raw]+=1
                examples.setdefault(raw,dict(code=code,period=row['end_date'],visible=max(row['ann_date'],row['f_ann_date']),
                                             actual=str(other),reason=why,source_sha256=row['source_sha256']))
            if guessed==0:checked_errors.append([code,row['end_date'],str(other),why])
        seq,_=equity_timeline(rows,component_resolver=resolve,keep_verified=True);timelines[code]=seq
        for v in seq:counts.update(v['ordinary_equity_evidence'])
    control=dict(known_positive=controls['known_positive'],raw_rule_false_positives=raw_hits,
                 after_subinstrument_checks=guarded_hits,accepted_false_positives=len(checked_errors),
                 errors=checked_errors,examples=examples,share_history_manifest=shares.manifest)
    enough_controls=controls['known_positive']>=24453 if extras else controls['known_positive']==24453
    if not enough_controls or checked_errors:
        raise ValueError('权益规则未通过全量遮蔽负控: '+str(checked_errors[:5]))
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        stage=Path(tmp)
        save(stage/'权益负控.json',control)
        (stage/'balances.json.gz').write_bytes(gzip.compress(canonical(timelines),mtime=0))
        index=dict(timeline_sha256=sha256(stage/'balances.json.gz'),statements=n,
             partitions=sorted(partitions),states=counts,summary_sha256=sha256(archive/'summary.json'),
             issuer_supplements=issuer_info,negative_controls_sha256=sha256(stage/'权益负控.json'),
             share_history_manifest=shares.manifest,bps_archive_sha256=bps.manifest if bps else None,policy_version=3)
        if extras:
            index['increment_financial_summaries']=[sha256(path/'summary.json') for path in extras]
        save(stage/'balance_index.json',index)
        for name in ('权益负控.json','balances.json.gz','balance_index.json'):
            target=out/name
            if not target.is_file() or sha256(target)!=sha256(stage/name):
                (stage/name).replace(target)


def archive_bars(base,stage,updates):
    with ZipFile(base/'bars.npz') as source,ZipFile(stage/'bars.npz','w',compression=ZIP_DEFLATED,compresslevel=3,allowZip64=True) as dest:
        for name in source.namelist():
            key=name.removesuffix('.npy');info=ZipInfo(name);info.compress_type=ZIP_DEFLATED
            with dest.open(info,'w',force_zip64=True) as target:
                if key in updates:np.lib.format.write_array(target,updates[key],allow_pickle=False)
                else:
                    with source.open(name) as orig:shutil.copyfileobj(orig,target,length=2**20)

def build(base,idx,out,*,share_facts=None):
    m=read(base/'manifest.json');meta=read(base/'meta.json')
    for k in ('bars.npz','meta.json','day_index.npz','corporate.json'):
        if sha256(base/k)!=m['files_sha256'][k]:raise ValueError('基准摘要不符 '+k)
    fi=read(idx/'factor_index.json');bi=read(idx/'balance_index.json')
    if sha256(idx/'factor_units.npy')!=fi['matrix_sha256'] or sha256(idx/'balances.json.gz')!=bi['timeline_sha256']:
        raise ValueError('索引摘要不符')
    if 'negative_controls_sha256' in bi:
        controls=idx/'权益负控.json'
        if sha256(controls)!=bi['negative_controls_sha256'] or read(controls)['accepted_false_positives']!=0:
            raise ValueError('财务负控回执未通过')
    factors=np.load(idx/'factor_units.npy',mmap_mode='r');ci={c:i for i,c in enumerate(fi['codes'])}
    if fi['days'][:len(meta['calendar'])]!=meta['calendar']:raise ValueError('历史日历不为已核验前缀')
    days=np.array([int(d.replace('-','')) for d in meta['calendar']])
    timelines=json.loads(gzip.decompress((idx/'balances.json.gz').read_bytes()))
    corporate=read(base/'corporate.json');actions=defaultdict(set)
    for v in corporate.get('distributions',[]):
        if v.get('ex_date'):actions[v.get('security_id')].add(v['ex_date'])
    counts=Counter();gaps=Counter();coverage={};instruments=Counter()
    dates=meta['calendar'];observations=read(share_facts) if share_facts else {}
    with np.load(base/'bars.npz') as bars:
        sid=bars['sid'];dd=bars['date'];close=bars['close'];volume=bars['volume'];halt=bars['suspended']
        if np.any(np.diff(sid)<0):raise ValueError('运行行须按身份排序')
        updates={k:bars[k] for k in ('adj_factor','pb_financial','financial_pb_observed','equity_report_period',
             'equity_published_date','parent_equity','other_equity_instruments','total_mv','float_share','total_share',
             'circ_mv','circ_mv_unit','pe_ttm','turnover_rate')}
        if 'other_equity_blank_assumed_zero' in bars.files:
            updates['other_equity_blank_assumed_zero']=np.zeros_like(bars['other_equity_blank_assumed_zero'])
        old_factor=updates['adj_factor'].copy();old_pb=updates['pb_financial'].copy()
        for num,sec in enumerate(meta['securities']):
            l,r=np.searchsorted(sid,[num,num+1]);span=slice(l,r)
            if r==l:continue
            d=dd[span];code=sec['code'];sday=days[d]
            if np.any(np.diff(d)<=0):raise ValueError('重复证券日')
            # A current provider address sometimes carries the entire historical series.
            # Use dated previous addresses only where published; conflicting observations are retained as gaps.
            vals=factors[ci[code],d].copy() if code in ci else np.zeros(len(d),np.int32)
            conflicts=np.zeros(len(d),bool)
            for address in sec.get('provider_addresses',[]):
                k=address['code']
                if k==code or k not in ci:continue
                other=factors[ci[k],d];start=int((address.get('start') or '0000-00-00').replace('-',''))
                end=int((address.get('end') or '9999-12-31').replace('-',''))
                active=(sday>=start)&(sday<=end)&(other>0)
                conflicts|=active&(vals>0)&(vals!=other)
                vals[active&(vals==0)]=other[active&(vals==0)]
            vals[conflicts]=0
            last=None;blocked=False;events=actions.get(sec['security_id'],set())
            for j in np.flatnonzero(vals==0):
                if j==0 or d[j]!=d[j-1]+1 or conflicts[j] or halt[l+j]!=1 or dates[int(d[j])] in events:continue
                if vals[j-1]>0:
                    vals[j]=vals[j-1];counts['halt_carried']+=1
            new=vals.astype(np.float64)/10000;new[vals==0]=np.nan;updates['adj_factor'][span]=new
            if not np.array_equal(np.rint(new[vals>0]*10000).astype(np.int32),vals[vals>0]):raise ValueError('因子精度损失')
            if np.any(vals==0):gaps[code]+=int(np.sum(vals==0))
            counts['factor_source_conflicts']+=int(conflicts.sum())
            timeline=timelines.get(code,[]);published=np.array([int(v['effective_date']) for v in timeline],dtype=np.int32)
            ix=np.searchsorted(published,sday,side='left')-1
            for field in ('parent_equity','other_equity_instruments','equity_published_date','equity_report_period','financial_pb_observed'):
                updates[field][span]=np.nan if 'equity' in field and field in ('parent_equity','other_equity_instruments') else 0
            for key,jkey in [('parent_equity','parent_equity'),('other_equity_instruments','other_equity_instruments'),
                             ('equity_published_date','published_date'),('equity_report_period','report_period'),('financial_pb_observed','observed')]:
                values=np.array([np.nan if v[jkey] is None else float(v[jkey]) for v in timeline]);chosen=ix>=0
                if len(values):updates[key][span][chosen]=values[ix[chosen]]
            for item in observations.get(code,[]):
                tick=int(item['date'].replace('-',''));pos=np.searchsorted(sday,tick)
                if pos>=len(d) or sday[pos]!=tick:continue
                j=l+pos
                if close[j]<=0 or volume[j]<=0:continue
                for key in ('total_share','float_share','total_mv','circ_mv','turnover_rate','pe_ttm'):
                    if item.get(key) is None or np.isfinite(updates[key][j]):continue
                    updates[key][j]=float(item[key]);counts['restored_'+key]+=1
                    if key=='circ_mv':updates['circ_mv_unit'][j]=2
        parent=updates['parent_equity'];den=parent-updates['other_equity_instruments'];mv=updates['total_mv'];pb=updates['pb_financial']
        valid=np.isfinite(den)&(den>0)&(parent>0)&np.isfinite(mv)&(mv>0)
        pb[:]=np.nan;pb[valid]=mv[valid]/den[valid]
        for label,active in [('all_rows',np.ones(len(sid),bool)),('positive_traded',(volume>0)&(close>0)),
                  ('backtest_traded',(volume>0)&(close>0)&(days[dd]>=20120104))]:
            coverage[label]={'denominator':int(active.sum()),'pb_before':int((active&np.isfinite(old_pb)&(old_pb>0)).sum()),
                'pb_after':int((active&valid).sum()),'factor_before_missing':int((active&~np.isfinite(old_factor)).sum()),
                'factor_after_missing':int((active&~np.isfinite(updates['adj_factor'])).sum())}
    if out.exists():raise FileExistsError(out)
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        stage=Path(tmp)/'data';stage.mkdir()
        for f in base.iterdir():
            if f.name not in ('bars.npz','manifest.json','meta.json','financial-valuation.json','precision-report.json') and not f.name.startswith('._'):
                (stage/f.name).symlink_to(f.resolve())
        archive_bars(base,stage,updates)
        rep=dict(factor_basis='tushare_decimal_1e4',parent=sha256(base/'manifest.json'),factor_index=sha256(idx/'factor_index.json'),
              balance_index=sha256(idx/'balance_index.json'),shares=sha256(share_facts) if share_facts else None,
              coverage=coverage,factor_gaps_by_code=gaps,counts=counts)
        policy=dict(blank_other_equity='unavailable',blank_other_equity_zero_evidence='issuer_review_or_mask_tested_components_and_share_history',
                    financial_date_policy='max(ann_date,f_ann_date); next session; prefer updated same-date version; later revisions forward only')
        rep['financial_policy']=policy
        save(stage/'precision-report.json',rep)
        meta['precision']=rep;meta['financial_valuation']={**meta.get('financial_valuation',{}),**policy}
        meta['dataset_identity']+=':TS4PIT:'+sha256(stage/'precision-report.json')[:20]
        save(stage/'meta.json',meta)
        save(stage/'financial-valuation.json',{**read(base/'financial-valuation.json'),**policy,'precision':rep})
        for name in ('bars.npz','meta.json','financial-valuation.json','precision-report.json'):m['files_sha256'][name]=sha256(stage/name)
        m['precision']=rep;save(stage/'manifest.json',m);stage.rename(out)
    print(json.dumps(coverage),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['balances','factors','build'])
    p.add_argument('--base',type=Path,required=True);p.add_argument('--index',type=Path,required=True)
    p.add_argument('--archive',type=Path);p.add_argument('--out',type=Path);p.add_argument('--share-facts',type=Path)
    p.add_argument('--bps-archive',type=Path)
    p.add_argument('--increment-archive',action='append',type=Path,default=[],
                   help='按日期追加市场与财务增量目录，可重复提供')
    p.add_argument('--seed-factor-index',type=Path,help='从已签发四位因子矩阵追加后继交易日')
    a=p.parse_args();a.index.mkdir(parents=True,exist_ok=True)
    if a.action=='balances':
        bps=a.bps_archive
        if bps is None:
            candidate=a.archive.parent/'PB修复/每股净资产原件'
            if (candidate/'summary.json').is_file():bps=candidate
        issuer_dataset=Path(__file__).resolve().parents[2]/'data/market-repaired-20261120/share-transfer-v35-scope30'
        if a.increment_archive and not bps:p.error('财务增量需要基准 --bps-archive')
        index_balances(a.archive,a.index,a.base,issuer_dataset,bps,increment_roots=a.increment_archive)
    elif a.action=='factors':index_factors(a.archive,read(a.base/'meta.json'),a.index,increment_roots=a.increment_archive,seed_index=a.seed_factor_index)
    else:build(a.base,a.index,a.out,share_facts=a.share_facts)
if __name__=='__main__':main()
