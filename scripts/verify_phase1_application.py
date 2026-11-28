"""Exercise real local HTTP routes and queued workers, with immutable evidence."""
import argparse
from pathlib import Path
import json
import os
import shutil
import sqlite3
import time

import httpx

from lqw.data import canonical
from lqw.historical_data import sha_file
from lqw.multiyear_provider import digest,now


def replace_json(path,value):
    path.unlink(missing_ok=True)  # Hardlinked originals must never be rewritten.
    path.write_bytes(canonical(value))


def reseal(path):
    manifest=json.loads((path/'manifest.json').read_bytes())
    manifest['files']=[{'path':p.relative_to(path).as_posix(),'bytes':p.stat().st_size,'sha256':sha_file(p)}
                       for p in sorted(path.rglob('*')) if p.is_file() and p!=path/'manifest.json']
    manifest.pop('id',None);manifest['id']=digest(canonical(manifest))
    replace_json(path/'manifest.json',manifest)


def main():
    parser=argparse.ArgumentParser()
    for arg in ('workspace','version','output'):parser.add_argument('--'+arg,type=Path,required=True)
    parser.add_argument('--input',action='append',type=Path,required=True)
    args=parser.parse_args();root=args.workspace.resolve();out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    service=json.loads((root/'.service.json').read_bytes())
    # Request a new one-use session, independently of an already open browser.
    (root/'.reopen-request').touch(mode=0o600)
    for _ in range(100):
        current=json.loads((root/'.service.json').read_bytes())
        if current['nonce']!=service['nonce']:break
        time.sleep(.1)
    else:raise ValueError('LOCAL_REOPEN_TIMEOUT')
    client=httpx.Client(base_url='http://'+current['host'],headers={'Origin':'http://'+current['host']},trust_env=False,timeout=60)
    login=client.post('/api/v1/session',json={'nonce':current['nonce']});login.raise_for_status()
    client.headers['X-CSRF-Token']=login.json()['csrf']
    result={'started_at':now(),'workspace':str(root),'transport':'real_loopback_HTTP_and_production_queued_worker',
            'cases':[],'new_strategy_returns_observed':False}

    def get(path):
        response=client.get('/api/v1'+path);response.raise_for_status();return response.json()

    def task(name,path,payload,status,code=None):
        response=client.post('/api/v1'+path,json=payload);response.raise_for_status();queued=response.json()
        deadline=time.monotonic()+600
        while True:
            current=get('/tasks/'+queued['task_id'])
            if current['status'] not in ('queued','running'):break
            if time.monotonic()>deadline:raise ValueError('TASK_TIMEOUT_'+name)
            time.sleep(.3)
        (out/(name+'.json')).write_bytes(canonical(current))
        entry={'name':name,'task_id':current['id'],'status':current['status'],
               'error_code':(current.get('error') or {}).get('code'),
               'result':current.get('result'),'record_sha256':sha_file(out/(name+'.json'))}
        result['cases'].append(entry);print(json.dumps({'case':name,'status':current['status'],'error_code':entry['error_code']}),flush=True)
        assert current['status']==status,(name,current)
        if code:assert entry['error_code']==code,(name,entry)
        return current

    try:
        initial=get('/state')
        assert initial['workspace']['historical_data_mode'] is True
        network=[]
        for path,payload in [('/connections/probe',{}),('/data/sample',{}),
            ('/data/collect',{'config':{'start_date':'2024-01-02','end_date':'2024-01-02'}}),
            ('/credentials/tushare',{'token':'unused-placeholder'})]:
            response=client.post('/api/v1'+path,json=payload)
            assert response.status_code==409 and response.json()['error']['code']=='historical_network_requires_update'
            network.append({'route':path,'http_status':response.status_code,'error':response.json()['error']})
        (out/'legacy-network-routes.json').write_bytes(canonical(network))
        imported=task('import-version','/data/historical-versions',{'path':str(args.version.resolve())},'succeeded')
        identity=imported['result']['id'];state=get('/state')
        document=next(item for item in state['historical_data'] if item['id']==identity)
        metadata=document['manifest']['metadata'];end=metadata['data_end']
        assert metadata['raw_original_provider_codes']>=5920 and metadata['full_historical_universe_certified'] is False
        searches={}
        for code in ('300001','000787'):
            records=get('/data/historical-versions/'+identity+'/securities?query='+code)['records']
            assert records;searches[code]=records
            sid=records[0]['security_id']
            task('inspect-'+code,'/data/historical-versions/'+identity+'/assess',
                 {'security_ids':[sid],'start':'2010-11-01','end':end,'purpose':'data_inspection'},'succeeded')
            blocked=task('account-'+code,'/data/historical-versions/'+identity+'/assess',
                 {'security_ids':[sid],'start':'2010-11-01','end':end,'purpose':'account'},'blocked')
            assert blocked['result']['account_qualified'] is False
        database=args.version/document['manifest']['database']['path']
        with sqlite3.connect(database.resolve().as_uri()+'?mode=ro',uri=True) as db:
            scopes=[json.loads(row[0]) for row in db.execute('SELECT payload FROM securities')]
        bse=next(row for row in scopes if row['venue']=='BSE' and row['conservative_collection_interval']['start'])
        checked=task('inspect-unknown-calendar','/data/historical-versions/'+identity+'/assess',
             {'security_ids':[bse['security_id']],'start':'2012-01-01','end':end,'purpose':'data_inspection'},'succeeded')
        report=get('/data/historical-assessments/'+checked['result']['id'])
        assert any(f['metrics']['expected_sessions'] is None for f in report['fact_records'])
        (out/'unknown-calendar-report.json').write_bytes(canonical(report))
        (out/'retained-searches.json').write_bytes(canonical(searches))
        for index,path in enumerate(args.input):
            imported=task('full-input-'+str(index),'/data/daily-research',{'path':str(path.resolve())},'blocked')
            assert imported['result']['account_qualified'] is False
            assert imported['result']['blocker']['code']=='historical_data_hard_blockers'
            manifest=json.loads((path/'manifest.json').read_bytes())
            stored=root/'daily-inputs'/manifest['id']
            for member in manifest['files']:
                assert sha_file(stored/member['path'])==member['sha256']
            result['cases'][-1]['every_declared_original_retained']=True
        source=args.input[0].resolve()
        original_manifest=json.loads((source/'manifest.json').read_bytes())
        original_hashes={item['path']:item['sha256'] for item in original_manifest['files']}
        for name,expected in [('removed-admission','historical_admission_required'),
                              ('forged-qualification','historical_admission_replay'),
                              ('wrong-query-code','historical_admission_address'),
                              ('shortened-listing','historical_admission_interval')]:
            temporary=out/('.input-'+name)
            shutil.copytree(source,temporary,copy_function=os.link)
            try:
                plan_path=temporary/'plan.json';plan=json.loads(plan_path.read_bytes())
                if name=='removed-admission':
                    plan.pop('historical_data_contract');replace_json(plan_path,plan)
                elif name=='forged-qualification':
                    path=temporary/'historical-data.json';qualification=json.loads(path.read_bytes())
                    qualification['account_qualified']=True;qualification['data_input_ready']=True
                    replace_json(path,qualification)
                    plan['historical_data_contract']['qualification_sha256']=sha_file(path);replace_json(plan_path,plan)
                else:
                    path=temporary/'identities.json';identities=json.loads(path.read_bytes())
                    if name=='wrong-query-code':identities[0]['vendor_code']='600000.SH'
                    else:identities[0]['list_date']='2012-01-01'
                    replace_json(path,identities)
                reseal(temporary)
                evidence=out/name;evidence.mkdir()
                for name2 in ('manifest.json','plan.json','identities.json','historical-data.json'):
                    shutil.copy2(temporary/name2,evidence/name2)
                task(name,'/data/daily-research',{'path':str(temporary)},'blocked',expected)
            finally:shutil.rmtree(temporary)
        assert all(sha_file(source/path)==value for path,value in original_hashes.items())
        final=get('/state')
        assert not final['snapshots'] and not final['runs']
        assert len(final['historical_compilations'])==len(args.input)
        result.update(status='passed',finished_at=now(),data_version_id=document['version_id'],
            original_candidate_inputs_unchanged=True,published_new_snapshots=0,published_new_runs=0,
            retained_scope_count=metadata['raw_original_provider_codes'],account_qualification_granted=False)
    except BaseException as exc:
        result.update(status='failed',finished_at=now(),error=type(exc).__name__,message=str(exc));raise
    finally:
        (out/'summary.json').write_bytes(canonical(result));client.close()


if __name__=='__main__':main()
