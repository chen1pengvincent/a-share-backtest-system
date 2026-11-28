"""One authorized backend self-test, using the fixed app's existing native worker.

No browser or HTTP control of the UI. Reuses exactly the synthetic external
content previously submitted by the user; this does not prove UI observation.
The persisted receipt prevents accidental repeated submission of this test.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.attended_permissions import PLAN, SOURCE, read_ledger, verify_fixed_app
from lqw.ai_workflow import approved_explanation, create_preview
from lqw.store import Store, digest


def main():
    ev = ROOT / 'evidence/round2'
    receipt = ev / 'ai-explanation-selftest-submission-20261009.json'
    if receipt.exists():
        raise RuntimeError('This self-test already has a receipt; inspect it, do not resend.')
    now = datetime.now(timezone.utc)
    authorization = json.loads((ev / 'unattended-self-test-20261009T021424.json').read_text())
    assert authorization['scope'] == 'unattended_self_test'
    assert datetime.fromisoformat(authorization['window_start']) <= now < datetime.fromisoformat(authorization['window_end'])
    verify_fixed_app()
    permission = json.loads((ROOT / '.acceptance-state/permission-last-attempt.json').read_text())
    assert permission['source_sha256'] == SOURCE and permission['status'] == 'permission_access_ready'
    assert permission['fresh_process_passive_checks'] == 2
    ledger = read_ledger(json.loads(PLAN.read_text()))
    assert len(ledger['attempts']) == 5 and sum(x['charged_nanos'] for x in ledger['attempts']) == 4384000
    fixture = json.loads((ev / 'attended-fixture-preparation.json').read_text())
    assert fixture['manual_run_source_sha256'] == SOURCE
    store = Store(fixture['workspace'])
    assert not any(t['status'] in {'queued', 'running'} for t in store.tasks())
    preview = approved_explanation(store, fixture['manual_run_id'])
    prior_submissions = []
    for identity in ('task-2706bfa9b3ea4a0d8a7c5e567f3684ce', 'task-197fa22c7bd5473ab57e6279e7e01eac'):
        task = store.task(identity)
        old = store.get_document(task['payload']['preview_id'])
        assert task['status'] == 'blocked' and task['error']['code'] == 'AI_BUSY'
        assert old['external_payload_sha256'] == digest(preview) and old['messages'] == preview['messages']
        prior_submissions.append({'task_id': identity, 'preview_id': old['id'], 'external_content_identical': True})
    report = {'schema': 'lqw-authorized-ai-backend-selftest-v1', 'status': 'prepared_not_submitted',
              'prepared_at_utc': now.isoformat(), 'source_sha256': SOURCE,
              'execution_mode': 'fixed_native_worker_backend_selftest',
              'user_confirmation_reference': authorization['user_confirmation_reference'],
              'prior_user_submissions': prior_submissions, 'new_external_content': False,
              'web_page_accessed': False, 'ui_submission_or_refresh_observed': False,
              'permission_report': 'attended-permission-result-c68ceed8819a4ba4ba7a343588229400.json',
              'before_ledger_sha256': digest(ledger), 'request_count_before': 5,
              'charged_nanos_before': 4384000, 'run_id': fixture['manual_run_id'],
              'external_preview': preview, 'external_payload_sha256': digest(preview),
              'automatic_provider_retry': False, 'automatic_adoption': False}
    # Persist the scope and exact outbound content before creating a runnable task.
    with receipt.open('x') as stream:
        stream.write(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    saved = create_preview(store, {'purpose': 'synthetic_explanation', 'run_id': fixture['manual_run_id']})
    assert saved['external_payload_sha256'] == report['external_payload_sha256']
    report.update(preview_id=saved['id'], status='preview_saved_not_submitted')
    receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    # Same idempotency contract used by the app's explicit submission endpoint.
    # The already-running signed worker performs the actual price/budget/key
    # checks, provider call, validation, and publication.
    task = store.enqueue('ai', {'preview_id': saved['id']}, 'ai-preview-' + saved['id'])
    report.update(status='queued_once', task_id=task['id'], submitted_at_utc=datetime.now(timezone.utc).isoformat())
    receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'task_id': task['id'], 'preview_id': saved['id'],
                      'external_payload_sha256': report['external_payload_sha256']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
