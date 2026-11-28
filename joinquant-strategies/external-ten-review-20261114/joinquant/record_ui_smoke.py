import json,os,traceback
payload=json.load(open('external_ten_payload_20261114.json'))
case=next(c for c in payload['smokes'] if c['id']=='S01_DMA_smoke')
state=json.load(open(STATE_FILE));run={k:case[k] for k in ('source_sha256','source_build_sha256','run_token','output_prefix')}
run.update(backtest_id='45a96526a9a0080428639fd6055377e7',status='done',group='smokes',submission_method='web_ui',source_checked_by_output_token=True)
state['runs'][case['id']]=run;write_state(state)
print('RESULT_FILE',os.path.exists(case['output_prefix']+'_result.json'))
if os.path.exists(case['output_prefix']+'_result.json'):
 result=json.load(open(case['output_prefix']+'_result.json'));print('NATIVE_SUMMARY',json.dumps({'token':result['metadata']['run_token'],'complete':result['run_complete'],'last':result['last_completed_date'],'trades':len(result['trades']),'equity':result['daily'][-1],'issues':result['issues']},ensure_ascii=False))
try:
 bt=get_backtest(run['backtest_id']); print('GET_STATUS',bt.get_status())
except Exception as exc:print('GET_STATUS_ERROR',repr(exc))
export_results('smokes')
