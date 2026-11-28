"""Run inside the authorized JQ research Notebook using documented APIs only."""
import hashlib
import json
import os
import time
import zipfile
# create_backtest/get_backtest are injected research Notebook globals, not jqdata exports.
from builtins import any, all, sum, min, max

STATE_FILE='external_ten_state_20261114.json'
PAYLOAD_FILE='external_ten_payload_20261114.json'


def write_state(state):
    with open(STATE_FILE+'.tmp','w') as handle:
        json.dump(state,handle,ensure_ascii=False,indent=2)
    os.replace(STATE_FILE+'.tmp',STATE_FILE)


def run_group(group='smokes', max_concurrent=2):
    payload=json.load(open(PAYLOAD_FILE))
    if payload.get('use_credit') is not False:
        raise ValueError('This run does not authorize credit consumption')
    state=json.load(open(STATE_FILE)) if os.path.exists(STATE_FILE) else {'schema_version':'expanded-batch-state-v1','runs':{}}
    state['matrix_sha256']=payload['matrix_sha256']
    cases=payload[group]
    while True:
        active=[]
        for case in cases:
            run=state['runs'].get(case['id'])
            if run and run.get('backtest_id') and run.get('status') not in ('done','failed','canceled','deleted'):
                try:
                    run['status']=get_backtest(run['backtest_id']).get_status()
                    run.pop('poll_error',None)
                except Exception as error:
                    run['poll_error']=str(error)
                if run.get('status') in ('done','failed','canceled','deleted'):
                    print('FINISHED',case['id'],run['status'],run['backtest_id'],flush=True)
                else:
                    active.append(case['id'])
        for case in cases:
            if case['id'] in state['runs'] or len(active)>=max_concurrent:
                continue
            assert hashlib.sha256(case['source'].encode()).hexdigest()==case['source_sha256']
            try:
                bt=create_backtest(algorithm_id=payload['algorithm_id'],code=case['source'],
                    start_date=case['start'],end_date=case['end'],frequency='day',
                    initial_cash=case['initial_cash'],name='XVAL '+case['id'],python_version=3,use_credit=False)
            except Exception as error:
                state['submission_error']={'case_id':case['id'],'error':str(error),'at':time.time()}
                write_state(state)
                print('SUBMISSION_STOP',state['submission_error'],flush=True)
                return state
            state['runs'][case['id']]={k:case[k] for k in ('source_sha256','source_build_sha256','run_token','output_prefix')}
            state['runs'][case['id']].update(backtest_id=bt,status='none',group=group,submitted_at=time.time())
            active.append(case['id'])
            write_state(state)
            print('SUBMITTED',case['id'],bt,flush=True)
        write_state(state)
        if not active and all(case['id'] in state['runs'] for case in cases):
            break
        time.sleep(10)
    print('GROUP_DONE',group,{status:sum(state['runs'][case['id']]['status']==status for case in cases)
                              for status in ('done','failed','canceled')},flush=True)
    return state


def export_results(group='cases'):
    payload=json.load(open(PAYLOAD_FILE))
    state=json.load(open(STATE_FILE))
    output='external_ten_'+group+'_originals_20261114.zip'
    missing=[]
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.write(STATE_FILE)
        for case in payload[group]:
            archive.writestr('sources/'+case['id']+'.py',case['source'])
            run=state['runs'].get(case['id'],{})
            platform={'case_id':case['id'],'backtest_id':run.get('backtest_id'),
                      'source_sha256':case['source_sha256'],'observed_at':time.time()}
            if run.get('backtest_id'):
                native=get_backtest(run['backtest_id'])
                for method in ('get_status','get_params','get_results','get_orders','get_positions','get_balances','get_risk'):
                    try:
                        platform[method]=getattr(native,method)()
                    except Exception as error:
                        platform[method]={'export_error':str(error)}
            archive.writestr('platform/'+case['id']+'.json',json.dumps(platform,ensure_ascii=False,default=str))
            for suffix in ('_result.json','_inputs.json'):
                path=case['output_prefix']+suffix
                if os.path.exists(path):
                    archive.write(path)
                else:
                    missing.append(path)
    print('EXPORT',output,'bytes',os.path.getsize(output),'missing',missing,flush=True)
    return output,missing
