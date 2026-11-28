"""按同一股票行、同一成交过滤复算 PB；对沿用案例验证非财务行情逐列不变。"""
from collections import Counter
from decimal import Decimal
from hashlib import file_digest
import json
from pathlib import Path
from zipfile import ZipFile
import numpy as np
p=Path(__file__).resolve().parent;v=p/'PB修复'
def read(f):return json.loads(f.read_bytes())
def sha(f):
    with f.open('rb') as s:return file_digest(s,'sha256').hexdigest()
def npy_digest(z,key):
    with z.open(key) as s:return file_digest(s,'sha256').hexdigest()
def dump(f,body):f.write_text(json.dumps(body,ensure_ascii=False,indent=2))
allowed={'pb_financial','parent_equity','other_equity_instruments','financial_pb_observed','equity_published_date','equity_report_period','other_equity_blank_assumed_zero'}
coverage={}
for base in sorted((v/'底座').iterdir()):
    if not (base/'manifest.json').is_file():continue
    old=v/'修复前/底座'/base.name
    manifests=[read(path/'manifest.json') for path in (old,base)]
    for path,m in zip((old,base),manifests):
        for name in ('bars.npz','meta.json','day_index.npz','corporate.json','precision-report.json','financial-valuation.json'):
            assert sha(path/name)==m['files_sha256'][name],(base.name,name)
    report=read(base/'precision-report.json')
    assert report['balance_index']==sha(v/'索引/balance_index.json') and report['factor_index']==sha(v/'索引/factor_index.json')
    different={};same={}
    with ZipFile(old/'bars.npz') as before,ZipFile(base/'bars.npz') as after:
        assert set(before.namelist())==set(after.namelist())
        for name in before.namelist():
            key=name.removesuffix('.npy');left=npy_digest(before,name);right=npy_digest(after,name)
            if left==right:same[key]=left
            else:different[key]={'old':left,'new':right}
    assert set(different)<=allowed,(base.name,different)
    assert manifests[0]['files_sha256']['corporate.json']==manifests[1]['files_sha256']['corporate.json']
    meta=read(base/'meta.json')
    assert meta['securities']==read(old/'meta.json')['securities'] and meta['calendar']==read(old/'meta.json')['calendar']
    with np.load(old/'bars.npz') as a,np.load(base/'bars.npz') as b:
        dates=b['date'];sids=b['sid'];day=meta['calendar'].index('2012-01-04')
        active=(b['volume']>0)&(b['close']>0)&(dates>=day)
        if 'projection' in manifests[1]:
            codes=set(manifests[1]['projection']['universe']);members=[i for i,sec in enumerate(meta['securities']) if sec['code'] in codes]
            assert len(codes)==len(members);active &= np.isin(sids,members)
        oldpb,newpb=a['pb_financial'],b['pb_financial'];parent,other,mv=b['parent_equity'],b['other_equity_instruments'],b['total_mv']
        valid=np.isfinite(parent)&np.isfinite(other)&(parent>0)&(parent-other>0)&np.isfinite(mv)&(mv>0)
        assert np.array_equal(np.isfinite(newpb),valid) and np.array_equal(newpb[valid],mv[valid]/(parent-other)[valid])
        assert not np.any(b['other_equity_blank_assumed_zero'])
        stockdays=int(active.sum());pre=int((active&(oldpb>0)).sum());post=int((active&(newpb>0)).sum())
        assert stockdays==report['coverage']['backtest_traded']['denominator'] and post==report['coverage']['backtest_traded']['pb_after']
        prev=read(old/'precision-report.json')['coverage']['backtest_traded'];assert pre==prev['pb_after']
        missing=active&~valid;reasons={}
        for name,cond in [('无在先公告',b['equity_published_date']<=0),('归母权益缺失',~np.isfinite(parent)),('归母权益非正',parent<=0),('其他权益未知',~np.isfinite(other)),('普通股权益非正',parent-other<=0),('市值无有效值',~(mv>0))]:
            reasons[name]=int((missing&cond).sum());missing &= ~cond
        assert missing.sum()==0 and sum(reasons.values())==stockdays-post
        coverage[base.name]=dict(old_manifest=sha(old/'manifest.json'),new_manifest=sha(base/'manifest.json'),precision_report_sha256=sha(base/'precision-report.json'),old_report_sha256=sha(old/'precision-report.json'),denominator=stockdays,previous=pre,current=post,missing_causes=reasons,unchanged_columns=same,changed_columns=different,loaded_calendar_and_identities_match=True,corporate_sha256=manifests[1]['files_sha256']['corporate.json'])
        if base.name=='share-transfer-v35-scope30':
            gaps=active&~valid;ids,nums=np.unique(sids[gaps],return_counts=True)
            coverage[base.name]['missing_by_code']={meta['securities'][i]['code']:int(n) for i,n in zip(ids,nums)}
            idx=meta['calendar'].index('2013-07-01');si=next(i for i,sec in enumerate(meta['securities']) if sec['code']=='002142.SZ');hits=np.where((sids==si)&(dates==idx))[0];assert len(hits)==1
            i=hits[0];ex=read(v/'修复前/价值归因/历史缺值示例.json')['example'];assert not np.isfinite(oldpb[i]) and newpb[i]>0
            blocks=read(p.parents[1]/'股票系统交接包-v3.1.1/data/market-repaired-20261120/share-transfer-v35-scope30/meta.json')['financial_valuation']['issuer_equity_supplements']
            fact=next(x for block in blocks for x in block['versions'] if x['code']==ex['code'] and x['period']==ex['report_period'])
            assert str(int(b['equity_published_date'][i]))==fact['published'] and Decimal(str(parent[i]))==Decimal(fact['parent_equity_yuan']) and other[i]==0
            dump(v/'价值归因/历史缺值示例.json',dict(example=dict(ex,pre_fix_pb=None,new_pb=float(newpb[i]),official_fact=fact),base_manifest=sha(base/'manifest.json'),prior_manifest=sha(old/'manifest.json')))
assert len(coverage)==7
dump(v/'七套底座分母及输入差异.json',coverage)
