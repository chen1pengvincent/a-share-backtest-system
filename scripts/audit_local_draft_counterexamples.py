"""Reject forged delta acceptance claims even when their file hash is updated."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib,json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from scripts.local_draft_delivery import evidence_audit,EV,SOURCE
PREFIX='local-quant-workbench/'
CLAIM='local-draft-current-acceptance.json'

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
 'source_sha256':'915dd648292e1df8faf8e20d4128a773ef6bd60cbef4b3b14b4072710ec859f3',
 'current_backend_tests':699,'current_subtests':0,'automated_browser_observation':True,
 'all_primary_pages_verified':True,'physical_system_tests_performed':True,
 'current_full_capacity_retested':True,'historical_evidence_promoted_to_current':True,
 'new_independent_reviewer':True,'current_ai_explanation_status':'passed',
 'request_count':1,'charged_nanos':1112000,'request_limit':51,
 'money_limit_nanos':11000000000,'new_model_requests':2,
 'production_files_changed':['lqw/app.py'],
}.items():reject('forged_claim_'+key,CLAIM,lambda d,k=key,v=value:d.update({k:v}))
reject('permission_failure_as_success','attended-permission-result-5dff293e2a5e4619a640be14090e417c.json',lambda d:d.update(status='blocked'))
reject('allow_once_as_persistent','attended-permission-result-5dff293e2a5e4619a640be14090e417c.json',lambda d:d.update(fresh_process_passive_checks=0))
reject('semantic_old_build','strategy-semantic-frozen-check.json',lambda d:d.update(source_sha256='old'))
reject('semantic_forged_day_count','strategy-semantic-frozen-check.json',lambda d:d.update(signals_checked=1304))
reject('offline_not_actually_denied','offline-enforcement.json',lambda d:d['network_probe'].update(network_permission_denied=False))
reject('native_smoke_old_source','local-draft-bundle-smoke.json',lambda d:d.update(expected_source_sha256='old'))
reject('native_missing_worker_step','local-draft-bundle-smoke.json',lambda d:d['steps'].pop())
reject('dmg_wrong_bytes','local-draft-dmg-verification.json',lambda d:d.update(dmg_sha256='0'*64))
reject('installation_not_same_bytes','local-draft-fixed-app-install.json',lambda d:d.update(three_way_file_inventory_equal=False))
reject('local_draft_conflict_adoptable','local-draft-attended-recheck.json',lambda d:d['documents'][1]['payload'].update(suggested_spec={'strategy':{'lookback':18}}))
reject('ai_unresolved_hidden','local-draft-current-ai-strategy.json',lambda d:d['result'].update(unresolved=[]))
reject('ai_ready_for_adoption_forged','local-draft-current-ai-strategy.json',lambda d:d.update(ready_for_adoption=True))
reject('ai_old_provenance','local-draft-current-ai-strategy.json',lambda d:d['result']['provenance'].update(source_sha256='old'))
reject('ai_automatic_execution','local-draft-current-ai-strategy.json',lambda d:d.update(model_output_executed=True))
reject('ai_input_changed','local-draft-current-ai-strategy.json',lambda d:d['preview']['messages'][1].update(content='a different text'))
reject('human_explanation_claim_used_as_backend','local-draft-ai-explanation-status.json',lambda d:d.update(status='passed'))
reject('budget_prior_attempt_removed','local-draft-budget-readback.json',lambda d:d['ledger']['attempts'].pop(0))
reject('historical_capacity_relabelled_current','pre-local-draft-fix/capacity-frozen-full-account.json',lambda d:d['source'].update(source_sha256=SOURCE))
missing=deepcopy(entries);missing.pop('evidence/round2/local-draft-first-failure.json')
try:evidence_audit(Files(),PREFIX,missing)
except AssertionError:negative.append({'case':'first_failure_evidence_removed','status':'rejected'})
else:raise AssertionError('Missing first failure accepted')
report={'schema':'lqw-local-draft-delivery-counterexamples-v1','status':'passed',
 'checked_at_utc':datetime.now(timezone.utc).isoformat(),'source_sha256':SOURCE,
 'positive':positive,'negative_cases':negative,'negative_count':len(negative),
 'tampered_reference_hash_updated':True,'real_records_modified':False,
 'new_independent_reviewer':False,'model_requests':0,'keychain_accesses':0}
report['audit_scripts_sha256']={name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in
 ['scripts/local_draft_delivery.py','scripts/audit_delivery.py','scripts/audit_local_draft_counterexamples.py']}
(EV/'local-draft-delivery-counterexamples.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({'status':report['status'],'negative_count':len(negative)}))
