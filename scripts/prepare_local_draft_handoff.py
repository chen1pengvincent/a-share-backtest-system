"""Record observed, incomplete acceptance without additional AI or OS actions."""
from datetime import datetime, timezone
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from lqw.store import Store,digest
from scripts.attended_permissions import PLAN,read_ledger
from scripts.local_draft_delivery import SOURCE,PREVIOUS,MANIFEST_SHA,REQUIRED,EV

def put(name,value):
 (EV/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n')
def get(name):
 return json.loads((EV/name).read_text())
def sha(name):
 return hashlib.sha256((EV/name).read_bytes()).hexdigest()

stamp=datetime.now(timezone.utc).isoformat()
ledger=read_ledger(json.loads(PLAN.read_text()))
assert len(ledger['attempts'])==5 and sum(r['charged_nanos'] for r in ledger['attempts'])==4384000
assert ledger['policy']['max_requests']==50 and ledger['policy']['limit_nanos']==10000000000
store=Store(Path(get('attended-fixture-preparation.json')['workspace']))
ai_tasks=[t for t in store.tasks() if t['kind']=='ai']
assert len(ai_tasks)==1 and ai_tasks[0]['result']['purpose']=='strategy_draft'
assert not any(d['purpose']=='synthetic_explanation' for d in store.documents('ai_preview'))
exported_ledger=deepcopy(ledger)
amendment=exported_ledger['policy']['request_limit_amendment']
amendment['user_confirmation_reference']=amendment.pop('authorization')
put('local-draft-budget-readback.json',{'schema':'lqw-readonly-budget-snapshot-v2','checked_at_utc':stamp,
 'source_sha256':SOURCE,'ledger':exported_ledger,'ledger_sha256':digest(ledger),
 'export_representation_sha256':digest(exported_ledger),
 'field_renaming':{'path':'policy.request_limit_amendment','original_field_name':'authorization','export_field_name':'user_confirmation_reference'},
 'read_only':True,'keychain_accesses':0,'model_requests':0,'original_four_attempts_preserved':True})
ai=get('local-draft-current-ai-strategy.json')
ai['refresh_readback_human_observation']='历史草稿能重开'
ai['refresh_readback_question_reference']='call_05dc1356d8db4aeab2a1b343ecbf297d:0'
ai['refresh_readback_backend_equal']=store.get_document(ai['result_id'])==ai['result']
assert ai['refresh_readback_backend_equal']
put('local-draft-current-ai-strategy.json',ai)
put('local-draft-ai-explanation-status.json',{'schema':'lqw-current-ai-explanation-status-v1',
 'source_sha256':SOURCE,'checked_at_utc':stamp,'status':'not_verified_no_current_request',
 'requests_at_readback':5,'charged_nanos':4384000,'verified_current_tasks':[],
 'current_preview_exists':False,'automated_browser_observation':False,
 'human_reports_of_completion_not_used_as_backend_success':True,
 'observations':[
  {'question':'call_05dc1356d8db4aeab2a1b343ecbf297d:0','reply':'历史草稿能重开，合成解释也已完成','backend_matched_explanation':False},
  {'question':'call_ed019a995f874e4e95914de9daf6f65d:0','reply':'只显示预览或“确认发送本次预览”按钮'},
  {'question':'call_7477917edc124a6b9a4b5b064ce2443d:0','reply':'已显示任务完成和解释正文','backend_matched_explanation':False},
  {'question':'call_fsBd6hprN8fkYcn259iRCnsu:0','reply':'给我更详细的指引，我应该在哪个研究工作区的哪个部分给你找到对应的信息。'},
  {'question':'call_Xo5SsrjtFs1rOz6V5EgpZ6m5:0','reply':'已找到“DeepSeek解释此合成结果”区域','meaning':'area_located_only'}],
 'next_action':'New attended window: use the identified account result, generate and inspect preview, manually submit once, then match task/result/ledger. No automatic retry.',
 'navigation_run_id':'run-task-38b60a38889f47faa396dba2250792fc'})
s=get('attended-local-session-20261007T142615.json')
s['initial_source_sha256']=PREVIOUS
s['source_sha256']=s['current_source_sha256']=SOURCE
s['status']='window_expired_partial_manual_acceptance'
s['updated_at_utc']=stamp
s['application_rebuilt']=True
s['production_files_changed']=['lqw/app.py','lqw/drafts.py']
s['current_ai_purposes_with_saved_verified_result']=1
s['current_ai_explanation_status']='not_verified_no_current_request'
s['new_model_requests']=1;s['request_count']=5;s['charged_nanos']=4384000
s['current_native_evidence'].update({n:sha(n) for n in ['offline-enforcement.json','offline-bundle-smoke.json']})
s['remaining_ui_steps']='Other main pages not yet fully manually observed; see LOCAL_ACCEPTANCE_ACTIONS.md'
s['next_window_required_for_new_model_or_system_actions']=True
put('attended-local-session-20261007T142615.json',s)
claim={'schema':'lqw-local-draft-current-acceptance-v1','recorded_at_utc':stamp,
 'source_sha256':SOURCE,'app_manifest_sha256':MANIFEST_SHA,
 'production_files_changed':['lqw/app.py','lqw/drafts.py'],
 'current_backend_tests':727,'current_subtests':73,
 'automated_browser_observation':False,'all_primary_pages_verified':False,
 'physical_system_tests_performed':False,'current_full_capacity_retested':False,
 'historical_capacity_source_sha256':PREVIOUS,'historical_evidence_promoted_to_current':False,
 'new_independent_reviewer':False,'current_ai_strategy_status':'saved_with_unresolved_item_preserved',
 'current_ai_explanation_status':'not_verified_no_current_request','request_count':5,
 'charged_nanos':4384000,'request_limit':50,'money_limit_nanos':10000000000,'new_model_requests':1,
 'overall_acceptance':'incomplete','device_precheck_inputs':'prepared_with_local_human_gaps_disclosed',
 'evidence':{n:sha(n) for n in sorted(REQUIRED-{'local-draft-current-acceptance.json'})}}
put('local-draft-current-acceptance.json',claim)
print(json.dumps({k:v for k,v in claim.items() if k!='evidence'},ensure_ascii=False))
