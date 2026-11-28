"""Freeze a registered full-interval Phase 1 input; do not grant account approval."""
import argparse
from copy import deepcopy
from pathlib import Path
import json
import shutil
import sqlite3

from lqw.data import canonical
from lqw.historical_data import CONTRACT,assess,check_version,read_ref,sha_file
from lqw.multiyear_inputs import VERSION,check_bundle
from lqw.multiyear_provider import digest,now
from scripts import delivery_resources as resources


def build(version_path,purpose_path,code,output):
    version=check_version(version_path)
    registration=json.loads(purpose_path.read_bytes())
    purpose=next(p for p in registration['purposes'] if p['provider_code']==code)
    sid=purpose['security_id'];end=version['metadata']['data_end']
    if (registration['raw_start']!='2010-11-01' or registration['evaluation_start']!='2012-01-01'
        or registration['new_strategy_returns_observed'] is not False):raise ValueError('PURPOSE_REGISTRATION_CHANGED')
    qualification=assess(version_path,[sid],registration['raw_start'],end)
    records=qualification['retained_scope']
    if len(records)!=1 or records[0]['provider_code']!=code:raise ValueError('PHASE1_PURPOSE_REQUIRES_EXPLICIT_MULTI_ADDRESS_ASSEMBLY')
    scope=records[0]
    with sqlite3.connect((version_path/version['database']['path']).as_uri()+'?mode=ro',uri=True) as db:
        sources=[json.loads(row[0]) for row in db.execute('SELECT payload FROM sources')]
    seed=resources.EVIDENCE/'frozen-inputs-pingan-v2'
    seed_manifest=json.loads((seed/'manifest.json').read_bytes())
    plan=deepcopy(json.loads((seed/seed_manifest['plan_file']).read_bytes()))
    plan.update(id='phase1-full-interval-'+code.replace('.','-'),frozen_at=now(),
        question=purpose['purpose'],parent_plan_sha256=sha_file(seed/seed_manifest['plan_file']),
        phase1_input_boundary='Full requested interval with every available declared source. Missing data and unassembled account rules remain blockers; no strategy return is calculated.',
        pre_freeze_observation={'registration_sha256':sha_file(purpose_path),'new_strategy_returns_observed':False})
    plan['selection'].update(security_ids=[sid],vendor_codes=[code],current_label=scope['original_provider_record']['name'],
        rule='预先登记的此前阻断用途；保留完整日期与身份，不因缺失或结果删减。')
    plan['selection'].pop('selection_source_candidates',None)
    plan['strategy'].update(priority=[sid],weights={sid:'0.95'})
    plan['dates'].update(raw_end=end,evaluation_end=end)
    plan['historical_data_contract']={'schema_version':CONTRACT,'data_version_id':version['id'],
        'qualification_sha256':digest(canonical(qualification))}
    identities=[{'security_id':sid,'vendor_code':code,'name':scope['original_provider_record']['name'],
        'list_date':scope['venue_listing_interval']['start'],'delist_date':scope['venue_listing_interval']['end'],
        'exchange':scope['venue'],'board':'CHINEXT' if code.startswith('300') else 'SZ_MAIN',
        'interval_status':'candidate_pending_full_identity_verification',
        'identity_basis':'Retained source-backed collection interval; not a grant of account membership.',
        'source_refs':[scope['original_master_receipt_id']]}]
    chosen=[]
    for source in sources:
        if not source.get('selected_for_availability'):continue
        params=source['params'];api=source['api']
        if (params.get('ts_code')==code and api in {'daily','adj_factor','stk_limit','stock_st','suspend_d','namechange','dividend'}
            or source['id']==scope['original_master_receipt_id']
            or api in {'trade_cal','index_daily'} and 'observation_version' not in source):
            # Keep only the full-current-interval declared price query, not a
            # separate pre-listing investigation outside this package's range.
            if api=='daily' and params.get('end_date','99991231')<'20101101':continue
            chosen.append(source)
    primary=[];source_mapping=[]
    def copy(path,target):
        target=output/target;target.parent.mkdir(parents=True,exist_ok=True)
        if not target.exists():shutil.copy2(path,target)
        elif sha_file(target)!=sha_file(path):raise ValueError('COPY_COLLISION')
    for source in chosen:
        source_root=Path(source['source_root']);path=read_ref(source_root,source['receipt'])
        value=json.loads(path.read_bytes());relative='primary/'+source['id']+'.json'
        copy(path,relative);copy(path.parent/value['body_path'],'primary/'+value['body_path'])
        primary.append({'path':relative,'body_root':'primary'})
        source_mapping.append({'receipt_id':source['id'],'original_path':str(path),'sha256':sha_file(path)})
    # Available broad calendar/benchmark secondary originals are included.
    secondary=[]
    for item in seed_manifest['secondary']:
        if item['purpose'] not in {'calendar','benchmark'}:continue
        copy(seed/item['path'],item['path'])
        value=json.loads((seed/item['path']).read_bytes())
        for reference in value['http_receipts']:
            receipt=seed/item['body_root']/reference['receipt']
            copy(receipt,item['body_root']+'/'+reference['receipt'])
            wire=json.loads(receipt.read_bytes())
            copy(seed/item['body_root']/wire['body_path'],item['body_root']+'/'+wire['body_path'])
        secondary.append(item)
    # Preserve available official originals without turning them into newly
    # certified per-security rules. Phase 2 must assemble the applicable rules.
    proofs=[]
    for proof in seed_manifest['proofs']:
        copy(seed/proof['path'],proof['path']);proofs.append(proof)
    copy(version_path/'manifest.json','historical-data-version/manifest.json')
    copy(version_path/version['database']['path'],'historical-data-version/'+version['database']['path'])
    copy(purpose_path,'purpose-registration.json')
    values={'plan.json':plan,'identities.json':identities,'historical-data.json':qualification,'rules.json':[],
        'assembly.json':{'created_at':now(),'purpose':purpose,'source_mapping':source_mapping,
            'known_missing_or_unaccepted':['full_security_identity_acceptance','per_security_dated_account_rule_assembly'],
            'data_input_ready':False,'account_qualified':False,'strategy_returns_calculated':False}}
    for name,value in values.items():(output/name).write_bytes(canonical(value))
    manifest={'schema_version':VERSION,'plan_file':'plan.json','identities_file':'identities.json','rules_file':'rules.json',
        'historical_data_file':'historical-data.json','primary':primary,'secondary':secondary,'proofs':proofs,
        'files':[{'path':p.relative_to(output).as_posix(),'bytes':p.stat().st_size,'sha256':sha_file(p)}
                 for p in sorted(output.rglob('*')) if p.is_file()]}
    manifest['id']=digest(canonical(manifest));(output/'manifest.json').write_bytes(canonical(manifest))
    check_bundle(output)
    return {'manifest_id':manifest['id'],'selected_identity':sid,'raw_start':plan['dates']['raw_start'],'raw_end':end,
        'primary_originals_replayed':len(primary),'secondary_originals_replayed':len(secondary),
        'account_qualified':False,'full_declared_interval_retained':True}


def main():
    parser=argparse.ArgumentParser()
    for key in ('version','purposes','output'):parser.add_argument('--'+key,type=Path,required=True)
    parser.add_argument('--code',required=True);parser.add_argument('--stage-name',required=True)
    args=parser.parse_args();output=args.output.resolve()
    if output.exists() and any(output.iterdir()):raise ValueError('USE_NEW_INPUT_DIRECTORY_EXISTING_CONTENT_PRESERVED')
    output.mkdir(parents=True,exist_ok=True)
    if not args.stage_name.replace('-','').isalnum():raise ValueError('INVALID_STAGE_NAME')
    bound=1024**3
    stage,plan=resources.reserve('phase1_full_interval_input',[output],bound,bound,
        {'normalised_and_results':bound,'temporary':bound,'backup':0},{'code':args.code,'version':str(args.version)},
        resources.EVIDENCE/(args.stage_name+'-storage-preflight.json'),
        registration_path=resources.EVIDENCE/'resource-storage-registration-v3.json')
    try:
        result=build(args.version.resolve(),args.purposes.resolve(),args.code,output)
    except BaseException as exc:
        resources.finish(stage,plan,{'status':'failed','error':type(exc).__name__,'message':str(exc)},
            resources.EVIDENCE/(args.stage_name+'-storage-completion.json'));raise
    resources.finish(stage,plan,result,resources.EVIDENCE/(args.stage_name+'-storage-completion.json'))
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':main()
