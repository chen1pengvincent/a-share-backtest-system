"""保留签发清单，对七套面板的空值处理实况和新构建器作独立复核。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import numpy as np

p=Path(__file__).resolve().parent
pkg=p.parents[1]/'股票系统交接包-v3.1.1'
def read(f):return json.loads(f.read_bytes())
def sha(f):
    with f.open('rb') as s:return hashlib.file_digest(s,'sha256').hexdigest()
parser=argparse.ArgumentParser();parser.add_argument('--release-root',type=Path,default=p);release=parser.parse_args().release_root
coverage={}
for meta in sorted((release/'底座').glob('*/meta.json')):
    base=meta.parent
    with np.load(base/'bars.npz') as a:
        flags=int(np.count_nonzero(a['other_equity_blank_assumed_zero']))
        pb=a['pb_financial'];other=a['other_equity_instruments']
        contrad=int(np.count_nonzero((pb>0)&~np.isfinite(other)))
    assert flags==contrad==0
    coverage[base.name]=dict(manifest_sha256=sha(base/'manifest.json'),
        valuation_file_sha256=sha(base/'financial-valuation.json'), historical_sidecar_tag=read(base/'financial-valuation.json').get('blank_other_equity'),
        meta_tag=read(meta).get('financial_valuation',{}).get('blank_other_equity'),
        flagged_assumed_zero_rows=flags,positive_pb_without_known_other_equity=contrad)
assert len(coverage)==7
name='share-transfer-v36-scope30'
old=release/'底座'/name
builder=pkg/'source/scripts/build_precision_runtime.py'
with tempfile.TemporaryDirectory(dir=p) as tmp:
    new=Path(tmp)/name
    subprocess.run([sys.executable,str(builder),'build','--base',str(pkg/'data/market-repaired-20261120'/name),
                    '--index',str(release/'索引'),'--share-facts',str(p/'退市股回填事实.json'),'--out',str(new)],check=True)
    with np.load(old/'bars.npz') as a,np.load(new/'bars.npz') as b:
        assert set(a.files)==set(b.files)
        for k in a.files:
            assert a[k].dtype==b[k].dtype and np.array_equal(a[k],b[k],equal_nan=True),k
        cols=len(a.files);n=len(a['sid'])
    policy=read(new/'precision-report.json')['financial_policy']
    for obj in [read(new/'financial-valuation.json'),read(new/'meta.json')['financial_valuation']]:
        assert all(obj[k]==v for k,v in policy.items())
    assert policy['blank_other_equity']=='unavailable'
    assert read(old/'precision-report.json')['coverage']==read(new/'precision-report.json')['coverage']
    test=dict(scope=name,columns=cols,rows=n,all_runtime_arrays_equal=True,old_bars_sha256=sha(old/'bars.npz'),
              new_bars_sha256=sha(new/'bars.npz'),new_precision_report_sha256=sha(new/'precision-report.json'),
              builder_sha256=sha(builder),new_policy=policy)
result=dict(signed_bases=coverage,independent_rebuild=test,interpretation='已签发输入留存原字节。对于签发文件中的旧空值说明，以本次逐行复核和现行数据规范解释。')
(release/'财务元数据勘误.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
print(name,cols,n,test['old_bars_sha256']==test['new_bars_sha256'])
