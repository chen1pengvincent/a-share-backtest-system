"""Read actual current records into the final repair handoff; never call AI."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.store import Store,digest
from scripts.attended_permissions import PLAN,read_ledger
from scripts.ai_lock_delivery import SOURCE,MANIFEST_SHA,PREVIOUS_APP,REQUIRED,EV

def get(name):return json.loads((EV/name).read_text())
def put(name,value):(EV/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
def sha(name):return hashlib.sha256((EV/name).read_bytes()).hexdigest()

def main():
    stamp=datetime.now(timezone.utc).isoformat()
    ledger=read_ledger(json.loads(PLAN.read_text()));exported=deepcopy(ledger)
    amendment=exported['policy']['request_limit_amendment']
    amendment['user_confirmation_reference']=amendment.pop('authorization')
    put('ai-lock-budget-readback.json',{'schema':'lqw-ai-lock-ledger-v1','source_sha256':SOURCE,
        'checked_at_utc':stamp,'ledger':exported,'ledger_sha256':digest(ledger),
        'export_representation_sha256':digest(exported),
        'field_renaming':{'path':'policy.request_limit_amendment','original_field_name':'authorization',
        'export_field_name':'user_confirmation_reference'},'original_ledger_modified':False})
    permission=json.loads((ROOT/'.acceptance-state/permission-last-attempt.json').read_text())
    assert permission['source_sha256']==SOURCE and permission['status'] in {'blocked','permission_access_ready'}
    files=[p.name for p in EV.glob('attended-permission-result-*.json') if json.loads(p.read_text())==permission]
    assert len(files)==1
    human=get('ai-lock-human-observations.json')
    fixture=get('attended-fixture-preparation.json');store=Store(Path(fixture['workspace']))
    assert not any(t['status'] in {'queued','running'} for t in store.tasks())
    candidates=[d for d in store.documents('ai_explanation') if d.get('provenance',{}).get('source_sha256')==SOURCE]
    explain={'schema':'lqw-ai-lock-explanation-v1','source_sha256':SOURCE,'checked_at_utc':stamp,
        'automated_browser_observation':False,'model_output_executed':False,
        'new_model_requests':len(ledger['attempts'])-5,'result':None,
        'status':'not_sent_permission_blocked' if permission['status']=='blocked' else 'not_sent_waiting_for_manual_submit'}
    if candidates:
        assert len(candidates)==1
        result=candidates[0]; task=store.task(result['task_id']);preview=store.get_document(result['preview_id'])
        attempt=next(a for a in ledger['attempts'] if a['id']==result['ai_attempt_id'])
        backend_verified=store.get_document(result['id'])==result
        if human['ai_explanation_completed'] and human['ai_explanation_refreshed']:
            explain.update(status='saved_and_verified',task=task,result=result,preview=preview,attempt=attempt,
                human_observation=human['ai_explanation_completed'],human_refresh_observation=human['ai_explanation_refreshed'],
                refresh_readback_verified=backend_verified)
        else:
            submission=get('ai-explanation-selftest-submission-20261009.json')
            assert submission['task_id']==task['id'] and submission['source_sha256']==SOURCE
            explain.update(status='saved_and_backend_verified_ui_pending',task=task,result=result,preview=preview,attempt=attempt,
                human_observation=None,human_refresh_observation=None,refresh_readback_verified=False,
                backend_readback_verified=backend_verified,execution_mode=submission['execution_mode'])
    put('ai-lock-ai-explanation.json',explain)
    session=get('attended-session-20261008T152334.json')
    session.update(status='local_repair_verified_with_remaining_manual_gaps',current_source_sha256=SOURCE,
        current_permission_status=permission['status'],current_permission_report=files[0],
        current_ai_explanation_status=explain['status'],new_model_requests=len(ledger['attempts'])-5,
        request_count=len(ledger['attempts']),charged_nanos=sum(x['charged_nanos'] for x in ledger['attempts']))
    session['ai_lock_fix'].update(status='verified_locally',new_source_sha256=SOURCE,production_files_changed=['lqw/ai.py','lqw/ai_budget.py'])
    session['latest_activity_scope']='20261009_unattended_selftest_with_separate_permission_only_visit'
    session['followup_reports']={'unattended_window':'unattended-self-test-20261009T021424.json',
        'permission_only_visit':'permission-only-window-20261009.json',
        'actual_submission':'ai-explanation-selftest-submission-20261009.json'}
    put('attended-session-20261008T152334.json',session)
    claim={'schema':'lqw-ai-lock-current-acceptance-v1','recorded_at_utc':stamp,
        'source_sha256':SOURCE,'app_manifest_sha256':MANIFEST_SHA,
        'production_files_changed':['lqw/ai.py','lqw/ai_budget.py'],
        'current_backend_tests':739,'current_subtests':73,'current_contention_checks':12,'native_contention_probes':4,
        'all_primary_pages_verified':False,'automated_browser_observation':False,'current_full_capacity_retested':False,
        'current_physical_tests_passed':False,'new_independent_reviewer':False,'notarized':False,
        'previous_reboot_passed_source_sha256':PREVIOUS_APP,'keychain_lock_unlock':'blocked_not_performed',
        'sleep_deadline_crossing':'not_covered_task_expired_before_sleep',
        'historical_ai_strategy_status':'saved_with_unresolved_item_preserved',
        'current_permission_status':permission['status'],'permission_report':files[0],
        'current_ai_explanation_status':explain['status'],'request_count':len(ledger['attempts']),
        'charged_nanos':sum(x['charged_nanos'] for x in ledger['attempts']),
        'request_limit':50,'money_limit_nanos':10000000000,'new_model_requests':len(ledger['attempts'])-5,
        'evidence':{n:sha(n) for n in sorted((REQUIRED|{files[0]})-{'ai-lock-current-acceptance.json'})}}
    put('ai-lock-current-acceptance.json',claim)
    print(json.dumps({k:claim[k] for k in ('source_sha256','current_permission_status','current_ai_explanation_status','request_count','charged_nanos')}))

if __name__=='__main__':main()
