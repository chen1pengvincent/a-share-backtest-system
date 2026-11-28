"""Reject forged delta acceptance claims even when their file hash is updated."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib,json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from scripts.ai_lock_delivery import evidence_audit,EV,SOURCE
PREFIX='local-quant-workbench/'
CLAIM='ai-lock-current-acceptance.json'

class Files:
 def __init__(self,changes=None):self.changes=changes or {}
 def read(self,name):
  relative=name.removeprefix(PREFIX)
  return self.changes.get(relative,(ROOT/relative).read_bytes())

entries={p.relative_to(ROOT).as_posix():{} for p in (ROOT/'evidence').rglob('*') if p.is_file()}
positive=evidence_audit(Files(),PREFIX,entries)
negative=[]

def reject(label,name,mutate):
 doc=json.loads((EV/name).read_text());mutate(doc)
 raw=(json.dumps(doc,ensure_ascii=False,indent=2)+'\n').encode()
 changes={'evidence/round2/'+name:raw}
 if name!=CLAIM:
  claim=json.loads((EV/CLAIM).read_text())
  if name in claim['evidence']:
   claim['evidence'][name]=hashlib.sha256(raw).hexdigest()
  changes['evidence/round2/'+CLAIM]=json.dumps(claim,ensure_ascii=False).encode()
 try:evidence_audit(Files(changes),PREFIX,entries)
 except (AssertionError,KeyError,ValueError):negative.append({'case':label,'status':'rejected'})
 else:raise AssertionError('Forged evidence accepted: '+label)

for key,value in {
 'source_sha256':'old','app_manifest_sha256':'0'*64,'current_backend_tests':727,
 'current_subtests':0,'current_contention_checks':0,'native_contention_probes':0,
 'automated_browser_observation':True,'all_primary_pages_verified':True,
 'current_physical_tests_passed':True,'current_full_capacity_retested':True,
 'new_independent_reviewer':True,'notarized':True,'current_ai_explanation_status':'passed',
 'request_count':1,'charged_nanos':1112000,'request_limit':51,'money_limit_nanos':11000000000,
 'new_model_requests':9,'production_files_changed':['lqw/ai.py'],
 'previous_reboot_passed_source_sha256':SOURCE,'keychain_lock_unlock':'passed',
 'sleep_deadline_crossing':'passed','historical_ai_strategy_status':'adopted',
}.items():reject('forged_claim_'+key,CLAIM,lambda d,k=key,v=value:d.update({k:v}))
permission=json.loads((EV/CLAIM).read_text())['permission_report']
reject('permission_wrong_source',permission,lambda d:d.update(source_sha256='old'))
reject('permission_claims_paid_request',permission,lambda d:d.update(model_requests=1))
reject('permission_changes_keychain',permission,lambda d:d.update(keychain_writes=1))
reject('permission_acls_widened',permission,lambda d:d.update(acl_modified=True))
followup='passive-permission-followup-53ab1ded3563402b936f8ba289f92d32.json'
metadata='keychain-metadata-2cf0e348e49e4353a58b6de9dd678324.json'
reject('passive_failure_as_ready',followup,lambda d:d.update(status='permission_access_ready'))
reject('expired_window_silently_extended',followup,lambda d:d.update(prior_attended_window_extended=True))
reject('metadata_as_password_read',metadata,lambda d:d.update(password_bytes_requested=True))
reject('current_identity_forged_match',metadata,lambda d:d['items'][0]['acls'][1]['application_identity_checks'][0]['status_by_build'].update(current_43c=0))
reject('unlocked_keychain_reported_locked',metadata,lambda d:d['items'][0].update(keychain_unlocked=False))
reject('unattended_scope_as_present','unattended-self-test-20261009T021424.json',lambda d:d.update(user_at_computer=True))
reject('unattended_extends_old_window','unattended-self-test-20261009T021424.json',lambda d:d.update(attended_permission_window_extended=True))
reject('permission_only_as_physical_scope','permission-only-window-20261009.json',lambda d:d.update(physical_tests_authorized_by_this_window=True))
reject('backend_as_human_observation','ai-lock-ai-explanation.json',lambda d:d.update(human_observation='passed'))
reject('backend_as_browser_refresh','ai-lock-ai-explanation.json',lambda d:d.update(refresh_readback_verified=True))
reject('backend_as_complete_ui','ai-lock-ai-explanation.json',lambda d:d.update(status='saved_and_verified'))
reject('different_external_content','ai-explanation-selftest-submission-20261009.json',lambda d:d.update(new_external_content=True))
reject('selftest_claims_browser_action','ai-explanation-selftest-submission-20261009.json',lambda d:d.update(web_page_accessed=True))
reject('post_call_permission_requires_prompt','post-ai-passive-verification-20261009.json',lambda d:d.update(prompts_allowed=True))
reject('new_ai_not_in_backup','post-ai-backup-20261009.json',lambda d:d.update(saved_ai_result_preserved=False))
reject('semantic_old_build','strategy-semantic-frozen-check.json',lambda d:d.update(source_sha256='old'))
reject('semantic_forged_day_count','strategy-semantic-frozen-check.json',lambda d:d.update(signals_checked=1304))
reject('offline_not_denied','offline-enforcement.json',lambda d:d['network_probe'].update(network_permission_denied=False))
reject('native_smoke_old_source','ai-lock-bundle-smoke.json',lambda d:d.update(expected_source_sha256='old'))
reject('native_missing_worker_step','ai-lock-bundle-smoke.json',lambda d:d['steps'].pop())
reject('native_missing_lock_probe','ai-lock-frozen-contention.json',lambda d:d['frozen_probes'].pop())
reject('native_no_actual_contention','ai-lock-frozen-contention.json',lambda d:d['frozen_probes'][0].update(local_lock_conflicts=0))
reject('native_real_secret_read','ai-lock-frozen-contention.json',lambda d:d['frozen_probes'][0].update(real_keychain_used=True))
reject('native_duplicate_mock_request','ai-lock-frozen-contention.json',lambda d:d['frozen_probes'][0].update(mock_http_requests=2))
reject('dmg_wrong_bytes','ai-lock-fixed-app-install.json',lambda d:d.update(dmg_sha256='0'*64))
reject('installation_not_same_bytes','ai-lock-fixed-app-install.json',lambda d:d.update(three_way_file_inventory_equal=False))
reject('manual_result_not_equal','ai-lock-current-manual-account.json',lambda d:d.update(old_and_new_results_equal=False))
reject('lock_never_happened_as_pass','physical-keychain-locked.json',lambda d:d.update(status='passed'))
reject('missed_sleep_deadline_as_pass','physical-sleep-result.json',lambda d:d.update(os_sleep_crossed_task_deadline=True))
reject('reboot_unchanged_boot','physical-reboot-result.json',lambda d:d.update(after_boot_time=d['before_boot_time']))
reject('reboot_late_result','physical-reboot-result.json',lambda d:d['task'].update(result={'status':'success'}))
reject('ai_old_ambiguity_hidden','pre-ai-lock-fix/local-draft-current-ai-strategy.json',lambda d:d['result'].update(unresolved=[]))
reject('human_claim_as_backend','ai-lock-ai-explanation.json',lambda d:d.update(status='passed'))
reject('budget_prior_attempt_removed','ai-lock-budget-readback.json',lambda d:d['ledger']['attempts'].pop(0))
reject('historical_capacity_relabelled_current','pre-local-draft-fix/capacity-frozen-full-account.json',lambda d:d['source'].update(source_sha256=SOURCE))
missing=deepcopy(entries);missing.pop('evidence/round2/ai-lock-frozen-contention-first-failure.json')
try:evidence_audit(Files(),PREFIX,missing)
except AssertionError:negative.append({'case':'first_failure_evidence_removed','status':'rejected'})
else:raise AssertionError('Missing first failure accepted')
report={'schema':'lqw-ai-lock-delivery-counterexamples-v1','status':'passed',
 'checked_at_utc':datetime.now(timezone.utc).isoformat(),'source_sha256':SOURCE,
 'positive':positive,'negative_cases':negative,'negative_count':len(negative),
 'tampered_reference_hash_updated':True,'real_records_modified':False,
 'new_independent_reviewer':False,'model_requests':0,'keychain_accesses':0}
report['audit_scripts_sha256']={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in
 ['scripts/ai_lock_delivery.py','scripts/audit_delivery.py','scripts/audit_ai_lock_counterexamples.py']}
(EV/'ai-lock-delivery-counterexamples.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({'status':report['status'],'negative_count':len(negative)}))
