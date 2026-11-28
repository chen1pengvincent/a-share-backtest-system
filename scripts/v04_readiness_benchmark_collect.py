"""Bounded missing benchmark originals in the existing shared programme ledger."""
from pathlib import Path
import hashlib
import json
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw import multiyear_provider as provider
from lqw.data import API_FIELDS
from lqw.security import Keychain
from lqw.store import Store

OUT=ROOT/'evidence/v04-readiness/benchmark-supplement-originals-v1'
CATALOG_FIELDS='ts_code,name,fullname,market,publisher,category,base_date,list_date'


def fetch(request,fields):
    OUT.mkdir(parents=True,exist_ok=True)
    plan_path=OUT/(provider.digest(provider.canonical(request))+'.request-plan.json')
    plan={'request':request,'fields':fields,'ledger':str(provider.ledger_root()/'budget.sqlite3'),
        'request_caps_unchanged':True,'source':'https://tushare.pro/document/2?doc_id='+('94' if request['api']=='index_basic' else '95')}
    if plan_path.exists():
        if json.loads(plan_path.read_text())!=plan:raise ValueError('benchmark request plan changed')
    else:
        with plan_path.open('x') as stream:stream.write(provider.canonical(plan).decode())
    credentials=Keychain(Store(ROOT/'workspaces/v04-delivery-20261023'))
    receipt=provider.request_tushare(credentials.get,request,OUT,fields={request['api']:fields})
    response=receipt.get('result',{})
    receipt_path=OUT/(provider.digest(provider.canonical(receipt['call']))+'.json')
    body=OUT/receipt['body_path']
    if hashlib.sha256(body.read_bytes()).hexdigest()!=receipt['body_sha256']:raise ValueError('benchmark original hash')
    wire=json.loads(body.read_bytes())
    wire_data=wire.get('data',{})
    entry={'id':receipt['id'],'api':request['api'],'params':request['params'],
        'body_path':str(body),'body_sha256':receipt['body_sha256'],
        'receipt_path':str(receipt_path),'receipt_sha256':hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
        'captured_at':receipt['finished_at'],'row_count':len(response.get('rows',[])),
        'accepted':response.get('accepted',False),'at_limit':response.get('at_limit',False),'wire_has_more':wire_data.get('has_more',False),
        'selected_for_availability':False,'availability_disposition':'latest_benchmark_history_not_historical_signal_visibility'}
    index=OUT/'source-index.json';sources=json.loads(index.read_text()) if index.exists() else []
    if not any(row['id']==entry['id'] for row in sources):sources.append(entry)
    provider.atomic(index,provider.canonical(sources))
    print(json.dumps({'api':request['api'],'params':request['params'],'rows':entry['row_count'],
        'accepted':entry['accepted'],'at_limit':entry['at_limit'],'body_sha256':entry['body_sha256']},ensure_ascii=False),flush=True)
    if not entry['accepted'] or entry['at_limit'] or entry['wire_has_more']:raise ValueError('benchmark response not complete')
    return entry


if __name__=='__main__':
    if sys.argv[1:] == ['catalog']:
        fetch({'api':'index_basic','params':{'market':'CSI'},'limit':8000},CATALOG_FIELDS)
    elif len(sys.argv)==3 and sys.argv[1]=='series':
        reviewed=OUT/'approved-identities.json'
        ids=json.loads(reviewed.read_text())
        code=sys.argv[2]
        if code not in ids['missing_series_codes']:raise ValueError('code not in verified missing benchmark identities')
        fetch({'api':'index_daily','params':{'ts_code':code,'start_date':'20101101','end_date':'20261009'},'limit':6000},API_FIELDS['index_daily'])
    else:raise ValueError('use catalog or series <verified code>')
