"""Build a read-only BSE vendor-history ledger from checksum-verified responses."""
import argparse
import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path
from enrich_research_dataset import Archive
from lqw.data import canonical

FAMILIES=('daily','adj_factor','daily_basic','stk_limit','suspend_d','dividend')
def sha(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()

def build(root):
    destination=root/'normalized'
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage=Path(tmp)/'normalized';stage.mkdir()
        database=stage/'history.sqlite'
        with sqlite3.connect(database) as db:
            db.executescript('''
              CREATE TABLE securities(code TEXT PRIMARY KEY, listing_status TEXT, listing_date TEXT, delisting_date TEXT, body_sha256 TEXT) WITHOUT ROWID;
              CREATE TABLE addresses(historical_code TEXT PRIMARY KEY, new_code TEXT, reported_list_date TEXT, body_sha256 TEXT) WITHOUT ROWID;
              CREATE TABLE observations(family TEXT,code TEXT,day TEXT,body_sha256 TEXT,row_number INTEGER,payload TEXT,
                PRIMARY KEY(family,body_sha256,row_number)) WITHOUT ROWID;
            ''')
            identity=Archive(root/'identity')
            for _,rows,digest in identity.observations('stock_basic'):
                for row in rows:
                    if row['exchange']!='BSE':raise ValueError('非北交所登记')
                    db.execute('INSERT INTO securities VALUES(?,?,?,?,?)',(row['ts_code'],row['list_status'],row['list_date'],row['delist_date'],digest))
            for _,rows,digest in identity.observations('bse_mapping'):
                db.executemany('INSERT INTO addresses VALUES(?,?,?,?)',[(r['o_code'],r['n_code'],r['list_date'],digest) for r in rows])
            hashes=dict((str(f.relative_to(root)),sha(f)) for f in (root/'identity/plan.json',root/'identity/summary.json'))
            for family in FAMILIES:
                archive=Archive(root/family)
                for request,rows,digest in archive.observations(family):
                    code=request['params']['ts_code']
                    if not code.endswith('.BJ') or any(r['ts_code']!=code for r in rows):raise ValueError('日线证券身份不符')
                    db.executemany('INSERT INTO observations VALUES(?,?,?,?,?,?)',[
                        (family,code,r.get('trade_date') or r.get('ann_date'),digest,i,canonical(r).decode())
                        for i,r in enumerate(rows)])
                for f in ('plan.json','summary.json'):hashes[family+'/'+f]=sha(root/family/f)
            db.execute('CREATE INDEX by_instrument_date ON observations(family,code,day)')
            if db.execute("SELECT code,day FROM observations WHERE family='daily' GROUP BY code,day HAVING count(*)>1 LIMIT 1").fetchone():
                raise ValueError('行情主键重复')
            db.commit()
            if db.execute('PRAGMA integrity_check').fetchall()!=[('ok',)]:raise ValueError('北交所原件索引不完整')
            report=dict(ledger_sha256=sha(database),source_plans=hashes,
                securities=dict(db.execute('SELECT listing_status,count(*) FROM securities GROUP BY listing_status')),
                old_address_links=db.execute('SELECT count(*) FROM addresses').fetchone()[0],
                observations=dict(db.execute('SELECT family,count(*) FROM observations GROUP BY family')),
                coverage=db.execute("SELECT min(day),max(day),count(DISTINCT code) FROM observations WHERE family='daily'").fetchone(),
                scope='Tushare供应商历史记录；包含挂牌和精选层等前身报价，历史市场归属与北交所执行规则仍需单独验证。')
        (stage/'manifest.json').write_bytes(canonical(report))
        if destination.exists():
            if (destination/'manifest.json').read_bytes()!=(stage/'manifest.json').read_bytes() or sha(destination/'history.sqlite')!=report['ledger_sha256']:
                raise ValueError('已保存的北交所历史索引不一致')
        else:stage.rename(destination)
    return report

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive',type=Path)
    print(json.dumps(build(parser.parse_args().archive),ensure_ascii=False))
