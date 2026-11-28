"""Synthetic complete input bundles for compiler regression; no market claims."""
import json
from lqw.data import API_FIELDS, canonical
from lqw.multiyear_provider import PROGRAMME, digest
from lqw.multiyear_inputs import MARKET_PARTITION_POLICY, VERSION
SID = 'SYNTHETIC_SCOPE_ALPHA'
CODE = '000001.SZ'
OTHER = '600000.SH'
DAYS = ['2020-01-06', '2020-01-07', '2020-01-08', '2020-01-09', '2020-01-10']
LIMITS = {'daily':6000, 'adj_factor':6000, 'stk_limit':5800, 'stock_st':1000, 'suspend_d':5000}


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical(value))

def receipt(root, api, params, rows, *, limit=1000, market=False, more=False):
    fields = API_FIELDS[api].split(',')
    # Convert through wire shape so omitted fields become explicit nulls.
    wire = {'code':0, 'data':{'fields':fields, 'items':[[r.get(f) for f in fields] for r in rows]}}
    if more: wire['data']['has_more'] = True
    raw = canonical(wire); sha = digest(raw)
    body = 'bodies/' + sha + '.bin'
    (root/'primary'/body).parent.mkdir(parents=True, exist_ok=True)
    (root/'primary'/body).write_bytes(raw)
    call = {'api':api, 'params':params, 'limit':limit, 'fields':API_FIELDS[api], 'provider':'tushare', 'programme_sha256':PROGRAMME}
    typed = [dict(zip(fields, values)) for values in wire['data']['items']]
    status = 'accepted' if rows else 'accepted_empty'
    value = {'call':call, 'status':status, 'finished_at':'2026-10-11T00:00:00+00:00',
             'body_path':body, 'body_sha256':sha, 'body_size':len(raw),
             'result':{'accepted':True, 'rows':typed, 'row_count':len(rows), 'response_sha256':sha,
                       'at_limit':len(rows)>=limit or more, 'status':status,
                       'request':{'api_name':api, 'params':params, 'limit':limit, 'fields':fields}}}
    value['id']=digest(canonical(value))
    path='primary/'+digest(canonical(call))+'.json';put(root/path,value)
    item={'path':path,'body_root':'primary'}
    if market:item['row_selection']='registered_provider_codes'
    return item

def seal(root, manifest):
    manifest = {k:v for k,v in manifest.items() if k not in ('id','files')}
    manifest['files'] = [{'path':str(p.relative_to(root)), 'bytes':p.stat().st_size,'sha256':digest(p.read_bytes())}
                         for p in sorted(root.rglob('*')) if p.is_file() and p.name!='manifest.json']
    manifest['id']=digest(canonical(manifest));put(root/'manifest.json',manifest)
    return manifest

def build(root, *, transfer=False, new_initial=0):
    root.mkdir(parents=True,exist_ok=True)
    plan={'schema_version':'lqw-multiyear-research-plan-v1','id':'offline-synthetic-compiler-shape-only',
      'dates':{'raw_start':DAYS[0],'raw_end':DAYS[-1],'evaluation_start':DAYS[1],'evaluation_end':DAYS[-1],'max_lookback':2},
      'selection':{'security_ids':[SID],'vendor_codes':[CODE],'no_substitution':True,'scope_kind':'synthetic_registered_case'},
      'account':{'initial_cash':'1000000','commission_rate':'0.0003','minimum_commission':'5','slippage_bps':'0',
                 'max_participation':'0.01','corporate_action_policy':{'rights_issue':'decline'}},
      'initial_state':{'cash':'1000000','positions':{},'receivables':{},'pending_orders':[]},
      'strategy':{'kind':'buy_hold','weights':{SID:'0.95'},'priority':[SID],'price_basis':'raw'},
      'benchmarks':[{'code':'000300.SH','normalization':'preceding_last_trading_close','base_date':DAYS[0]}],
      'execution_assumptions':{'fixture':'synthetic_only_no_live_qualification_or_returns'},
      'signal_contract':{'decision_time':'21:30'},
      'cross_source_precision':{'ohlc_abs_cny':'0.005','index_close_abs_points':'0.005','shares_abs':'100',
                                'amount_abs_cny':'10','cash_dividend_per_share_abs':'0.00000001'},
      'market_partition_policy':MARKET_PARTITION_POLICY,'market_rule_contract':'dated-normal-price-limit-v1'}
    put(root/'plan.json',plan)
    sec={'security_id':SID,'vendor_code':CODE,'name':'合成甲','exchange':'SZSE','board':'SZ_MAIN',
         'list_date':DAYS[0],'delist_date':None,'interval_status':'reviewed','source_refs':['synthetic_rule']}
    if transfer:
        sec.update(exchange='SSE',board='SH_MAIN',listing_intervals=[
            {'start':DAYS[0],'end':DAYS[2],'exchange':'SZSE','board':'SZ_MAIN'},
            {'start':DAYS[3],'end':None,'exchange':'SSE','board':'SH_MAIN'}])
    put(root/'identities.json',[sec])
    rules=[]
    for board,rate,initial in [('SZ_MAIN','0.1',0),('SH_MAIN','0.2',new_initial)]:
        rules.append({'id':'synthetic-'+board,'board':board,'state':'normal','effective_from':DAYS[0],
            'effective_to':DAYS[-1],'buy_min':100,'buy_step':100,'sell_step':100,'sell_odd_lot':True,
            'stamp_tax_sell':'0','transfer_fee':'0','t_plus':1,'price_tick':'0.01',
            'source':'Explicitly synthetic fixture, not a real exchange rule','source_refs':['synthetic_rule'],
            'price_limit_contract':'dated-normal-price-limit-v1','normal_price_limit_rate':rate,
            'initial_unrestricted_sessions':initial})
    put(root/'rules.json',rules)
    (root/'proof.txt').write_text('Synthetic fixture only; no claim of real trading rules.\n')
    manifest={'schema_version':VERSION,'plan_file':'plan.json','identities_file':'identities.json','rules_file':'rules.json',
              'primary':[],'secondary':[],'legacy_primary':[],
              'proofs':[{'id':'synthetic_rule','path':'proof.txt','sha256':digest((root/'proof.txt').read_bytes()),
                         'url':'https://example.invalid/offline-synthetic-rule','meaning':'Only a synthetic contract fixture'}]}
    add=manifest['primary'].append
    for exchange in ('SSE','SZSE'):
        add(receipt(root,'trade_cal',{'exchange':exchange,'start_date':DAYS[0].replace('-',''),'end_date':DAYS[-1].replace('-','')},
           [{'exchange':exchange,'cal_date':d.replace('-',''),'is_open':1,'pretrade_date':DAYS[max(i-1,0)].replace('-','')} for i,d in enumerate(DAYS)],limit=6000))
    add(receipt(root,'stock_basic',{'ts_code':CODE},[{'ts_code':CODE,'symbol':CODE[:6],'name':'合成甲','exchange':sec['exchange'],
        'market':'主板','list_status':'L','list_date':DAYS[0].replace('-',''),'delist_date':None}],limit=6000))
    add(receipt(root,'namechange',{'ts_code':CODE},[{'ts_code':CODE,'name':'合成甲','start_date':DAYS[0].replace('-',''),
        'end_date':None,'ann_date':DAYS[0].replace('-',''),'change_reason':'合成'}]))
    add(receipt(root,'dividend',{'ts_code':CODE},[]))
    add(receipt(root,'index_daily',{'ts_code':'000300.SH','start_date':DAYS[0].replace('-',''),'end_date':DAYS[-1].replace('-','')},
        [{'ts_code':'000300.SH','trade_date':d.replace('-',''),'close':1000} for d in DAYS],limit=6000))
    for i,d in enumerate(DAYS):
        active=not transfer or i!=2
        code_rows=[CODE,OTHER] if active else [OTHER]
        daily=[{'ts_code':c,'trade_date':d.replace('-',''),'open':10,'high':10,'low':10,'close':10,
                'pre_close':10,'vol':100,'amount':100} for c in code_rows]
        factor=[{'ts_code':c,'trade_date':d.replace('-',''),'adj_factor':1} for c in code_rows]
        rate20=transfer and i>=3
        limits=[{'ts_code':c,'trade_date':d.replace('-',''),'pre_close':10,'up_limit':12 if c==CODE and rate20 else 11,
                 'down_limit':8 if c==CODE and rate20 else 9} for c in code_rows]
        for api,rows in [('daily',daily),('adj_factor',factor),('stk_limit',limits),('stock_st',[])]:
            add(receipt(root,api,{'trade_date':d.replace('-','')},rows,limit=LIMITS[api],market=True))
    add(receipt(root,'suspend_d',{'start_date':DAYS[0].replace('-',''),'end_date':DAYS[-1].replace('-','')},[],limit=5000,market=True))
    seal(root,manifest)
    return root

def change_doc(root,name,callback):
    doc=json.loads((root/name).read_bytes());callback(doc);put(root/name,doc)
    seal(root,json.loads((root/'manifest.json').read_bytes()))
