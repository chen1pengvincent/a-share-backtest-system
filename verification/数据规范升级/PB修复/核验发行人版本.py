"""对照签发源与正式权益时间线，提供全部发行人版本的可查询核实账。"""
from bisect import bisect_right
from decimal import Decimal as D
import gzip,hashlib,json
from pathlib import Path
v=Path(__file__).resolve().parent;p=v.parent
source=p.parents[1]/'股票系统交接包-v3.1.1/data/market-repaired-20261120/share-transfer-v35-scope30'
def read(f):return json.loads(f.read_bytes())
def sha(f):
    with f.open('rb') as h:return hashlib.file_digest(h,'sha256').hexdigest()
bi=read(v/'索引/balance_index.json')
assert sha(source/'meta.json')==bi['issuer_supplements']['meta_sha256']==read(source/'manifest.json')['files_sha256']['meta.json']
timeline_file=v/'索引/balances.json.gz';assert sha(timeline_file)==bi['timeline_sha256']
with gzip.open(timeline_file) as h:timelines=json.load(h)
versions=[];outside=[]
for block in read(source/'meta.json')['financial_valuation']['issuer_equity_supplements']:
    for r in block['versions']:
        code,end,pub=r['code'],r['period'],r['published'];parent=D(r['parent_equity_yuan']);other=D(r['other_equity_instruments_yuan']);rows=timelines[code]
        i=bisect_right([s['effective_date'] for s in rows],pub)-1;assert i>=0
        current=rows[i];active=current['report_period']==end
        status='verified_zero_other_equity_supplement' if other==0 else 'verified_other_equity_supplement'
        if active:
            assert current['published_date']==pub and status in current['ordinary_equity_evidence']
            assert D(current['parent_equity'])==parent and D(current['other_equity_instruments'])==other
            assert r['source_sha256'] in current['source_sha256']
        else:
            assert current['report_period']>end
            outside.append([code,end,pub,current['report_period'],current['published_date']])
        versions.append(dict(code=code,end_date=end,ann_date=pub,f_ann_date=pub,version_priority=2,verified=True,
                             status=status,common_equity=str(parent-other),parent_equity_yuan=str(parent),other_equity_instruments_yuan=str(other),
                             source_sha256=r['source_sha256'],block_sha256=block['facts_sha256'],active_latest_report=active))
assert len({(r['code'],r['end_date'],r['ann_date']) for r in versions})==bi['issuer_supplements']['versions']==1302
(v/'发行人核实版本清单.json').write_text(json.dumps(dict(balance_index_sha256=sha(v/'索引/balance_index.json'),source_meta_sha256=sha(source/'meta.json'),versions=versions),ensure_ascii=False,indent=2))
(v/'发行人补丁时点复核.json').write_text(json.dumps(dict(input_versions=len(versions),missing_from_active_latest_report_timeline=outside,matched_active_unique=len(versions)-len(outside)),ensure_ascii=False,indent=2))
print(len(versions),'个核实版本；同日已有更新报告期',len(outside))
