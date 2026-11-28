"""Exact-build delta audit: new evidence stays separate from sealed 915 history."""
from __future__ import annotations
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import zipfile

from scripts import audit_delivery as base
from lqw.build_info import build_identity
from lqw.capacity import INPUTS
from lqw.store import Store, digest

ROOT = base.ROOT
EV = ROOT / 'evidence/round2'
SOURCE = '00492fdf2d19f47de93f2c053b38c0ebc3e22392bd05530c4402b5ff39b5dc01'
PREVIOUS = '915dd648292e1df8faf8e20d4128a773ef6bd60cbef4b3b14b4072710ec859f3'
MANIFEST_SHA = '5a89aba438ead1138434c6fc2e03f6a72446ead976182b9379ff298194d3b978'
DMG_SHA = '8c909093967cb70f6af384408257fdbb1ea483ed7850cbac3f4f991bc64540ae'
HISTORY = {
    'build-manifest.json': 'cac1b750fe14c086457ffba5950a994317ecda1dd65f761c22182a5e3941a4a3',
    'SOURCE-FILES.json': '62766e77a4a03322454b136d3971ec3615a194026d8bc4c48f663e7650c7680e',
    'final-delivery-audit-915.json': '1059936df01f7d0d08f192598c069492d26ded212ff8dae93c596831bd75517a',
    'capacity-frozen-full-account.json': 'f4771bb8c81b1ff3292f5ee63a0752b9bca1ce73c00e5a899bcb8ebb00f1fc06',
    'capacity-frozen-full-labels.json': 'f65917a0fafdb678ede822d747c437e1c528f486c656692e12d1147b7d3d6ae1',
    'launcher-shutdown-frozen.json': '2fc5b5e311bad6e8c6116c1b34f2f97471920f9348a155b3ee085d5634b22dcb',
    'final-recovery-smoke.json': '9b7eb1658f654141df1f59b96b45fd80eef279f93c01e2e61926d022070c4d73',
    'final-recovery-persisted-check.json': 'f5bfc727ef55e77cf5ac9af44ca656a33703153a52614f4a50a10f132a2654da',
    'launcher-final-evidence-preaudit.json': '9a04b9a2fb5081501417ea8546d653d203aac09d35c489ef837bbe8c226fe4fb',
    'launcher-shutdown-current-acceptance.json': 'bcb91dcc26e344a9c592630afa3feadfa56a040e9dc41baa08d305ae0c2902d5',
}
CURRENT_BASELINES = ['local-draft-bundle-smoke.json', 'offline-bundle-smoke.json',
                     'offline-enforcement.json', 'local-draft-dmg-verification.json']
REQUIRED = {'local-draft-current-acceptance.json', 'local-draft-first-failure.json',
    'local-draft-delivery-audit-first-failure.json',
    'local-draft-archive-scan-first-failure.json',
    'local-draft-full-tests.log', 'local-draft-targeted-tests.log',
    'local-draft-fixed-app-install.json', 'strategy-semantic-frozen-check.json',
    'attended-permission-result-5dff293e2a5e4619a640be14090e417c.json',
    'local-draft-attended-recheck.json', 'local-draft-current-ai-strategy.json',
    'local-draft-ai-explanation-status.json', 'local-draft-budget-readback.json',
    'attended-local-session-20261007T142615.json', 'attended-fixture-preparation.json',
    *CURRENT_BASELINES}


def read(path):
    return json.loads(path.read_text())


def manifest():
    path = ROOT / 'dist/Local Quant Workbench.app/Contents/Resources/build-manifest.json'
    assert base.sha(path) == MANIFEST_SHA
    value = read(path)
    assert value['source_sha256'] == build_identity()['source_sha256'] == SOURCE
    assert value['packaged'] is True
    return value


def history_audit(raw, current):
    for name, expected in HISTORY.items():
        assert hashlib.sha256(raw(name)).hexdigest() == expected, name
    old = json.loads(raw('build-manifest.json'))
    assert old['source_sha256'] == PREVIOUS
    assert set(old['files']) == set(current['files'])
    assert sorted(k for k in old['files'] if old['files'][k] != current['files'][k]) == ['lqw/app.py', 'lqw/drafts.py']
    assert old['frontend_files'] == current['frontend_files']
    for key in ('python', 'sqlite', 'sqlite_extension_sha256', 'architecture', 'app_version'):
        assert current[key] == old[key]
    sealed = json.loads(raw('SOURCE-FILES.json'))
    for name in HISTORY.keys() - {'SOURCE-FILES.json', 'final-delivery-audit-915.json'}:
        key = ('evidence/' if name == 'build-manifest.json' else 'evidence/round2/') + name
        assert sealed[key]['sha256'] == HISTORY[name]
    audited = json.loads(raw('final-delivery-audit-915.json'))
    assert audited['status'] == 'passed' and audited['new_independent_reviewer'] is False
    assert audited['source']['sha256'] == 'f602ff20fe8c4ee67d47fc142ebc30bfcda283a2728e1f553ec75c436c74a912'
    return old


def check_smoke(value, current):
    assert value['status'] == 'passed'
    assert value['expected_source_sha256'] == SOURCE
    assert value['account']['provenance'] == current
    assert len(value['steps']) == 10 and all(x['exit_code'] == 0 for x in value['steps'])
    assert value['network_tasks'] is False and value['second_mac'] is False
    assert value['restored_detail_artifacts_verified'] is True
    for key in ('replay_before_export', 'replay_after_import'):
        assert value[key]['exact_match'] is True and value[key]['difference_count'] == 0
    assert value['saved_trial_events_total'] == 20


def check_claims(claim, ledger):
    assert claim['source_sha256'] == SOURCE and claim['app_manifest_sha256'] == MANIFEST_SHA
    assert claim['production_files_changed'] == ['lqw/app.py', 'lqw/drafts.py']
    assert claim['current_backend_tests'] == 727 and claim['current_subtests'] == 73
    assert claim['automated_browser_observation'] is False
    assert claim['all_primary_pages_verified'] is False
    assert claim['physical_system_tests_performed'] is False
    assert claim['current_full_capacity_retested'] is False
    assert claim['historical_capacity_source_sha256'] == PREVIOUS
    assert claim['historical_evidence_promoted_to_current'] is False
    assert claim['new_independent_reviewer'] is False
    assert claim['current_ai_strategy_status'] == 'saved_with_unresolved_item_preserved'
    assert claim['current_ai_explanation_status'] == 'not_verified_no_current_request'
    assert claim['request_count'] == len(ledger['attempts']) == 5
    assert claim['charged_nanos'] == sum(x['charged_nanos'] for x in ledger['attempts']) == 4384000
    assert claim['request_limit'] == ledger['policy']['max_requests'] == 50
    assert claim['money_limit_nanos'] == ledger['policy']['limit_nanos'] == 10000000000
    assert claim['new_model_requests'] == 1
    assert ledger['attempts'][-1]['purpose'] == 'strategy_draft'
    assert ledger['attempts'][-1]['status'] == 'validated'


def evidence_audit(archive, prefix, entries):
    assert {'evidence/round2/' + n for n in REQUIRED} <= set(entries)
    raw = lambda n: archive.read(prefix + 'evidence/round2/' + n)
    doc = lambda n: json.loads(raw(n))
    current = manifest()
    assert archive.read(prefix + 'evidence/build-manifest.json') == (ROOT / 'evidence/build-manifest.json').read_bytes()
    assert base.sha(ROOT / 'evidence/build-manifest.json') == MANIFEST_SHA
    old = history_audit(lambda n: raw('pre-local-draft-fix/' + n), current)
    claim = doc('local-draft-current-acceptance.json')
    ledger_record = doc('local-draft-budget-readback.json')
    ledger = ledger_record['ledger']
    check_claims(claim, ledger)
    assert ledger_record['export_representation_sha256'] == digest(ledger)
    assert ledger_record['field_renaming'] == {'path':'policy.request_limit_amendment','original_field_name':'authorization','export_field_name':'user_confirmation_reference'}
    original_ledger = deepcopy(ledger)
    amendment = original_ledger['policy']['request_limit_amendment']
    assert 'authorization' not in amendment
    amendment['authorization'] = amendment.pop('user_confirmation_reference')
    from lqw.ai_budget import REQUEST_LIMIT_AUTHORIZATION
    assert amendment['authorization'] == REQUEST_LIMIT_AUTHORIZATION
    assert ledger_record['ledger_sha256'] == digest(original_ledger)
    historical_ai = doc('ai-real-feature-acceptance.json')
    assert digest(ledger['attempts'][:4]) == '2558558ea7398c8d7df75e0bd42be7527942608e3eb209c1f32723808b6d236f'
    assert len(historical_ai['budget_after']['attempts']) == 4
    for actual, historical in zip(ledger['attempts'][:4], historical_ai['budget_after']['attempts'], strict=True):
        assert all(actual[key] == value for key, value in historical.items())
    from scripts.attended_permissions import PLAN, read_ledger
    assert read_ledger(read(PLAN)) == original_ledger
    for name, expected in claim['evidence'].items():
        assert hashlib.sha256(raw(name)).hexdigest() == expected, name
    assert REQUIRED - {'local-draft-current-acceptance.json'} <= set(claim['evidence'])
    assert b'727 passed, 1 warning, 73 subtests passed' in raw('local-draft-full-tests.log')
    first = doc('local-draft-first-failure.json')
    assert first['source_sha256'] == PREVIOUS
    assert first['saved_draft']['suggested_spec']['strategy']['lookback'] == 18
    assert '20日' in first['saved_draft']['text'] and first['saved_draft']['unresolved'] == []
    for name in ('local-draft-bundle-smoke.json', 'offline-bundle-smoke.json'):
        check_smoke(doc(name), current)
    off = doc('offline-enforcement.json')
    assert off['status'] == 'passed' and off['source_sha256'] == SOURCE
    assert off['network_probe']['network_permission_denied'] is True
    assert off['system_network_settings_changed'] is off['physical_network_disconnected'] is False
    installed, dmg = doc('local-draft-fixed-app-install.json'), doc('local-draft-dmg-verification.json')
    assert installed['source_sha256'] == dmg['source_sha256'] == SOURCE
    assert installed['status'] == 'installed_verified' and dmg['status'] == 'passed'
    assert installed['built_staged_installed_equal'] is installed['signature_verified'] is True
    assert installed['three_way_file_inventory_equal'] is dmg['installed_built_mounted_inventory_equal'] is True
    assert installed['inventory_sha256'] == dmg['inventory_sha256']
    assert installed['app_manifest_sha256'] == MANIFEST_SHA
    assert installed['dmg_sha256'] == dmg['dmg_sha256'] == DMG_SHA
    assert installed['dmg_bytes'] == dmg['dmg_bytes'] == 168889309
    assert base.sha(ROOT / 'dist/Local-Quant-Workbench-0.2.0-arm64.dmg') == DMG_SHA
    exe = ROOT / 'dist/Local Quant Workbench.app/Contents/MacOS/LocalQuantWorkbench'
    installed_exe = Path(installed['app_path']) / 'Contents/MacOS/LocalQuantWorkbench'
    assert base.sha(exe) == base.sha(installed_exe) == installed['executable_sha256']
    permission = doc('attended-permission-result-5dff293e2a5e4619a640be14090e417c.json')
    assert permission['source_sha256'] == SOURCE and permission['app_manifest_sha256'] == MANIFEST_SHA
    assert permission['status'] == 'permission_access_ready' and permission['fresh_process_passive_checks'] == 2
    assert permission['anchor_verified_without_prompt'] is permission['key_readability_verified'] is True
    assert permission['model_requests'] == permission['keychain_writes'] == 0
    assert permission['acl_modified'] is permission['model_features_tested'] is permission['web_interaction_tested'] is False
    assert permission['ledger_unchanged'] is True and permission['request_count'] == 4
    recheck = doc('local-draft-attended-recheck.json')
    assert recheck['source_sha256'] == SOURCE and recheck['automated_browser_observation'] is False
    assert recheck['status'] == 'passed_with_human_ui_and_separate_backend_readback'
    positive, negative = recheck['documents']
    for record in (positive, negative):
        assert digest(record['payload']) == record['payload_sha256']
    assert positive['payload']['suggested_spec']['strategy'] == {'kind':'moving_average','lookback':20,'price_basis':'raw','weights':{'DEMO_SH':'0.5'}}
    assert positive['payload']['unresolved'] == []
    assert negative['payload']['suggested_spec'] is None and negative['payload']['unresolved']
    semantic = doc('strategy-semantic-frozen-check.json')
    assert semantic['status'] == 'passed' and semantic['source_sha256'] == SOURCE
    assert semantic['signals_checked'] == 1305 and semantic['positive_signal_days'] == 661 and semantic['cash_target_days'] == 644
    assert semantic['model_requests'] == 0 and semantic['model_output_executed'] is False
    ai = doc('local-draft-current-ai-strategy.json')
    assert ai['source_sha256'] == SOURCE and ai['result']['provenance'] == current
    assert ai['status'] == 'saved_with_unresolved_item_preserved'
    assert ai['attempt'] == ledger['attempts'][-1]
    payload = {'model':'deepseek-flash','messages':ai['preview']['messages'],
        'thinking':{'type':'disabled'},'max_tokens':2048,
        'response_format':{'type':'json_object'},'stream':False}
    assert digest(payload) == ai['attempt']['payload_sha256'] == ai['result']['payload_sha256']
    assert ai['result']['unresolved'] and ai['ready_for_adoption'] is False
    assert ai['result']['suggested_spec']['strategy'] == positive['payload']['suggested_spec']['strategy']
    assert ai['automated_browser_observation'] is ai['model_output_executed'] is ai['strategy_automatically_adopted'] is False
    assert ai['refresh_readback_human_observation'] == '历史草稿能重开'
    fixture = doc('attended-fixture-preparation.json')
    store = Store(Path(fixture['workspace']))
    actual = store.get_document(ai['result_id'])
    assert actual == ai['result']
    task = store.task(ai['task_id'])
    assert task['kind'] == 'ai' and task['status'] == 'succeeded'
    assert task['result_id'] == ai['result_id'] and task['payload']['preview_id'] == ai['preview_id']
    assert [t['id'] for t in store.tasks() if t['kind']=='ai'] == [ai['task_id']]
    assert store.meta('settings')['schedule_enabled'] is store.meta('settings')['ai_enabled'] is False
    semantic_result = Store(Path(semantic['workspace'])).get_document(semantic['run_id'])
    assert digest(semantic_result['result']) == semantic['result_sha256']
    assert semantic_result['provenance'] == current
    explain = doc('local-draft-ai-explanation-status.json')
    assert explain['source_sha256'] == SOURCE and explain['status'] == 'not_verified_no_current_request'
    assert explain['verified_current_tasks'] == [] and explain['requests_at_readback'] == 5
    assert explain['automated_browser_observation'] is False
    session = doc('attended-local-session-20261007T142615.json')
    assert session['current_source_sha256'] == SOURCE
    assert all(v == 'not_started' for v in session['physical_tests'].values())
    for name in ('physical-keychain-locked.json', 'physical-keychain-unlocked.json', 'physical-sleep-preparation.json', 'physical-reboot-preparation.json'):
        assert not (EV / name).exists()
    return {'scope':'current_local_draft_fix_and_partial_attended_acceptance',
        'source_sha256': SOURCE, 'package_manifest_sha256':MANIFEST_SHA,
        'current_backend_tests':727,'current_subtests':73,'native_smoke_steps':10,'offline_smoke_steps':10,
        'current_permission':'two_fresh_process_passive_checks_passed',
        'current_ai_strategy':'saved_with_unresolved_item_preserved','current_ai_explanation':explain['status'],
        'request_count':5,'charged_nanos':4384000,'request_limit':50,'money_limit_nanos':10000000000,
        'physical_system_tests_performed':False,'all_primary_pages_verified':False,
        'historical_source_sha256':old['source_sha256'],'historical_full_capacity_retested_on_current':False,
        'new_independent_reviewer':False}


def package_device():
    from scripts.package_second_mac import checked_inputs, checked_capacity
    current = manifest()
    old = history_audit(lambda n:(EV/'pre-local-draft-fix'/n).read_bytes(),current)
    kit = ROOT / 'second-mac-kit-v0.2'
    inputs = checked_inputs(kit)
    baseline = read(EV/'local-draft-bundle-smoke.json')
    check_smoke(baseline,current)
    check_smoke(read(EV/'offline-bundle-smoke.json'),current)
    for stage in ('account','labels'):
        checked_capacity(stage,old)
    for folder in ('local-baseline','historical-baseline'):
        existing=kit/folder
        if existing.exists():
            shutil.rmtree(existing)
        existing.mkdir()
    for name in CURRENT_BASELINES:
        shutil.copy2(EV/name,kit/'local-baseline'/name)
    for name in ('build-manifest.json','capacity-frozen-full-account.json','capacity-frozen-full-labels.json'):
        shutil.copy2(EV/'pre-local-draft-fix'/name,kit/'historical-baseline'/name)
    exported=Path(baseline['export']['path'])
    assert base.sha(exported)==baseline['export']['sha256']
    shutil.copy2(exported,kit/'synthetic-workspace.lqw.zip')
    dmg=ROOT/'dist/Local-Quant-Workbench-0.2.0-arm64.dmg'
    assert base.sha(dmg)==DMG_SHA
    shutil.copy2(dmg,kit/dmg.name)
    (kit/'build-manifest.json').write_text(json.dumps(current,ensure_ascii=False,indent=2)+'\n')
    account=Store(baseline['workspace']).get_document(baseline['account']['run_id'])
    result=account['result']
    expected={'schema':'lqw-second-mac-v0.2-local-draft-fix',
      'purpose':'device_system_installation_and_same_package_replay_only',
      'app_version':'0.2.0','source_sha256':SOURCE,'packaged':True,
      'dmg':{'path':dmg.name,'bytes':dmg.stat().st_size,'sha256':DMG_SHA},
      'signature':'ad-hoc','notarized':False,'minimum_target':'macOS 13 arm64',
      'migration':{'path':'synthetic-workspace.lqw.zip','bytes':exported.stat().st_size,'sha256':base.sha(exported),
        'run_id':account['id'],'snapshot_id':account['snapshot_id'],'strategy_id':account['strategy_id'],
        'result_sha256':digest(result),'exact_match':True,'difference_count':0,
        'ledger_rows':len(result['ledger']),'equity_curve_rows':len(result['equity_curve']),
        'metrics':result['metrics'],'evidence':'synthetic','schedule_enabled_after_import':False,
        'credentials_require_setup_after_import':True},
      'capacity_inputs':inputs,'target_device_results':'not_tested',
      'real_data_validation':'outside_device_scope_still_locally_blocked','paid_ai_calls_in_device_checks':False,
      'current_full_capacity_retested':False,'historical_capacity_source_sha256':PREVIOUS,
      'historical_capacity_scope':'prior_build_reference_only_engine_and_capacity_files_unchanged',
      'current_baseline_files':CURRENT_BASELINES}
    (kit/'EXPECTED-RESULTS.json').write_text(json.dumps(expected,ensure_ascii=False,indent=2)+'\n')
    allowed={'README.md','TEST-RESULTS-TEMPLATE.md','EXPECTED-RESULTS.json','build-manifest.json',dmg.name,'synthetic-workspace.lqw.zip','FILES.sha256.json'}
    allowed.update('local-baseline/'+n for n in CURRENT_BASELINES)
    allowed.update('historical-baseline/'+n for n in ('build-manifest.json','capacity-frozen-full-account.json','capacity-frozen-full-labels.json'))
    allowed.update('capacity-inputs/'+n+'/'+k for n,item in inputs.items() for k in item['files'])
    assert not any(p.is_symlink() for p in kit.rglob('*'))
    actual={p.relative_to(kit).as_posix():{'bytes':p.stat().st_size,'sha256':base.sha(p)} for p in kit.rglob('*') if p.is_file() and p.name!='FILES.sha256.json'}
    assert set(actual)==allowed-{'FILES.sha256.json'}
    (kit/'FILES.sha256.json').write_text(json.dumps(actual,ensure_ascii=False,indent=2)+'\n')
    dest=ROOT/'dist/Local-Quant-Workbench-0.2.0-second-mac.zip'
    with zipfile.ZipFile(dest,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as a:
        for name in sorted(allowed):
            a.write(kit/name,'second-mac-kit-v0.2/'+name)
    report={'file':str(dest.relative_to(ROOT)),'sha256':base.sha(dest),'bytes':dest.stat().st_size,
        'files':len(allowed),'source_sha256':SOURCE,'device_results':'not_tested',
        'current_full_capacity_retested':False,'historical_capacity_source_sha256':PREVIOUS}
    (EV/'second-mac-kit.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))


def device_audit():
    current=manifest()
    path=ROOT/'dist/Local-Quant-Workbench-0.2.0-second-mac.zip'; prefix='second-mac-kit-v0.2/'
    with zipfile.ZipFile(path) as a:
        entries=base.inventory(a,prefix,'FILES.sha256.json')
        expected=json.loads(a.read(prefix+'EXPECTED-RESULTS.json'))
        assert json.loads(a.read(prefix+'build-manifest.json'))==current
        assert expected['source_sha256']==SOURCE and expected['packaged'] is True
        assert expected['target_device_results']=='not_tested' and expected['paid_ai_calls_in_device_checks'] is False
        assert expected['real_data_validation']=='outside_device_scope_still_locally_blocked'
        assert expected['current_full_capacity_retested'] is False
        assert expected['historical_capacity_source_sha256']==PREVIOUS
        assert expected['current_baseline_files']==CURRENT_BASELINES
        assert expected['signature']=='ad-hoc' and expected['notarized'] is False
        for name in ('README.md', 'TEST-RESULTS-TEMPLATE.md'):
            text = a.read(prefix+name).decode()
            for fixed in (SOURCE, MANIFEST_SHA, DMG_SHA, expected['migration']['sha256'], expected['migration']['run_id']):
                assert fixed in text, (name, fixed)
            assert 'a5093ae7b0b3b2fb9c5889c0745c45e83a36eb01e2ae5e5c6c33a67c76b5d341' not in text
        template = a.read(prefix+'TEST-RESULTS-TEMPLATE.md').decode()
        assert sum('| 未执行 |' in line for line in template.splitlines()) == 17
        findings=[]
        for name,row in entries.items():
            assert base.sha(ROOT/'second-mac-kit-v0.2'/name)==row['sha256']
            findings.extend(base.scan_member(a,prefix+name,evidence_json=name.endswith('.json')))
        assert not findings,findings
        for key in ('dmg','migration'):
            item=expected[key]
            assert entries[item['path']]=={'bytes':item['bytes'],'sha256':item['sha256']}
        assert expected['dmg']['sha256']==DMG_SHA==base.sha(ROOT/'dist'/expected['dmg']['path'])
        for name in CURRENT_BASELINES:
            assert a.read(prefix+'local-baseline/'+name)==(EV/name).read_bytes()
        for name in ('local-draft-bundle-smoke.json','offline-bundle-smoke.json'):
            check_smoke(json.loads(a.read(prefix+'local-baseline/'+name)),current)
        baseline=json.loads(a.read(prefix+'local-baseline/local-draft-bundle-smoke.json'))
        assert baseline['export']['sha256']==expected['migration']['sha256']
        assert baseline['account']['run_id']==expected['migration']['run_id']
        old=json.loads(a.read(prefix+'historical-baseline/build-manifest.json'))
        assert old['source_sha256']==PREVIOUS
        capacities=[]
        for stage in ('account','labels'):
            name='capacity-frozen-full-'+stage+'.json'
            raw=a.read(prefix+'historical-baseline/'+name)
            assert hashlib.sha256(raw).hexdigest()==HISTORY[name]
            capacities.append(base.capacity_report_audit(json.loads(raw),old,stage))
        input_rows={}
        for name,fixed in INPUTS.items():
            actual={key.removeprefix('capacity-inputs/'+name+'/'):value for key,value in entries.items() if key.startswith('capacity-inputs/'+name+'/')}
            assert actual==expected['capacity_inputs'][name]['files']
            assert actual['workload.json']['sha256']==fixed['contract_sha256']
            assert actual['snapshots/'+fixed['snapshot_id']+'/manifest.json']['sha256']==fixed['manifest_sha256']
            counted={'bars':0,'benchmark':0}
            for relative in actual:
                if relative.endswith('.parquet'):
                    table=Path(relative).parts[2]
                    assert table in counted
                    with base.pq.ParquetFile(io.BytesIO(a.read(prefix+'capacity-inputs/'+name+'/'+relative))) as parquet:
                        counted[table]+=parquet.metadata.num_rows
            assert counted==base.INPUT_ROWS[name]
            input_rows[name]=counted
        assert expected['migration']['schedule_enabled_after_import'] is False
        assert expected['migration']['credentials_require_setup_after_import'] is True
        with tempfile.TemporaryDirectory(prefix='lqw-current-device-audit-') as tmp:
            migration=Path(tmp)/'migration.zip'
            migration.write_bytes(a.read(prefix+expected['migration']['path']))
            migrated=base.migration_audit(migration,current,expected['migration'])
        return {'path':str(path.relative_to(ROOT)),'bytes':path.stat().st_size,'sha256':base.sha(path),
          'files':len(entries)+1,'source_sha256':SOURCE,'packaged':True,'inventory_matches':True,
          'credential_scan_findings':[],'migration':migrated,'parquet_footer_input_rows':input_rows,
          'historical_capacity_baselines':capacities,'historical_capacity_source_sha256':PREVIOUS,
          'current_full_capacity_retested':False,'target_device_results':'not_tested'}
