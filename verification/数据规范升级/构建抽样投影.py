from pathlib import Path
import argparse,json,sys,tempfile
import numpy as np
from zipfile import ZipFile,ZipInfo,ZIP_DEFLATED
p=Path(__file__).resolve().parent;sys.path.insert(0,str(p.parents[1]/'股票系统交接包-v3.1.1/source/scripts'))
from build_precision_runtime import read,save,sha256
base=p/'底座/发布窗5562';e=p.parent
parser=argparse.ArgumentParser();parser.add_argument('--only',choices=['样本300','指标39']);parser.add_argument('--out-root',type=Path,default=p/'底座');parser.add_argument('--base',type=Path,default=base);args=parser.parse_args();base=args.base
args.out_root.mkdir(exist_ok=True,parents=True)
exchange=read(base/'corporate.json')['share_exchanges']
for name,txt in [('指标39',p/'指标39股名单.txt'),('样本300',e/'市场实验/sample300.txt')]:
 if args.only and args.only!=name:continue
 out=args.out_root/name
 if out.exists():continue
 meta=read(base/'meta.json');codes=set(txt.read_text().split());ids=[i for i,v in enumerate(meta['securities']) if v['code'] in codes];assert len(ids)==len(codes)
 entry_ids={meta['securities'][i]['security_id'] for i in ids}
 holdings_ids=set(entry_ids)
 while True:
    more={event['target_security_id'] for event in exchange if event['security_id'] in holdings_ids}-holdings_ids
    if not more:break
    holdings_ids.update(more)
 support_ids=[i for i,s in enumerate(meta['securities']) if s['security_id'] in holdings_ids-entry_ids]
 support_codes=[meta['securities'][i]['code'] for i in support_ids]
 with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
    s=Path(tmp)/'new';s.mkdir()
    for f in base.iterdir():
        if f.name not in ('manifest.json','bars.npz','day_index.npz','precision-report.json'): (s/f.name).symlink_to(f.resolve())
    with np.load(base/'bars.npz') as bars,ZipFile(s/'bars.npz','w',ZIP_DEFLATED) as dst:
        selection=np.isin(bars['sid'],ids);selected=np.isin(bars['sid'],ids+support_ids);dates=bars['date'][selected];sid=bars['sid'][selected];idx=np.lexsort((sid,dates))
        for k in bars.files:
            entry=ZipInfo(k+'.npy');entry.compress_type=ZIP_DEFLATED
            with dst.open(entry,'w',force_zip64=True) as f:np.lib.format.write_array(f,bars[k][selected],allow_pickle=False)
    with np.load(base/'day_index.npz') as orig:
        np.savez_compressed(s/'day_index.npz',day_ptr=np.r_[0,np.cumsum(np.bincount(dates,minlength=len(meta['calendar'])))].astype(orig['day_ptr'].dtype),day_rows=idx.astype(orig['day_rows'].dtype))
    report=read(base/'precision-report.json');report=dict(report,projection=name,parent_report_sha256=sha256(base/'precision-report.json'))
    with np.load(p.parents[1]/'pkg/data/bars.npz') as original, np.load(s/'bars.npz') as fresh:
        old_pb=original['pb_financial'][selection];old_factor=original['adj_factor'][selection]
        member=np.isin(sid,ids);new_pb=fresh['pb_financial'][member];new_factor=fresh['adj_factor'][member];traded=((fresh['volume']>0)&(fresh['close']>0))[member]
        numdays=np.array([int(d.replace('-','')) for d in meta['calendar']])
        report['coverage']={}
        for label,mask in [('all_rows',np.ones(len(new_pb),bool)),('positive_traded',traded),('backtest_traded',traded&(numdays[dates[member]]>=20120104))]:
            report['coverage'][label]=dict(denominator=int(mask.sum()),pb_before=int((mask&np.isfinite(old_pb)&(old_pb>0)).sum()),pb_after=int((mask&np.isfinite(new_pb)&(new_pb>0)).sum()),factor_before_missing=int((mask&~np.isfinite(old_factor)).sum()),factor_after_missing=int((mask&~np.isfinite(new_factor)).sum()))
    report['factor_gaps_by_code']={k:v for k,v in report['factor_gaps_by_code'].items() if k in codes}
    report['selection_codes']=len(codes);report['valuation_only_codes']=support_codes;report['valuation_only_rows']=int((~member).sum())
    report.pop('counts',None);save(s/'precision-report.json',report)
    m=read(base/'manifest.json');m['projection']={'universe':sorted(codes),'valuation_only_codes':support_codes,'parent':sha256(base/'manifest.json')};m['files_sha256'].update({n:sha256(s/n) for n in ('bars.npz','day_index.npz','precision-report.json')});m['precision']=report;save(s/'manifest.json',m);s.rename(out)
 print(name,'完成',flush=True)
