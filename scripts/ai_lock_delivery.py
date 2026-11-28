"""Audit the AI lock repair against sealed builds and actual attended evidence."""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime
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
SOURCE = '43c101cc444863dbd1016965505f7fa87e17f38389ed7f1ecd086d9262373043'
PREVIOUS = '915dd648292e1df8faf8e20d4128a773ef6bd60cbef4b3b14b4072710ec859f3'
MANIFEST_SHA = 'adc119a283755ab0bb1a17c3a7a7c8691009ca5e0cdb73466e0da30e5c676d81'
DMG_SHA = '75596c50d5ed06853ecec2646578b0375dce8ac99fc135056bd2cecab83069e8'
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
CURRENT_BASELINES = ['ai-lock-bundle-smoke.json', 'offline-bundle-smoke.json',
    'offline-enforcement.json', 'ai-lock-fixed-app-install.json', 'ai-lock-frozen-contention.json']
REQUIRED = {'ai-lock-current-acceptance.json', 'ai-lock-budget-readback.json',
    'ai-lock-full-tests.log', 'ai-lock-contention-tests.log', 'ai-lock-reproduction-before-fix.log',
    'ai-lock-frozen-contention-first-failure.json', 'ai-lock-frozen-contention-second-failure.json',
    'strategy-semantic-frozen-check.json', 'attended-fixture-preparation.json',
    'attended-session-20261008T152334.json', 'ai-lock-ai-explanation.json',
    'attended-ai-explanation-first-block-20261008.json', 'attended-ai-explanation-retry-block-20261008.json',
    'physical-keychain-locked.json', 'physical-sleep-result.json', 'physical-reboot-result.json',
    'ai-lock-current-manual-account.json', 'ai-lock-human-observations.json',
    *CURRENT_BASELINES}

# Preserve the later passive failure and scoped metadata diagnosis verbatim.
# These are historical observations, not a substitute for a new successful read.
PERMISSION_FOLLOWUP = {
    'passive-permission-followup-53ab1ded3563402b936f8ba289f92d32.json': 'efcd6ea7b025fd923cb09f190894be24e985e8a405975171879b5ad8c99f5241',
    'keychain-metadata-696f5733bcfe48b4b62601101e61a7cc.json': 'c29ff0f8a293b058d80d7d3dc960e2a80863fcf94bc7fe2fc0bb14ddb4f5e9b8',
    'keychain-metadata-2cf0e348e49e4353a58b6de9dd678324.json': '653cff4cd60c3bf497763ebcab8ed4b9094be0385b63fd8581e41cadf3f6fa82',
}
REQUIRED.update(PERMISSION_FOLLOWUP)
REQUIRED.update({'unattended-self-test-20261009T021424.json', 'permission-only-window-20261009.json',
    'ai-explanation-selftest-submission-20261009.json', 'post-ai-passive-verification-20261009.json',
    'post-ai-backup-20261009.json', 'attended-permission-result-1c2af9aefe8f4ec99cf77ae82e61d437.json'})


def permission_followup_audit(raw):
    values = []
    for name, expected in PERMISSION_FOLLOWUP.items():
        data = raw(name)
        assert hashlib.sha256(data).hexdigest() == expected
        value = json.loads(data)
        assert value['source_sha256'] == SOURCE
        assert value['model_requests'] == value['keychain_writes'] == 0
        assert value['prompts_allowed'] is value['acl_modified'] is False
        assert value['request_count'] == 5 and value['charged_nanos'] == 4384000
        values.append(value)
    passive = values[0]
    assert passive['status'] == 'blocked' and passive['code'] == 'AI_KEYCHAIN_BLOCKED'
    assert passive['prior_attended_window_extended'] is False
    assert passive['anchor_verified_without_prompt'] is passive['key_readability_verified'] is False
    metadata = values[-1]
    assert metadata['password_bytes_requested'] is False and metadata['ledger_unchanged'] is True
    assert {item['item'] for item in metadata['items']} == {'budget_anchor', 'selected_ai_key'}
    for item in metadata['items']:
        assert item['find_status'] == item['access_metadata_status'] == item['acl_list_status'] == 0
        assert item['keychain_unlocked'] is True
        read_acls = [a for a in item['acls'] if 'ACLAuthorizationDecrypt' in a['authorization_tags']]
        assert len(read_acls) == 1 and read_acls[0]['application_list_is_null'] is False
        checks = read_acls[0]['application_identity_checks']
        assert checks and all(c['status_by_build']['current_43c'] != 0 for c in checks)
        assert any(c['status_by_build']['previous_004'] == 0 for c in checks)
        assert any(c['status_by_build']['previous_915'] == 0 for c in checks)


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
    assert sorted(k for k in old['files'] if old['files'][k] != current['files'][k]) == ['lqw/ai.py', 'lqw/ai_budget.py', 'lqw/app.py', 'lqw/drafts.py']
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



PREVIOUS_APP = '00492fdf2d19f47de93f2c053b38c0ebc3e22392bd05530c4402b5ff39b5dc01'
ORIGINAL_FIVE = 'f94efcfd110e1e12baa078a9945900b6d21f345130709f8a96f35983c48929fb'
FIRST_PERMISSION = 'attended-permission-result-ab82f0b5bc09442981b48b87112b59fa.json'
REQUIRED.add(FIRST_PERMISSION)


def previous_build_audit(raw, current):
    from scripts.local_draft_delivery import REQUIRED as previous_required
    history = lambda n: raw('pre-ai-lock-fix/' + n)
    assert hashlib.sha256(history('build-manifest.json')).hexdigest() == '5a89aba438ead1138434c6fc2e03f6a72446ead976182b9379ff298194d3b978'
    old = json.loads(history('build-manifest.json'))
    assert old['source_sha256'] == PREVIOUS_APP
    assert sorted(k for k in old['files'] if old['files'][k] != current['files'][k]) == ['lqw/ai.py','lqw/ai_budget.py']
    assert old['frontend_files'] == current['frontend_files']
    assert hashlib.sha256(history('SOURCE-FILES.json')).hexdigest() == '99d05ee116cf6eeceddad0282875724b0763d1fa9a46446412e9a8c1c45f6e18'
    assert hashlib.sha256(history('final-delivery-audit-004.json')).hexdigest() == 'ab0e7d3d5d32551cbd5c49f468dedda5330e21d2de318bd49a68579bd1c3412f'
    sealed = json.loads(history('SOURCE-FILES.json'))
    for name in previous_required:
        assert hashlib.sha256(history(name)).hexdigest() == sealed['evidence/round2/'+name]['sha256'], name
    return old


def check_claims(claim, ledger):
    assert claim['source_sha256'] == SOURCE and claim['app_manifest_sha256'] == MANIFEST_SHA
    assert claim['production_files_changed'] == ['lqw/ai.py','lqw/ai_budget.py']
    assert claim['current_backend_tests'] == 739 and claim['current_subtests'] == 73
    assert claim['current_contention_checks'] == 12 and claim['native_contention_probes'] == 4
    assert claim['all_primary_pages_verified'] is claim['automated_browser_observation'] is False
    assert claim['current_full_capacity_retested'] is claim['current_physical_tests_passed'] is False
    assert claim['new_independent_reviewer'] is claim['notarized'] is False
    assert claim['previous_reboot_passed_source_sha256'] == PREVIOUS_APP
    assert claim['keychain_lock_unlock'] == 'blocked_not_performed'
    assert claim['sleep_deadline_crossing'] == 'not_covered_task_expired_before_sleep'
    assert claim['historical_ai_strategy_status'] == 'saved_with_unresolved_item_preserved'
    assert claim['request_limit'] == ledger['policy']['max_requests'] == 50
    assert claim['money_limit_nanos'] == ledger['policy']['limit_nanos'] == 10_000_000_000
    assert ledger['policy']['closed'] is False
    assert digest(ledger['attempts'][:5]) == ORIGINAL_FIVE
    assert claim['request_count'] == len(ledger['attempts'])
    assert claim['charged_nanos'] == sum(x['charged_nanos'] for x in ledger['attempts'])
    assert claim['new_model_requests'] == len(ledger['attempts']) - 5
    if claim['current_ai_explanation_status'] in {'not_sent_permission_blocked','not_sent_waiting_for_manual_submit'}:
        assert claim['request_count'] == 5 and claim['charged_nanos'] == 4384000
        assert claim['current_permission_status'] == ('blocked' if claim['current_ai_explanation_status']=='not_sent_permission_blocked' else 'permission_access_ready')
    else:
        assert claim['current_ai_explanation_status'] in {'saved_and_verified','saved_and_backend_verified_ui_pending'}
        assert claim['current_permission_status'] == 'permission_access_ready'
        assert claim['request_count'] == 6 and claim['new_model_requests'] == 1
        assert ledger['attempts'][-1]['purpose'] == 'synthetic_explanation'
        assert ledger['attempts'][-1]['status'] == 'validated'
        assert 4384000 < claim['charged_nanos'] < 10_000_000_000


def physical_history_audit(doc):
    locked, sleep, reboot = (doc('physical-'+name+'.json') for name in
        ('keychain-locked','sleep-result','reboot-result'))
    assert all(v['source_sha256'] == PREVIOUS_APP for v in (locked,sleep,reboot))
    assert locked['status'] == 'blocked' and locked['metadata']['unlocked'] is True and 'reads' not in locked
    assert sleep['status'] == 'failed' and sleep['os_sleep_crossed_task_deadline'] is False
    assert sleep['task']['status'] == 'interrupted' and sleep['settings_restored'] is True
    assert reboot['status'] == 'passed' and reboot['boot_time_changed'] is True
    assert reboot['before_boot_time'] != reboot['after_boot_time']
    assert reboot['task']['status'] == 'interrupted' and reboot['task']['result'] is None
    assert reboot['matching_task_ids'] == [reboot['task']['id']]
    for report in (sleep,reboot):
        assert report['prior_documents_preserved'] is report['prior_files_preserved'] is True
        assert report['task_not_duplicated'] is report['budget_unchanged'] is report['settings_restored'] is True
        assert report['model_requests'] == 0 and report['agent_os_action_performed'] is False


def permission_audit(value, claim, window):
    assert value['source_sha256'] == SOURCE and value['app_manifest_sha256'] == MANIFEST_SHA
    assert value['status'] == claim['current_permission_status']
    assert window['scope'] == 'current_app_two_keychain_reads_only'
    assert window['user_statement'] == '我现在可以给你系统许可，我最多在完成这个动作之后就会离开电脑。'
    assert window['user_confirmation_reference'] == value['user_confirmation_reference'] == 'user-20261009-present-permission-only'
    assert window['physical_tests_authorized_by_this_window'] is window['general_attended_plan_extended'] is False
    assert value['window_start'] == window['started_at_utc'] == '2026-10-09T02:17:35.530229+00:00'
    assert value['window_end'] == window['maximum_end_at_utc'] == '2026-10-09T02:23:35.530229+00:00'
    assert datetime.fromisoformat(value['window_start']) <= datetime.fromisoformat(value['started_at_utc']) < datetime.fromisoformat(value['ended_at_utc']) <= datetime.fromisoformat(value['window_end'])
    assert value['model_requests'] == value['keychain_writes'] == 0
    assert value['acl_modified'] is value['model_features_tested'] is value['web_interaction_tested'] is False
    if value['status'] == 'permission_access_ready':
        assert value['fresh_process_passive_checks'] == 2
        assert value['anchor_verified_without_prompt'] is value['key_readability_verified'] is value['ledger_unchanged'] is True
        assert value['request_count'] == 5 and value['charged_nanos'] == 4384000
    else:
        assert value['code'] == 'AI_KEYCHAIN_TIMEOUT'
        assert value['anchor_verified_without_prompt'] is value['key_readability_verified'] is False


def ai_explanation_audit(explain, claim, ledger, store, current, doc):
    assert explain['source_sha256'] == SOURCE and explain['status'] == claim['current_ai_explanation_status']
    assert explain['automated_browser_observation'] is explain['model_output_executed'] is False
    blocked_ids = ['task-2706bfa9b3ea4a0d8a7c5e567f3684ce','task-197fa22c7bd5473ab57e6279e7e01eac']
    for identity in blocked_ids:
        task = store.task(identity)
        assert task['status'] == 'blocked' and task['error']['code'] == 'AI_BUSY' and task['result'] is None
    if explain['status'] in {'not_sent_permission_blocked','not_sent_waiting_for_manual_submit'}:
        assert explain['new_model_requests'] == 0 and explain['result'] is None
        assert len([t for t in store.tasks() if t['kind'] == 'ai']) == 3
        return
    task, result, preview, attempt = (explain[k] for k in ('task','result','preview','attempt'))
    assert task == store.task(task['id']) and task['status'] == 'succeeded'
    assert result == store.get_document(result['id']) and result['provenance'] == current
    assert preview == store.get_document(preview['id'])
    assert task['payload']['preview_id'] == result['preview_id'] == preview['id']
    assert result['run_id'] == preview['run_id']
    assert attempt == ledger['attempts'][-1] and result['ai_attempt_id'] == attempt['id']
    from lqw.ai_workflow import approved_explanation
    expected = approved_explanation(store, result['run_id'])
    assert digest(expected) == preview['external_payload_sha256']
    payload={'model':'deepseek-flash','messages':preview['messages'],'thinking':{'type':'disabled'},
             'max_tokens':2048,'response_format':{'type':'json_object'},'stream':False}
    assert digest(payload) == attempt['payload_sha256'] == result['payload_sha256']
    assert result['status'] == 'completed' and result['evidence'] == 'synthetic'
    assert result['observations'] and result['limitations']
    for observation in result['observations']:
        assert observation['value'] == expected['synthetic_summary']['metrics'][observation['metric']]
    if explain['status'] == 'saved_and_verified':
        assert explain['refresh_readback_verified'] is True
        assert explain['human_observation'] and explain['human_refresh_observation']
    else:
        assert explain['status'] == 'saved_and_backend_verified_ui_pending'
        assert explain['refresh_readback_verified'] is False
        assert explain['human_observation'] is explain['human_refresh_observation'] is None
        assert explain['backend_readback_verified'] is True
        assert explain['execution_mode'] == 'fixed_native_worker_backend_selftest'
        submission=doc('ai-explanation-selftest-submission-20261009.json')
        scope=doc('unattended-self-test-20261009T021424.json')
        assert scope['scope']=='unattended_self_test' and scope['user_at_computer'] is False
        assert scope['user_statement']=='我不会在电脑前，但我可以给你授权 120 分钟进行自测。'
        assert scope['window_start']=='2026-10-09T02:14:24+00:00' and scope['window_end']=='2026-10-09T04:14:24+00:00'
        assert scope['attended_permission_window_extended'] is False
        assert submission['user_confirmation_reference']==scope['user_confirmation_reference']
        assert submission['status']=='queued_once' and submission['task_id']==task['id']
        assert submission['preview_id']==preview['id'] and submission['run_id']==result['run_id']
        assert submission['source_sha256']==SOURCE
        assert submission['web_page_accessed'] is submission['ui_submission_or_refresh_observed'] is False
        assert submission['automatic_provider_retry'] is submission['automatic_adoption'] is False
        assert submission['new_external_content'] is False
        assert submission['external_preview']==expected and submission['external_payload_sha256']==digest(expected)
        assert {s['task_id'] for s in submission['prior_user_submissions']}==set(blocked_ids)
        for old in submission['prior_user_submissions']:
            assert old['external_content_identical'] is True
            assert store.task(old['task_id'])['payload']['preview_id']==old['preview_id']
            assert store.get_document(old['preview_id'])['external_payload_sha256']==digest(expected)
            assert store.get_document(old['preview_id'])['messages']==expected['messages']
        assert datetime.fromisoformat(scope['window_start']) <= datetime.fromisoformat(submission['submitted_at_utc']) <= datetime.fromisoformat(attempt['finished_at']) <= datetime.fromisoformat(scope['window_end'])
        assert len([t for t in store.tasks() if t['kind']=='ai'])==4
        passive=doc('post-ai-passive-verification-20261009.json')
        assert passive['source_sha256']==SOURCE and passive['status']=='passed'
        assert passive['anchor_matches_current_ledger'] is passive['selected_key_readable_without_prompt'] is passive['ledger_unchanged'] is True
        assert passive['prompts_allowed'] is False and passive['model_requests']==passive['keychain_writes']==0
        assert passive['request_count']==6 and passive['charged_nanos']==claim['charged_nanos']
        assert passive['ledger_sha256']==doc('ai-lock-budget-readback.json')['ledger_sha256']
        backup=doc('post-ai-backup-20261009.json')
        assert backup['status']=='passed' and backup['source_sha256']==SOURCE
        assert backup['task']==store.task(backup['task_id']) and backup['task']['status']=='succeeded'
        assert backup['export']==backup['task']['result'] and backup['export']['source_build_manifest']==current
        assert backup['bytes_and_sha256_match'] is backup['saved_ai_result_preserved'] is True
        assert backup['saved_ai_result_id']==result['id']
        assert backup['exported_automatic_features_disabled'] is backup['budget_directory_not_exported'] is True
        path=Path(backup['export']['path'])
        assert path.stat().st_size==backup['export']['bytes'] and base.sha(path)==backup['export']['sha256']
        with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory(prefix='lqw-ai-backup-audit-') as temporary:
            payload=archive.read('workspace.sqlite3')
            assert hashlib.sha256(payload).hexdigest()==backup['exported_database_sha256']
            dbpath=Path(temporary)/'workspace.sqlite3';dbpath.write_bytes(payload)
            with sqlite3.connect(dbpath.as_uri()+'?mode=ro',uri=True) as db:
                db.execute('PRAGMA trusted_schema=OFF')
                row=db.execute('SELECT payload,payload_sha256 FROM documents WHERE id=?',(result['id'],)).fetchone()
            assert row and digest(json.loads(row[0]))==row[1]==backup['saved_ai_result_sha256']
            saved=json.loads(row[0])
            assert saved['task_id']==result['task_id'] and saved['observations']==result['observations']


def evidence_audit(archive, prefix, entries):
    assert {'evidence/round2/'+n for n in REQUIRED} <= set(entries)
    raw=lambda n:archive.read(prefix+'evidence/round2/'+n)
    doc=lambda n:json.loads(raw(n))
    current=manifest()
    assert archive.read(prefix+'evidence/build-manifest.json') == (ROOT/'evidence/build-manifest.json').read_bytes()
    assert base.sha(ROOT/'evidence/build-manifest.json') == MANIFEST_SHA
    old=history_audit(lambda n:raw('pre-local-draft-fix/'+n),current)
    previous=previous_build_audit(raw,current)
    claim=doc('ai-lock-current-acceptance.json')
    record=doc('ai-lock-budget-readback.json');ledger=record['ledger']
    check_claims(claim,ledger)
    assert record['export_representation_sha256'] == digest(ledger)
    original=deepcopy(ledger);amendment=original['policy']['request_limit_amendment']
    assert 'authorization' not in amendment
    amendment['authorization']=amendment.pop('user_confirmation_reference')
    from lqw.ai_budget import REQUEST_LIMIT_AUTHORIZATION
    assert amendment['authorization']==REQUEST_LIMIT_AUTHORIZATION
    assert digest(original)==record['ledger_sha256']
    from scripts.attended_permissions import PLAN,read_ledger
    assert read_ledger(read(PLAN))==original
    for name, expected in claim['evidence'].items():
        assert hashlib.sha256(raw(name)).hexdigest()==expected,name
    assert REQUIRED-{'ai-lock-current-acceptance.json'} <= set(claim['evidence'])
    assert claim['permission_report'] in claim['evidence']
    permission_followup_audit(raw)
    assert b'739 passed, 1 warning, 73 subtests passed' in raw('ai-lock-full-tests.log')
    assert b'12 passed' in raw('ai-lock-contention-tests.log')
    assert b'AI_BUSY' in raw('ai-lock-reproduction-before-fix.log')
    for name in ('ai-lock-bundle-smoke.json','offline-bundle-smoke.json'): check_smoke(doc(name),current)
    off=doc('offline-enforcement.json')
    assert off['status']=='passed' and off['source_sha256']==SOURCE
    assert off['network_probe']['network_permission_denied'] is True
    assert off['system_network_settings_changed'] is off['physical_network_disconnected'] is False
    frozen=doc('ai-lock-frozen-contention.json')
    assert frozen['status']=='passed' and frozen['source_sha256']==SOURCE and len(frozen['frozen_probes'])==4
    assert frozen['real_model_requests']==0 and 'deny network*' in frozen['os_network_policy']
    for probe in frozen['frozen_probes']:
        assert probe['status']=='passed' and probe['provenance']==current and probe['packaged'] is True
        assert probe['mock_http_requests']==probe['fake_budget_request_count']==1
        assert probe['local_lock_conflicts']>=1 and probe['real_keychain_used'] is False
    for name in ('first','second'): assert doc('ai-lock-frozen-contention-'+name+'-failure.json')['status']=='failed'
    install=doc('ai-lock-fixed-app-install.json')
    assert install['status']=='installed_verified' and install['source_sha256']==SOURCE
    for key in ('built_staged_installed_equal','signature_verified','three_way_file_inventory_equal','readonly_mount','volume_detached','prior_records_and_budget_unchanged'):
        assert install[key] is True,key
    assert install['app_manifest_sha256']==MANIFEST_SHA and install['dmg_sha256']==DMG_SHA
    assert base.sha(ROOT/'dist/Local-Quant-Workbench-0.2.0-arm64.dmg')==DMG_SHA
    assert base.sha(Path(install['app_path'])/'Contents/MacOS/LocalQuantWorkbench')==install['executable_sha256']
    permission_audit(doc(claim['permission_report']),claim,doc('permission-only-window-20261009.json'))
    failed=doc(FIRST_PERMISSION)
    assert failed['status']=='blocked' and failed['code']=='AI_KEYCHAIN_TIMEOUT' and failed['model_requests']==0
    failed_again=doc('attended-permission-result-1c2af9aefe8f4ec99cf77ae82e61d437.json')
    assert failed_again['status']=='blocked' and failed_again['code']=='AI_KEYCHAIN_TIMEOUT' and failed_again['model_requests']==0
    physical_history_audit(doc)
    fixture=doc('attended-fixture-preparation.json');store=Store(Path(fixture['workspace']))
    assert fixture['source_sha256']==fixture['manual_run_source_sha256']==SOURCE
    manual=doc('ai-lock-current-manual-account.json')
    assert manual['status']=='passed' and manual['source_sha256']==SOURCE
    assert manual['new_run_id']==fixture['manual_run_id'] and manual['old_and_new_results_equal'] is True
    fresh=store.get_document(manual['new_run_id']);older=store.get_document(manual['old_run_id'])
    assert fresh['provenance']==current and older['provenance']==previous
    assert digest(fresh['result'])==digest(older['result'])==manual['result_sha256']
    assert manual['replay']['exact_match'] is True and manual['replay']['difference_count']==0
    assert store.meta('settings')['schedule_enabled'] is store.meta('settings')['ai_enabled'] is False
    assert not any(t['status'] in {'queued','running'} for t in store.tasks())
    prior_ai=doc('pre-ai-lock-fix/local-draft-current-ai-strategy.json')
    assert prior_ai['result']['provenance']==previous and prior_ai['result']==store.get_document(prior_ai['result_id'])
    assert prior_ai['attempt']==ledger['attempts'][4]
    assert prior_ai['result']['unresolved'] and prior_ai['ready_for_adoption'] is False
    assert prior_ai['refresh_readback_human_observation']=='历史草稿能重开'
    ai_explanation_audit(doc('ai-lock-ai-explanation.json'),claim,ledger,store,current,doc)
    semantic=doc('strategy-semantic-frozen-check.json')
    assert semantic['status']=='passed' and semantic['source_sha256']==SOURCE and semantic['signals_checked']==1305
    actual=Store(Path(semantic['workspace'])).get_document(semantic['run_id'])
    assert actual['provenance']==current and digest(actual['result'])==semantic['result_sha256']
    return {k:v for k,v in claim.items() if k!='evidence'}

def package_device():
    from scripts.package_second_mac import checked_inputs, checked_capacity
    current = manifest()
    old = history_audit(lambda n:(EV/'pre-local-draft-fix'/n).read_bytes(),current)
    kit = ROOT / 'second-mac-kit-v0.2'
    inputs = checked_inputs(kit)
    baseline = read(EV/'ai-lock-bundle-smoke.json')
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
    expected={'schema':'lqw-second-mac-v0.2-ai-lock-fix',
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
        for name in ('ai-lock-bundle-smoke.json','offline-bundle-smoke.json'):
            check_smoke(json.loads(a.read(prefix+'local-baseline/'+name)),current)
        baseline=json.loads(a.read(prefix+'local-baseline/ai-lock-bundle-smoke.json'))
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
