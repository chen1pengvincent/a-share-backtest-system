"""Collect historical minutes at the account limit, retaining independently verified bodies."""
import argparse
import gzip
import hashlib
import json
import time
from pathlib import Path

import numpy as np
from collect_release_increment import collect, credential, save
from enrich_research_dataset import Archive
from lqw.opening_prints import historical_address, load_recorded_openings, no_opening_print


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('base','out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--seed', type=Path, action='append', default=[])
    args = parser.parse_args()
    out = args.out
    originals = out/'opening-originals'
    originals.mkdir(exist_ok=True, parents=True)
    meta = json.loads((args.base/'meta.json').read_bytes())
    with np.load(args.base/'bars.npz') as bars:
        calendar = np.array(meta['calendar'])
        date, sid = bars['date'], bars['sid']
        selected = np.flatnonzero((bars['opening_blocked'] < 0) & (bars['volume'] > 0) & (calendar[date] >= '2012-01-04'))
        targets = []
        for row in selected:
            day, security = calendar[date[row]].item(),meta['securities'][sid[row]]
            targets.append((day, security['code'], historical_address(security,day)))
    known = {}
    for archive in args.seed:
        for request, rows, digest in Archive(archive).observations('stk_mins'):
            params = request['params']
            known[params['start_date'][:10], params['ts_code']] = (archive, rows, digest)
    targets.sort(key=lambda item: ((item[0],item[2]) not in known,item))
    token=credential()
    fields={'stk_mins':'ts_code,trade_time,open,close,high,low,vol,amount'}
    reports=[]; index=[]; last_request=0
    for day, code, address in targets:
        key = day, address
        if key not in known:
            location=out/'requests'/(day+'_'+address)
            summary=location/'summary.json'
            if not summary.is_file() or json.loads(summary.read_bytes())['complete']!=1:
                time.sleep(max(0,last_request+62-time.monotonic()))
                last_request=time.monotonic()
                params=dict(ts_code=address,freq='1min',start_date=day+' 09:00:00',end_date=day+' 15:00:00')
                if not collect(location,fields,token,[('stk_mins',params,8000)]):
                    reports.append(dict(date=day,code=code,address=address,status='provider_incomplete'))
                    save(out/'opening-print-review.json',reports)
                    latest = max((location/'raw').glob('*.gz'),key=lambda f:f.stat().st_mtime_ns)
                    rejection=json.loads(gzip.decompress(latest.read_bytes()))
                    if rejection.get('code')==40203:
                        print(rejection.get('msg'),flush=True)
                        return 2
                    continue
            _, rows, digest = next(Archive(location).observations('stk_mins'))
        else:
            location,rows,digest=known[key]
        accepted=no_opening_print(rows,day,address)
        reports.append(dict(date=day,code=code,historical_address=address,body_sha256=digest,rows=len(rows),observed_no_opening_print=accepted))
        if accepted:
            blob=gzip.decompress((location/'raw'/(digest+'.json.gz')).read_bytes())
            if hashlib.sha256(blob).hexdigest()!=digest: raise ValueError('原始分钟凭证校验失败')
            (originals/(digest+'.json')).write_bytes(blob)
            index.append(dict(date=day,code=code,historical_address=address,body_sha256=digest))
            save(out/'verified-no-prints.json',index)
            load_recorded_openings(out/'verified-no-prints.json',meta['securities'])
        save(out/'opening-print-review.json',reports)
    print(len(reports),len(index),flush=True)


if __name__=='__main__': raise SystemExit(main())
