"""逐个 NPY 成员核对七种单源对照底座。"""
from hashlib import file_digest
import json
from pathlib import Path
from zipfile import ZipFile
v=Path(__file__).resolve().parent;p=v.parent
def read(f):return json.loads(f.read_bytes())
def sha(f):
    with f.open('rb') as stream:return file_digest(stream,'sha256').hexdigest()
def parts(base):
    with ZipFile(base/'bars.npz') as archive:
        result={}
        for name in archive.namelist():
            with archive.open(name) as stream:result[name[:-4]]=file_digest(stream,'sha256').hexdigest()
    return result
pairs={
    '历史30':(v/'底座/share-transfer-v35-scope30',v/'价值归因/历史30-仅换估值底座',{'pe_ttm','pb_financial'}),
    '全市场':(v/'底座/发布窗5562',v/'价值归因/全市场-单源',{'pe_ttm','pb_financial'}),
    '样本300':(v/'底座/样本300',v/'价值归因/样本300-单源',{'pe_ttm','pb_financial'}),
    'F01_BP':(v/'底座/share-transfer-v35-scope30',v/'价值归因/F01_BP-单源',{'pb_financial'}),
    'S05_VALUE':(v/'底座/share-transfer-v35-scope30',v/'价值归因/S05_VALUE-单源',{'pe_ttm'}),
    'S01_DMA':(v/'修复前/底座/share-transfer-v35-scope30',p/'价值归因/S01_DMA-单字段底座',{'adj_factor'}),
    '指标39':(v/'修复前/底座/指标39',p/'价值归因/指标39-仅换复权',{'adj_factor'})}
out={}
for key,(before,after,wanted) in pairs.items():
    for ds in (before,after):
        m=read(ds/'manifest.json')
        for name in ('bars.npz','day_index.npz','corporate.json','meta.json'):
            assert sha(ds/name)==m['files_sha256'][name],(key,ds,name)
    for name in ('corporate.json','day_index.npz'):assert sha(before/name)==sha(after/name)
    ma,mb=read(before/'meta.json'),read(after/'meta.json')
    for field in ('calendar','securities'):assert ma[field]==mb[field]
    a,b=parts(before),parts(after);assert a.keys()==b.keys()
    changes={name:[h,b[name]] for name,h in a.items() if h!=b[name]}
    assert set(changes)==wanted,(key,list(changes))
    out[key]=dict(production=sha(before/'manifest.json'),control=sha(after/'manifest.json'),changed=changes,number_of_columns=len(a),unchanged={name:h for name,h in a.items() if h==b[name]})
(v/'单源底座逐列核验.json').write_text(json.dumps(out,ensure_ascii=False,indent=2));print({k:list(r['changed']) for k,r in out.items()})
