"""Append a checksum-bound, explicitly exploratory SH/SZ Tushare runtime candidate."""
import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date,timedelta
from decimal import Decimal
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import numpy as np

from stage_release_increment import sha
from enrich_research_dataset import Archive
from lqw.research_fields import DAILY_BASIC_FIELDS, balance_timeline
from lqw.financial_valuation import EQUITY_DETAILS, equity_timeline
from lqw.v04_ingestion import _suspension
from lqw.v04_corporate import normalize_dividend_rows, merge_actions
from lqw.data_integrity import EvidenceRecord
from lqw.data import canonical


def dump(path,obj):
    path.write_bytes(canonical(obj))


def iso(value):
    return date.fromisoformat(value).isoformat() if value else None


def fixed(value,unit=1):
    if value is None:return 0
    n=Decimal(str(value))*unit*10000
    if not n.is_finite() or n!=n.to_integral_value():raise ValueError('运行格式不能无损表示 '+str(value))
    return int(n)


def index_evidence(root,stage,manifest,index,ledger):
    sources={}
    archive_checks=json.loads((ledger/'archive-sha256.json').read_bytes())
    for name,expected in archive_checks.items():
        p=root/name
        if sha(p)!=expected:raise ValueError('归档原件有变化 '+name)
        if p.parent.name!='receipts':continue
        rec=json.loads(p.read_bytes())
        for body in rec['bodies']:
            digest=body['sha256']
            if digest in sources:continue
            backing=p.parent.parent/body['file']
            raw=gzip.decompress(backing.read_bytes())
            if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError('响应摘要错误')
            rel='increment-originals/'+digest+'.json';file=stage/rel
            file.parent.mkdir(exist_ok=True)
            if file.exists():
                if sha(file)!=digest:raise ValueError('同名证据内容冲突')
            else:file.write_bytes(raw)
            manifest['files_sha256'][rel]=digest
            captured=rec['retrieved_at']
            src={'id':digest,'api':body['api'],'body_path':rel,'body_sha256':digest,'acquired_at':captured,
                 'evidence_kind':'latest_series','availability_evidence':{'kind':'observed_provider_response',
                 'available_no_later_than':captured,'source_ref':digest}}
            sources[digest]=src
            evidence = EvidenceRecord(evidence_id=digest,source_type='tushare_api_response',
                original_url=None,local_path=str(file),sha256=digest,acquired_at=captured,published_at=None,
                earliest_visible_at=captured,proves=('retained_original_bytes',),not_certified=('historical_first_publication',),
                parser_version='tushare-release-increment-v1',review_version='archive_page_validation').to_dict()
            evidence['local_path']=rel
            index['records'].append(evidence)
    return sources


def roster(db,meta,start,end):
    securities=meta['securities']; by_code={r['code']:i for i,r in enumerate(securities)}
    start_day=iso(start); end_exclusive=(date.fromisoformat(end)+timedelta(days=1)).isoformat()
    eligible={};outside=Counter()
    for code,raw,h in db.execute("SELECT code,payload,body_sha256 FROM observations WHERE api='stock_basic' ORDER BY code"):
        r=json.loads(raw)
        if r['exchange'] not in ('SZSE','SSE'):
            outside[r['exchange']]+=1;continue
        begin=iso(r['list_date']);delist=iso(r.get('delist_date'))
        if not begin:outside['missing_list_date']+=1;continue
        if delist and delist<=start_day:continue
        if begin>=end_exclusive:continue
        if code not in by_code:
            if begin<start_day:raise ValueError('旧存续证券缺失身份 '+code)
            board={'科创板':'STAR','创业板':'CHINEXT','主板':'SH_MAIN' if r['exchange']=='SSE' else 'SZ_MAIN'}.get(r['market'])
            if not board:raise ValueError('未登记板块 '+code)
            by_code[code]=len(securities)
            securities.append({'security_id':'VENDOR_IDENTITY_'+r['exchange']+'_'+code.split('.')[0]+'_'+r['list_date'],
                               'code':code,'market':r['exchange'],'board':board,'list_date':begin,'delist_date':delist,
                               'membership_status':'unknown','membership_intervals':[],'provider_addresses':[],
                               'name':r['name'],'aliases':[],'name_history':[]})
        sec=securities[by_code[code]]
        intervals=sec['membership_intervals']; old=intervals[-1] if intervals else {}
        if (old.get('status')=='excluded' and begin<start_day) or code.startswith('T'):
            outside['inherited_scope_exclusion']+=1;continue
        if sec.get('list_date') and sec['list_date']!=begin:
            # Preserve reviewed historical identities and exclude ambiguous vendor reuse.
            outside['listing_identity_disagreement']+=1;continue
        sec['list_date']=begin;sec['delist_date']=delist
        if not sec['provider_addresses']:
            sec['provider_addresses']=[dict(code=code,start=begin,end=delist,source_refs=[h])]
        effective=max(begin,start_day)
        if effective>start_day:intervals.append(dict(start=start_day,end_exclusive=effective,status='excluded',
            reason='Tushare listing date later than this session',source_refs=[h]))
        intervals.append(dict(start=effective,end_exclusive=min(delist or end_exclusive,end_exclusive),status='known',
            reason='Tushare dated listing roster; latest-series exploration',source_refs=[h]))
        if delist and delist<end_exclusive:intervals.append(dict(start=delist,end_exclusive=end_exclusive,status='excluded',
            reason='Tushare recorded delisting date',source_refs=[h]))
        eligible[code]=(by_code[code],begin,delist)
    return eligible,dict(outside)


def prepare_corporate(db,meta,corporate,sources,first):
    addresses={s['security_id']:s['code'] for s in meta['securities']}
    groups=[];issues=[];prices=defaultdict(set)
    for h, in db.execute("SELECT DISTINCT body_sha256 FROM observations WHERE api='dividend' ORDER BY 1"):
        rows=[json.loads(payload) for payload, in db.execute("SELECT payload FROM observations WHERE api='dividend' AND body_sha256=? ORDER BY row_index",(h,))]
        res=normalize_dividend_rows(rows,security_map=addresses,source=sources[h])
        groups.append(res['actions']);issues.extend(res['issues'])
    merged=merge_actions(*groups);issues+=merged['issues']
    old={x['event_id']:x for x in corporate['distributions']}
    before=len(old)
    econ=('record_date','ex_date','pay_date','share_available_date','cash_gross_per_share','bonus_ratio')
    for event in merged['actions']:
        if max((event.get(k) or '') for k in ('ex_date','pay_date','share_available_date','record_date'))<first:continue
        eid=event['event_id'];sid=event['security_id']
        if eid in old:
            prev=old[eid]
            def norm(k,v):
                return Decimal(str(v)) if v is not None and k in ('cash_gross_per_share','bonus_ratio') else v
            if any(norm(k,event.get(k))!=norm(k,prev.get(k)) for k in econ):
                issues.append(dict(code='corporate_terms_conflict',event_id=eid,security_id=sid,
                    dates={k:event.get(k) for k in ('record_date','ex_date','pay_date')},source_refs=event['source_refs']))
        elif event['ex_date']>=first:
            corporate['distributions'].append(event);old[eid]=event
        else:
            issues.append(dict(code='late_prior_epoch_event',event_id=eid,security_id=sid,
                dates={k:event.get(k) for k in ('ex_date','record_date','pay_date')},source_refs=event['source_refs']))
    for v in corporate['distributions']:
        if v.get('ex_date','')>=first:prices[(v['security_id'],v['ex_date'])].add(Decimal(v.get('bonus_ratio') or '0')!=0)
    seen=set()
    for issue in issues:
        key=hashlib.sha256(canonical(issue)).hexdigest()
        if key not in seen:corporate['issues'].append(issue);seen.add(key)
    return prices,dict(new_events=len(old)-before,new_issue_records=len(seen))


def readings(db,api,day):
    groups=defaultdict(list)
    for code,payload in db.execute('SELECT code,payload FROM observations WHERE api=? AND day=? ORDER BY code,body_sha256,row_index',(api,day)):
        r=json.loads(payload)
        if r not in groups[code]:groups[code].append(r)
    return groups


def single(group,code,kind):
    rows=group.get(code,[])
    if len(rows)>1:raise ValueError('同一证券同日数据冲突 '+kind+' '+code)
    return rows[0] if rows else {}


def financials(db,observations,base,previous_sources):
    increments=defaultdict(list)
    retained=('ts_code','ann_date','f_ann_date','end_date','report_type','update_flag','total_assets','total_liab',
              'total_hldr_eqy_exc_min_int','oth_eqt_tools')
    bodies={s['body_sha256']:s['body_path'] for s in previous_sources
            if s.get('api')=='balancesheet_vip' and s.get('body_path','').startswith('increment-originals/')}
    legacy=set()
    for code,entries in observations.items():
        for row in entries:
            h=row.get('source_sha256')
            if h not in bodies:continue
            if 'total_hldr_eqy_exc_min_int' in row and 'oth_eqt_tools' in row:
                increments[code].append(row)
            else:
                legacy.add(h)
    for h in sorted(legacy):
        body=base/bodies[h]
        if sha(body)!=h:raise ValueError('上一期财报原始响应摘要不符 '+h)
        raw=json.loads(body.read_bytes())
        if raw['code']!=0 or not set(retained)<=set(raw['data']['fields']):
            raise ValueError('上一期财报原件不含登记字段 '+h)
        for values in raw['data']['items']:
            row=dict(zip(raw['data']['fields'],values,strict=True),source_sha256=h)
            increments[row['ts_code']].append(row)
    carried=sum(map(len,increments.values()))
    for code,h,payload in db.execute("SELECT code,body_sha256,payload FROM observations WHERE api='balancesheet_vip' ORDER BY code,day,body_sha256,row_index"):
        r=dict(json.loads(payload),source_sha256=h);increments[code].append(r)
        observations.setdefault(code,[]).append({**{k:r[k] for k in (*retained,*EQUITY_DETAILS) if k in r},'source_sha256':h})
    timelines={}
    for code,rs in increments.items():
        balance,_=balance_timeline(rs); equity,_=equity_timeline(rs)
        timelines[code]=[(tuple(v['effective_date'] for v in seq),seq) for seq in (balance,equity)]
    return timelines,{'carried_observations':carried,'legacy_source_pages':len(legacy)}


def factor_anchor_state(previous, cutoff_index, vendor_factor, *, first_listing):
    """An established series can continue only from an observed common trading day."""
    if first_listing:
        return 'new_listing'
    if not previous or previous['date'] != cutoff_index:
        return 'prior_session_missing'
    old = previous['adj_factor']
    if not np.isfinite(old) or old <= 0:
        return 'prior_factor_unknown'
    if vendor_factor is None or not np.isfinite(vendor_factor) or vendor_factor <= 0:
        return 'vendor_anchor_unknown'
    return 'aligned' if old == vendor_factor else 'compare_overlap'


def verified_factor_ratio(overlap, prior_ratio=None):
    """Check three shared price sessions, retaining the original scale across float64 storage."""
    if len(overlap)!=3:
        return None
    if prior_ratio:
        numerator,denominator=map(Decimal,prior_ratio)
        if numerator>0 and denominator>0 and all(
                float(Decimal(str(fresh))*numerator/denominator)==saved for saved,fresh in overlap):
            return numerator,denominator
    old_anchor,vendor_anchor=(Decimal(str(v)) for v in overlap[-1])
    if all(Decimal(str(old))*vendor_anchor==Decimal(str(new))*old_anchor for old,new in overlap):
        return old_anchor,vendor_anchor
    return None


def verified_halt_overlap(prior_ratio, frozen_status, frozen_volume, frozen_prices, halt_records):
    """A known factor scale can span a session independently observed as fully halted."""
    return (bool(prior_ratio) and frozen_status == 1 and frozen_volume == 0
            and all(price == 0 for price in frozen_prices)
            and _suspension(halt_records, daily_rows=())[0] is True)


def build(base,root,dest):
    ledger=root/('normalized-factor-overlap' if (root/'normalized-factor-overlap/manifest.json').is_file() else 'normalized-complete')
    if (root/'normalized-factor-halts/manifest.json').is_file():
        ledger=root/'normalized-factor-halts'
    lm=json.loads((ledger/'manifest.json').read_bytes())
    if any(sha(ledger/n)!=lm['files'][n] for n in ('observations.sqlite','archive-sha256.json')):
        raise ValueError('规范化增量摘要不符')
    base_manifest=json.loads((base/'manifest.json').read_bytes())
    available={}
    for name,expected in base_manifest['files_sha256'].items():
        key=Path(name)
        if key.is_absolute() or '..' in key.parts:raise ValueError('清单引用越出数据目录')
        if (base/key).is_file():
            if sha(base/key)!=expected:raise ValueError('基准原件摘要不符 '+name)
            available[name]=expected
    availability_sha256=hashlib.sha256(canonical(available)).hexdigest()
    identity=hashlib.sha256(canonical([sha(base/'manifest.json'),availability_sha256,
                                       sha(ledger/'manifest.json'),sha(Path(__file__))])).hexdigest()
    if dest.exists():
        m=json.loads((dest/'manifest.json').read_bytes())
        if m.get('increment',{}).get('identity')!=identity:raise FileExistsError(dest)
        expected_names=set(available)|{n for n in m['files_sha256'] if n.startswith('increment-originals/')}
        for n in expected_names:
            if sha(dest/n)!=m['files_sha256'][n]:raise ValueError('已有候选损坏 '+n)
        return m['increment']
    dest.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect((ledger/'observations.sqlite').resolve().as_uri()+'?mode=ro',uri=True) as db, tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage=Path(tmp)/'data';stage.mkdir()
        manifest=json.loads((base/'manifest.json').read_bytes())
        runtime=('bars.npz','day_index.npz','corporate.json','financial-observations.json.gz','financial-valuation.json',
                 'meta.json','research-enrichment.json','evidence-index.json')
        for n in runtime:
            if sha(base/n)!=manifest['files_sha256'][n]:raise ValueError('运行文件与基准清单不符 '+n)
        for relative,expected in manifest['files_sha256'].items():
            key=Path(relative)
            if key.is_absolute() or '..' in key.parts:raise ValueError('清单引用越出数据目录')
            if relative in runtime:continue
            old=base/key
            if old.is_file():
                if sha(old)!=expected:raise ValueError('历史附件摘要不符 '+relative)
                new=stage/key;new.parent.mkdir(parents=True,exist_ok=True);os.link(old,new)
        meta=json.loads((base/'meta.json').read_bytes());corp=json.loads((base/'corporate.json').read_bytes())
        index=json.loads((base/'evidence-index.json').read_bytes()); sources=index_evidence(root,stage,manifest,index,ledger)
        previous_sources=tuple(meta['source_manifest'])
        meta['source_manifest'].extend(sources.values())
        calendar=meta['calendar']; cutoff=calendar[-1]; oldcal=len(calendar)
        all_dates=[v[0] for v in db.execute("SELECT day FROM observations WHERE api='trade_cal' AND code='SSE' ORDER BY day")]
        if iso(all_dates[0])!=(date.fromisoformat(meta.get('increment',{}).get('end',cutoff))+timedelta(days=1)).isoformat():raise ValueError('增量起点不连续')
        days=[r[0] for r in db.execute("SELECT day FROM observations WHERE api='trade_cal' AND code='SSE' AND json_extract(payload,'$.is_open')=1 ORDER BY day")]
        first=iso(all_dates[0]);end=iso(all_dates[-1]);calendar.extend(map(iso,days))
        eligible,excluded=roster(db,meta,first,end)
        price_events,corp_counts=prepare_corporate(db,meta,corp,sources,first)
        with gzip.open(base/'financial-observations.json.gz','rb') as reader:observations=json.load(reader)
        timelines,financial_carry=financials(db,observations,base,previous_sources)
        counts=Counter(); nulls=Counter(); ledger_rows=[];baseline={}
        if meta.get('precision',{}).get('factor_basis') != 'tushare_decimal_1e4':
            raise ValueError('基准尚未迁移到供应商四位因子，请先运行 build_precision_runtime.py build')
        from build_precision_runtime import exact_factor
        last_factors={}
        factor_halts=Counter()
        with np.load(base/'bars.npz',allow_pickle=False) as bars:
            oldsid=bars['sid'];oldday=bars['date'];oldn=len(oldsid)
            boundaries=np.flatnonzero(np.r_[oldsid[1:]!=oldsid[:-1],True])
            anchors=readings(db,'adj_factor',cutoff.replace('-',''))
            base_states=('financial_observed','financial_report_period','financial_published_date','total_assets','total_liability',
                        'financial_pb_observed','equity_report_period','equity_published_date','parent_equity','other_equity_instruments')
            for first_row,i in zip(np.r_[0,boundaries[:-1]+1],boundaries,strict=True):
                c=meta['securities'][int(oldsid[i])]['code'];baseline[c]={'row':int(i),'first_row':int(first_row),'date':int(oldday[i])}
            for key in (*base_states,'adj_factor'):
                arr=bars[key]
                for c,v in baseline.items():v[key]=arr[v['row']].item()
            for code,prev in baseline.items():
                factor=prev['adj_factor']
                if not np.isfinite(factor):continue
                last_factors[code]=(prev['date'],exact_factor(factor))
                observed=single(anchors,code,'adj_factor').get('adj_factor')
                if prev['date']==oldcal-1 and observed is not None and exact_factor(observed)!=exact_factor(factor):
                    raise ValueError('供应商修订了已有复权因子，需重建受影响历史 '+code)
            for offset,rawday in enumerate(days):
                day=iso(rawday);tables={a:readings(db,a,rawday) for a in ('daily','adj_factor','daily_basic','suspend_d','stk_limit','stock_st','bak_basic')}
                for code,(sid,begin,delist) in eligible.items():
                    if day<begin or (delist and day>=delist):continue
                    daily=single(tables['daily'],code,'daily');basic=single(tables['daily_basic'],code,'daily_basic')
                    adj=single(tables['adj_factor'],code,'adj_factor').get('adj_factor')
                    limits=single(tables['stk_limit'],code,'stk_limit');name=single(tables['bak_basic'],code,'bak_basic').get('name')
                    halts=tables['suspend_d'].get(code,[])
                    halted,opening=_suspension(halts,daily_rows=[daily] if daily else [])
                    if not daily and not halts:
                        counts['listed_without_bar_or_halt']+=1;continue
                    if daily and not all(daily.get(k) is not None and daily[k]>0 for k in ('open','high','low','close')):
                        raise ValueError('行情值缺失 '+code+' '+day)
                    if daily and not daily['low']<=min(daily['open'],daily['close'])<=max(daily['open'],daily['close'])<=daily['high']:
                        raise ValueError('OHLC 顺序错误')
                    if daily and basic and Decimal(str(daily['close']))!=Decimal(str(basic['close'])):raise ValueError('日线与估值收盘不符')
                    if not daily and halted is False:halted=None;opening=None
                    up=fixed(limits.get('up_limit'));down=fixed(limits.get('down_limit'))
                    valid_limits=0 < down <= up <= np.iinfo(np.int32).max
                    if limits and not valid_limits:
                        counts['unusable_or_out_of_range_vendor_limits']+=1
                    event=price_events.get((meta['securities'][sid]['security_id'],day),set())
                    if adj is not None:
                        factor_units=exact_factor(adj)
                    elif halted is True and not event and last_factors.get(code,(None,None))[0]==oldcal+offset-1:
                        factor_units=last_factors[code][1]
                        factor_halts[code]+=1
                    else:
                        factor_units=None
                    if factor_units is not None:last_factors[code]=(oldcal+offset,factor_units)
                    adj=None if factor_units is None else factor_units/10000
                    row=dict(sid=sid,date=oldcal+offset,adj_factor=np.nan if adj is None else adj,
                        suspended=-1 if halted is None else int(halted),opening_blocked=-1 if opening is None else int(opening),
                        st=int(bool(tables['stock_st'].get(code))),delisting=-1 if name is None else int('退' in name),
                        circ_mv=basic.get('circ_mv') if basic.get('circ_mv') is not None else np.nan,circ_mv_unit=0,
                        corporate_action_pending=int(bool(event)),share_unit_changed=int(True in event),daily_basic_observed=int(bool(basic)),
                        financial_observed=0,financial_pb_observed=0,other_equity_blank_assumed_zero=0,pe_ttm_reviewed=0,
                        price_limit_status=0 if valid_limits else 2,
                        limit_up=up if valid_limits else 0,limit_down=down if valid_limits else 0,
                        provider_reference_price=fixed(daily.get('pre_close')),volume=fixed(daily['vol'],100) if daily and daily.get('vol') is not None else (0 if halted is True else -1),
                        amount=fixed(daily['amount'],1000) if daily and daily.get('amount') is not None else -1)
                    for k in ('open','high','low','close'):row[k]=fixed(daily.get(k))
                    for k,(provider,scale) in DAILY_BASIC_FIELDS.items():
                        v=basic.get(provider);row[k]=float(Decimal(str(v))*scale) if v is not None else np.nan
                    row['pe_ttm_provider']=row['pe_ttm']
                    anchor=baseline.get(code,{})
                    for k in base_states:
                        if k in anchor:row[k]=anchor[k]
                    for which,(dates,seq) in enumerate(timelines.get(code,())):
                        i=bisect_left(dates,rawday)-1
                        if i<0:continue
                        v=seq[i]; period=int(v['report_period']);prior='equity_report_period' if which else 'financial_report_period'
                        published=int(v['published_date'])
                        prior_date='equity_published_date' if which else 'financial_published_date'
                        if (period,published)<(int(row.get(prior,0)),int(row.get(prior_date,0))):continue
                        if which:
                            row.update(equity_report_period=period,equity_published_date=published,financial_pb_observed=int(v['observed']))
                            for k in ('parent_equity','other_equity_instruments'):
                                row[k]=np.nan if v[k] is None else float(v[k])
                        else:
                            row.update(financial_report_period=period,financial_published_date=published,financial_observed=int(v['financial_observed']))
                            for k in ('total_assets','total_liability'):
                                row[k]=np.nan if v[k] is None else float(v[k])
                    denominator=row.get('parent_equity',np.nan)-row.get('other_equity_instruments',np.nan)
                    row['pb_financial']=row['total_mv']/denominator if np.isfinite(denominator) and denominator>0 and row.get('parent_equity',np.nan)>0 and np.isfinite(row['total_mv']) else np.nan
                    row['financial_pb_observed'] &= int(bool(basic))
                    for k in ('adj_factor','pb_financial','pe_ttm'):
                        nulls[k]+=int(not np.isfinite(row[k]))
                    for k in ('opening_blocked','delisting'):nulls[k]+=int(row[k]<0)
                    counts['traded_rows']+=int(bool(daily))
                    ledger_rows.append(row)
            sid=np.array([r['sid'] for r in ledger_rows],dtype=oldsid.dtype)
            dates=np.array([r['date'] for r in ledger_rows],dtype=oldday.dtype)
            seq=np.lexsort((np.r_[oldday,dates],np.r_[oldsid,sid]))
            inverse=np.empty(len(seq),dtype=np.int32);inverse[seq]=np.arange(len(seq),dtype=np.int32)
            from numpy.lib.format import write_array
            from zipfile import ZipFile,ZIP_DEFLATED,ZipInfo
            with ZipFile(stage/'bars.npz','w',compression=ZIP_DEFLATED,allowZip64=True) as fields:
                for k in bars.files:
                    a=bars[k]
                    fallback=np.nan if a.dtype.kind=='f' else (-1 if k in ('rule','terms_rule') else 0)
                    extension=np.asarray([r.get(k,fallback) for r in ledger_rows],dtype=a.dtype)
                    result=np.r_[a,extension][seq]
                    if not np.array_equal(result[inverse[:oldn]],a,equal_nan=True):raise ValueError('历史列有变化 '+k)
                    entry=ZipInfo(k+'.npy');entry.compress_type=ZIP_DEFLATED
                    with fields.open(entry,'w',force_zip64=True) as f:write_array(f,result,allow_pickle=False)
            with np.load(base/'day_index.npz') as old:
                # Match Panel.day_slice's binary search by sorting each day by the stable
                # security ordinal. The provider roster is sorted by trading code.
                daily_order=np.lexsort((sid,dates))
                if np.any((dates[daily_order][1:]==dates[daily_order][:-1]) &
                          (sid[daily_order][1:]<=sid[daily_order][:-1])):
                    raise ValueError('日索引存在重复证券序号')
                day_rows=np.r_[inverse[old['day_rows']],inverse[oldn+daily_order]]
                ptr=np.r_[old['day_ptr'],oldn+np.cumsum(np.bincount(dates-oldcal,minlength=len(days)))]
                if len(np.unique(day_rows))!=len(seq) or ptr[-1]!=len(seq):raise ValueError('行索引未覆盖全体')
                np.savez_compressed(stage/'day_index.npz',day_rows=day_rows.astype(old['day_rows'].dtype),day_ptr=ptr.astype(old['day_ptr'].dtype))
        for key,versions in meta['benchmarks'].items():
            for version in versions:
                rows=list(db.execute("SELECT day,payload,body_sha256 FROM observations WHERE api='index_daily' AND code=? ORDER BY day",(version['ts_code'],)))
                extension=[dict(date=iso(d),close=str(json.loads(v)['close'])) for d,v,h in rows if iso(d)>cutoff]
                if [r['date'] for r in extension]!=list(map(iso,days)):raise ValueError('基准指数日期不全 '+key)
                version['rows'].extend(extension);version['source_refs']=sorted(set(version['source_refs'])|{h for d,v,h in rows})
                version['version']+=':increment:'+identity[:16]
        meta['row_count']=len(seq);meta['dataset_identity']+=':exploratory-increment:'+identity[:16]
        levels={'status':'exploratory_candidate','scope':'SSE/SZSE; BSE raw responses only',
                'identity':identity,'available_parent_files_sha256':availability_sha256,'parent_manifest_sha256':sha(base/'manifest.json'),'raw_archive_identity':lm['snapshot_identity'],
                'start':first,'end':end,'sessions':len(days),'added_rows':len(ledger_rows),'counts':dict(counts),'excluded_roster':excluded,
                'null_fields':dict(nulls),'factor_basis':'tushare_decimal_1e4','halt_factor_carry':dict(factor_halts),
                'corporate':corp_counts,
                'base_evidence_files_missing':sum(not (base/f).is_file() for f in manifest['files_sha256'] if not f.startswith('increment-originals/')),
                'financial_daily_visibility':'max(ann_date,f_ann_date) strictly before session; intraday publication time unobserved',
                'financial_carry':financial_carry,
                'historical_prefix_columns_verified':len(bars.files),'generated_files':list(runtime)}
        meta['increment']=levels
        for name,obj in [('meta.json',meta),('corporate.json',corp),('evidence-index.json',index)]:
            dump(stage/name,obj)
        with (stage/'financial-observations.json.gz').open('wb') as raw:
            with gzip.GzipFile(filename='',mode='wb',fileobj=raw,mtime=0) as gz:gz.write(canonical(observations))
        for n in ('financial-valuation.json','research-enrichment.json'):
            obj=json.loads((base/n).read_bytes());obj['increment']=levels;dump(stage/n,obj)
        manifest.update(increment=levels,calendar=len(calendar),securities=len(meta['securities']),row_count=len(seq),
                        distributions=len(corp['distributions']),issues=len(corp['issues']))
        manifest['files_sha256'].update({n:sha(stage/n) for n in runtime})
        dump(stage/'manifest.json',manifest);stage.rename(dest)
        return levels


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('base','archive','out'):parser.add_argument('--'+name,type=Path,required=True)
    a=parser.parse_args()
    print(json.dumps(build(a.base.resolve(),a.archive.resolve(),a.out.resolve()),ensure_ascii=False))
