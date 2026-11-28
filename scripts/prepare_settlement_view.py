"""为最后一个行情日的 T+1 买单准备只含已公布下一开市日的独立回测视图。"""
import argparse
from datetime import date, timedelta
import fcntl
from pathlib import Path
import tempfile
import numpy as np

from build_precision_runtime import read, save
from collect_market_inputs import contracts, ROOT
from collect_release_increment import collect, credential
from enrich_research_dataset import Archive
from lqw.data_integrity import sha256


def next_open(archive, last):
    calendars={'SSE':{},'SZSE':{}}
    pages={}
    for req,rows,digest in archive.observations('trade_cal'):
        exchange=req['params']['exchange']
        if req['params']['start_date']!=(last+timedelta(days=1)).strftime('%Y%m%d'):
            raise ValueError('结算日历查询起点不连续')
        pages.setdefault(exchange,[]).append(digest)
        for row in rows:
            day=date.fromisoformat(row['cal_date'])
            flag=int(row['is_open'])
            if row['exchange']!=exchange or day in calendars[exchange] or flag not in (0,1):
                raise ValueError('结算日历分区或日期冲突')
            calendars[exchange][day]=flag
    day=last+timedelta(days=1)
    while day in calendars['SSE'] and day in calendars['SZSE']:
        if calendars['SSE'][day]!=calendars['SZSE'][day]:
            raise ValueError('两所开市安排冲突')
        if calendars['SSE'][day]:return day.isoformat(),pages
        day+=timedelta(days=1)
    raise ValueError('未取得覆盖下一开市日的两所完整日历')


def prepare(data,work):
    data=data.resolve(strict=True)
    meta=read(data/'meta.json')
    if meta.get('settlement_view'):raise ValueError('请选择原行情面板')
    last=date.fromisoformat(meta['calendar'][-1])
    parent=sha256(data/'manifest.json')
    manifest=read(data/'manifest.json')
    required={'meta.json','day_index.npz','bars.npz','corporate.json'}
    available={}
    for name,digest in manifest['files_sha256'].items():
        if Path(name).is_absolute() or '..' in Path(name).parts:raise ValueError('父清单相对路径非法')
        if (data/name).is_file():
            if sha256(data/name)!=digest:raise ValueError('父底座摘要不符 '+name)
            available[name]=digest
    if not required<=available.keys():raise ValueError('父底座缺少运行必需输入')
    with np.load(data/'bars.npz') as bars:
        ordinals=bars['date']
        if ordinals.min()<0 or ordinals.max()!=len(meta['calendar'])-1:raise ValueError('行情末日与日历不符')
        future_rows=int((ordinals>=len(meta['calendar'])).sum())
    archive=work/'calendar'/last.isoformat()
    fields=contracts(ROOT/'config/data-schemas')
    span=dict(start_date=(last+timedelta(days=1)).strftime('%Y%m%d'),end_date=(last+timedelta(days=31)).strftime('%Y%m%d'))
    requests=[('trade_cal',dict(exchange=market,**span),6000) for market in ('SSE','SZSE')]
    if not (archive/'summary.json').exists() or read(archive/'summary.json')['complete']!=2:
        if not collect(archive,fields,credential(),requests):raise ValueError('交易所结算日历未采齐')
    day,pages=next_open(Archive(archive),last)
    proof=dict(parent_manifest_sha256=parent,last_market_session=last.isoformat(),next_settlement_session=day,
               exchange_response_sha256=pages,calendar_archive=str(archive.resolve()),market_rows_on_settlement_session=future_rows,
               verified_parent_files=len(available),omitted_parent_files=len(manifest['files_sha256'])-len(available))
    out=work/'views'/parent
    if out.exists():
        existing=read(out/'manifest.json')
        if existing.get('settlement_view')!=proof:raise ValueError('结算日历来源已变化，请保留原版本并另建工作目录')
        expected_meta={**meta,'calendar':[*meta['calendar'],day],'settlement_view':proof,
                       'dataset_identity':meta['dataset_identity']+':settlement:'+day}
        if read(out/'meta.json')!=expected_meta or read(out/'settlement-calendar.json')!=proof:
            raise ValueError('视图日历或数据身份不符')
        changed={'meta.json','day_index.npz','settlement-calendar.json'}
        signed=existing['files_sha256']
        if (set(signed)!=set(manifest['files_sha256'])|{'settlement-calendar.json'} or
                any(signed[n]!=digest for n,digest in manifest['files_sha256'].items() if n not in changed)):
            raise ValueError('视图更改了其他签发摘要')
        for n in ('meta.json','day_index.npz','bars.npz','corporate.json','settlement-calendar.json'):
            if sha256(out/n)!=existing['files_sha256'][n]:raise ValueError('现有视图摘要不符 '+n)
        immutable=set(available)-{'meta.json','day_index.npz'}
        if any(existing['files_sha256'].get(n)!=available[n] or (out/n).resolve()!=(data/n).resolve() for n in immutable):
            raise ValueError('结算视图原始依赖与父面板不同')
        with np.load(out/'day_index.npz') as ix,np.load(data/'day_index.npz') as original:
            if (not np.array_equal(ix['day_rows'],original['day_rows']) or
                    not np.array_equal(ix['day_ptr'],np.append(original['day_ptr'],original['day_ptr'][-1]))):
                raise ValueError('结算视图行索引改变或未来行情不为空')
        return out
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        stage=Path(temp)/'view';stage.mkdir()
        for f in data.iterdir():
            if f.name not in ('manifest.json','meta.json','day_index.npz') and not f.name.startswith('._'):
                (stage/f.name).symlink_to(f.resolve())
        with np.load(data/'day_index.npz') as index:
            ptr,rows=index['day_ptr'],index['day_rows']
            if len(ptr)!=len(meta['calendar'])+1 or ptr[-1]!=len(rows) or len(rows)!=len(ordinals):
                raise ValueError('父面板日索引哨兵不符')
            np.savez_compressed(stage/'day_index.npz',day_ptr=np.append(ptr,ptr[-1]),day_rows=rows)
        meta['calendar'].append(day);meta['dataset_identity']+=':settlement:'+day;meta['settlement_view']=proof
        manifest.update(calendar=len(meta['calendar']),settlement_view=proof)
        save(stage/'meta.json',meta);save(stage/'settlement-calendar.json',proof)
        for n in ('meta.json','day_index.npz','settlement-calendar.json'):manifest['files_sha256'][n]=sha256(stage/n)
        save(stage/'manifest.json',manifest);stage.rename(out)
    return out


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data',required=True,type=Path)
    parser.add_argument('--work',required=True,type=Path)
    args=parser.parse_args()
    work=args.work.resolve();work.mkdir(parents=True,exist_ok=True)
    with (work/'.settlement.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        print(prepare(args.data,work))
