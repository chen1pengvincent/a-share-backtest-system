"""Build a deterministic, indexed Tushare increment from verified original pages."""
import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from collections import Counter

from enrich_research_dataset import Archive, request_id
from lqw.data import canonical


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream,'sha256').hexdigest()


def visible_in_window(row,window):
    dates=[row.get('ann_date')]
    if 'f_ann_date' in row:
        dates.append(row.get('f_ann_date'))
    if any(not isinstance(d,str) or len(d)!=8 or not d.isdigit() or d<row['end_date'] for d in dates):
        return False
    return window['start_date']<=max(dates)<=window['end_date']

def insert_pages(db, archive, section):
    counts=Counter()
    window_path=archive.root/'visible-window.json'
    window=json.loads(window_path.read_bytes()) if section=='financial' and window_path.is_file() else None
    for family in sorted({p['api'] for p in archive.plan}):
        for request,rows,checksum in archive.observations(family):
            rid=request_id(request)
            params=request['params']
            db.execute('INSERT OR IGNORE INTO requests VALUES(?,?,?,?)',
                       (rid,section,family,canonical(params).decode()))
            db.execute('INSERT OR IGNORE INTO pages VALUES(?,?,?)',(rid,checksum,len(rows)))
            batch=[]
            for idx,row in enumerate(rows):
                code=row.get('ts_code') or row.get('exchange')
                day=row.get('trade_date') or row.get('cal_date') or row.get('ann_date') or row.get('list_date')
                if 'trade_date' in params and row.get('trade_date')!=params['trade_date']:
                    raise ValueError('供应商返回其他交易日 '+rid)
                if family in ('income_vip','balancesheet_vip','fina_indicator_vip'):
                    if row.get('end_date')!=params['period']:
                        raise ValueError('披露日期或财报期末不符合归档请求 '+rid)
                    if 'report_type' in params and str(row.get('report_type'))!=params['report_type']:
                        raise ValueError('财报类型不符合归档请求 '+rid)
                    if window:
                        if not visible_in_window(row,window):continue
                    elif not params['start_date']<=row['ann_date']<=params['end_date']:
                        raise ValueError('公告日不符合归档请求 '+rid)
                if family=='dividend' and any(row.get(k)!=v for k,v in params.items()):
                    raise ValueError('公司行为日期不符合归档请求 '+rid)
                if not code:
                    raise ValueError('供应商证券地址缺失 '+rid)
                batch.append((family,code,day,checksum,idx,canonical(row).decode()))
            db.executemany('INSERT OR IGNORE INTO observations VALUES(?,?,?,?,?,?)',batch)
            counts[family]+=len(batch)
    return counts


def build(root):
    out=root/('normalized-with-continuity' if (root/'continuity'/'summary.json').exists() else 'normalized')
    if (root/'return-indexes/summary.json').is_file():out=root/'normalized-complete'
    if (root/'factor-overlap/summary.json').is_file():out=root/'normalized-factor-overlap'
    if (root/'factor-overlap-halts/summary.json').is_file():out=root/'normalized-factor-halts'
    root_digest=hashlib.sha256()
    archives=[]
    for section in ('calendar','market','financial','continuity','return-indexes','factor-overlap','factor-overlap-halts'):
        if section not in ('calendar','market','financial') and not (root/section/'summary.json').is_file(): continue
        a=Archive(root/section)
        if len(a.plan)!=len(a.results) or not all(v['complete'] for v in a.results.values()):
            raise ValueError('原件尚未收齐 '+section)
        archives.append((section,a))
        for name in ('plan.json','summary.json'):
            root_digest.update(bytes.fromhex(sha(a.root/name)))
        if (a.root/'visible-window.json').is_file():
            root_digest.update(bytes.fromhex(sha(a.root/'visible-window.json')))
            a.used.add(Path('visible-window.json'))
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage=Path(tmp)/'normalized';stage.mkdir()
        database=stage/'observations.sqlite'
        counts={}
        with sqlite3.connect(database) as db:
            db.executescript('''
                PRAGMA page_size=8192;
                PRAGMA journal_mode=DELETE;
                CREATE TABLE requests(id TEXT PRIMARY KEY, section TEXT, api TEXT, params TEXT) WITHOUT ROWID;
                CREATE TABLE pages(request_id TEXT, body_sha256 TEXT, rows INTEGER,
                    PRIMARY KEY(request_id,body_sha256)) WITHOUT ROWID;
                CREATE TABLE observations(api TEXT, code TEXT, day TEXT, body_sha256 TEXT, row_index INTEGER,
                    payload TEXT, PRIMARY KEY(api,body_sha256,row_index)) WITHOUT ROWID;
            ''')
            for section,a in archives:
                counts[section] = dict(insert_pages(db,a,section))
            db.execute('CREATE INDEX observations_day ON observations(api,day,code)')
            db.execute('CREATE INDEX observations_code ON observations(api,code,day)')
            db.commit()
            if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:
                raise ValueError('增量事实库完整性校验失败')
            unique=dict(db.execute('SELECT api,count(*) FROM observations GROUP BY api'))
            requests=db.execute('SELECT count(*) FROM requests').fetchone()[0]
        sources={}
        for _,a in archives:
            for file in sorted(a.used):
                original=a.root/file
                sources[str(original.relative_to(root))]=sha(original)
        (stage/'archive-sha256.json').write_bytes(canonical(sources))
        if out.name=='normalized': counts={k:v for families in counts.values() for k,v in families.items()}
        manifest={'schema':'tushare-immutable-increment-v1','snapshot_identity':root_digest.hexdigest(),
                  'requests':requests,'observed_rows_in_responses':counts,'physical_rows':unique,
                  'archive_files':len(sources),'files':{name:sha(stage/name) for name in ('observations.sqlite','archive-sha256.json')}}
        (stage/'manifest.json').write_bytes(canonical(manifest))
        if out.exists():
            if (out/'manifest.json').read_bytes()!=(stage/'manifest.json').read_bytes() or any(
                    sha(out/name)!=digest for name,digest in manifest['files'].items()):
                raise ValueError('现有增量和此次原件重建不同，应输出独立版本')
        else:
            os.rename(stage,out)
    return manifest


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('archive',type=Path)
    print(json.dumps(build(p.parse_args().archive),ensure_ascii=False))
