"""Exercise frozen worker failure paths in a new isolated synthetic workspace.

The source driver only queues known tasks, observes durable state, and controls
processes it started. Every task is executed by the chosen .app --worker/--task.
There are no network, credential, Keychain, machine-sleep or external-code tasks.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from lqw.store import Store

TERMINAL = {'succeeded', 'failed', 'blocked', 'cancelled', 'interrupted'}


def sleeper_source(marker: Path):
    # This exact, local fixture is the only Python strategy authored by the
    # driver. The engine compiles it inside the frozen task child, not here.
    return (
        'import json, os, sys, time\n'
        'from pathlib import Path\n'
        'class RecoverySleepStrategy:\n'
        '    def on_close(self, context):\n'
        f'        Path({str(marker)!r}).write_text(json.dumps({{"pid": os.getpid(), "ppid": os.getppid(), "pgid": os.getpgrp(), "packaged": bool(getattr(sys, "frozen", False)), "executable": sys.executable, "argv": sys.argv, "monotonic": time.monotonic()}}))\n'
        '        time.sleep(30)\n'
        '        return TargetPortfolio({}, rebalance=False)\n'
        'def create_strategy(parameters):\n'
        '    return RecoverySleepStrategy()\n'
    )


class RecoverySmoke:
    def __init__(self, app, report):
        self.app = app.resolve()
        self.executable = self.app / 'Contents/MacOS/LocalQuantWorkbench'
        if not self.executable.is_file():
            raise ValueError('Specified frozen application executable is absent')
        self.report = report.resolve()
        self.base = ROOT / 'workspaces' / ('冻结恢复验证-' + uuid.uuid4().hex[:10])
        self.workspace = self.base / 'workspace'
        self.store = Store(self.workspace)
        self.fixtures = self.workspace / 'recovery-fixtures'
        self.fixtures.mkdir(mode=0o700)
        self.logs = self.base / 'process-logs'
        self.logs.mkdir(mode=0o700)
        self.processes = []
        self.children = {}
        self.source_sha = build_identity()['source_sha256']
        manifests = [path for path in (self.app / 'Contents/Resources/build-manifest.json',
                     self.app / 'Contents/Frameworks/build-manifest.json',
                     self.app / 'Contents/MacOS/_internal/build-manifest.json') if path.is_file()]
        if not manifests:
            raise AssertionError('The specified app has no readable bundled build manifest')
        package_identity = json.loads(manifests[0].read_text())
        if package_identity.get('packaged') is not True or package_identity.get('source_sha256') != self.source_sha:
            raise AssertionError('Package manifest does not match the acceptance source identity')
        self.package_manifest = manifests[0]
        self.env = {key: value for key, value in os.environ.items() if key in {'HOME', 'TMPDIR', 'LANG', 'USER', 'LOGNAME'}}
        self.env['PATH'] = '/usr/bin:/bin:/usr/sbin:/sbin'
        self.evidence = {
            'schema_version': 'lqw-frozen-recovery-smoke-v1', 'status': 'running', 'app': str(self.app),
            'workspace': str(self.workspace), 'expected_source_sha256': self.source_sha,
            'package_manifest': str(manifests[0]), 'package_source_sha256': package_identity['source_sha256'],
            'network_tasks': False, 'credential_access_requested': False, 'machine_sleep_tested': False,
            'physical_clean_machine': False, 'second_mac': False,
            'task_execution': 'specified_frozen_app_worker_and_its_frozen_task_children',
            'driver_scope': 'queue_and_observe_only_no_source_task_execution', 'steps': [], 'checks': []}
        self.save()

    def save(self):
        self.report.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.report.with_suffix(self.report.suffix + '.tmp')
        temporary.write_text(json.dumps(self.evidence, ensure_ascii=False, indent=2) + '\n')
        temporary.replace(self.report)

    def add_check(self, name, **values):
        self.evidence['checks'].append({'name': name, **values})
        self.save()

    def launch(self, label):
        command = [str(self.executable), '--workspace', str(self.workspace), '--worker', '--once', '--no-browser']
        log = self.logs / (str(len(self.evidence['steps'])) + '-' + label + '.log')
        with log.open('wb') as stream:
            process = subprocess.Popen(command, cwd='/private/tmp', env=self.env,
                stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        entry = {'label': label, 'pid': process.pid, 'command': command, 'log': str(log), 'started_monotonic': time.monotonic()}
        self.evidence['steps'].append(entry)
        self.processes.append((process, entry))
        self.save()
        return process, entry

    def finish(self, process, entry, timeout=30):
        process.wait(timeout=timeout)
        entry.update(exit_code=process.returncode, seconds=round(time.monotonic() - entry['started_monotonic'], 3))
        self.save()
        return process.returncode

    def once(self, label, timeout=30):
        process, entry = self.launch(label)
        self.finish(process, entry, timeout=timeout)
        return entry

    def set_timeout(self, seconds):
        settings = self.store.meta('settings')
        settings.update(timeout_seconds=seconds, schedule_enabled=False, ai_enabled=False)
        self.store.set_meta('settings', settings)

    def successful(self, label, kind, payload):
        task = self.store.enqueue(kind, payload)
        step = self.once(label, timeout=60)
        current = self.store.task(task['id'])
        step.update(task_id=task['id'], task_kind=kind, task_status=current['status'])
        self.save()
        if step['exit_code'] != 0 or current['status'] != 'succeeded':
            raise AssertionError(label + ': frozen task did not succeed')
        if kind == 'backtest':
            document = self.store.get_document(current['result_id'])
            provenance = document['provenance']
            if provenance.get('packaged') is not True or provenance.get('source_sha256') != self.source_sha:
                raise AssertionError('Frozen provenance does not match the current acceptance source')
            self.add_check(label, status='passed', task_id=task['id'], run_id=document['id'],
                packaged=True, source_sha256=provenance['source_sha256'], evidence=document['evidence'])
        return current

    def slow_task(self, label, timeout):
        self.set_timeout(timeout)
        marker = self.fixtures / (label + '-' + uuid.uuid4().hex + '.json')
        source = sleeper_source(marker)
        ast.parse(source)
        strategy = self.store.add_document('strategy', {'fixture': 'trusted_synthetic_recovery_sleeper',
            'spec': {'strategy': {'kind': 'python', 'source': source, 'trusted_code_ack': True,
                'price_basis': 'raw', 'warmup': 0, 'history_window': 1, 'required_fields': ['close'],
                'availability': 'after_publication', 'universe': ['DEMO_SH']}}})
        task = self.store.enqueue('backtest', {'strategy_id': strategy['id'], 'snapshot_id': self.snapshot_id,
                                              'parameters': {'start_date': '2012-01-02', 'end_date': '2012-01-03'}})
        return task, marker

    def started(self, task, marker, process, timeout=12):
        deadline = time.monotonic() + timeout
        while not marker.exists():
            if process.poll() is not None or time.monotonic() >= deadline:
                raise AssertionError('The frozen task did not reach the trusted sleeper marker')
            time.sleep(0.05)
        value = json.loads(marker.read_text())
        if (value.get('packaged') is not True or Path(value['executable']).resolve() != self.executable.resolve()
                or '--task' not in value['argv'] or task['id'] not in value['argv']
                or type(value['pid']) is not int or value['pid'] <= 0 or value['pgid'] != value['pid']
                or value.get('ppid') != process.pid):
            raise AssertionError('Sleeper marker is not from the expected isolated frozen task')
        if self.store.task(task['id'])['status'] != 'running':
            raise AssertionError('A started sleeper must still be running')
        self.children[value['pid']] = value
        return value

    def assert_failed_without_run(self, task, expected, code=None):
        current = self.store.task(task['id'])
        linked = [row['id'] for row in self.store.iter_documents('run') if row.get('task_id') == task['id']]
        if current['status'] != expected or current.get('result') is not None or linked:
            raise AssertionError('Interrupted/cancelled/invalid task acquired a successful result')
        if code is not None and (current.get('error') or {}).get('code') != code:
            raise AssertionError('Task ended with the wrong controlled failure category')
        return {'task_id': task['id'], 'status': current['status'], 'error_code': (current.get('error') or {}).get('code'),
                'successful_run_ids': linked, 'result_is_null': current.get('result') is None}

    @staticmethod
    def assert_child_stopped(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        raise AssertionError('The frozen task process is still present after its supervisor reported completion')

    def run(self):
        self.set_timeout(60)
        demo = self.successful('frozen_demo', 'demo', {})
        self.snapshot_id = demo['result']['snapshot_id']
        self.strategy_id = demo['result']['strategy_ids'][0]
        reference_payload = {'snapshot_id': self.snapshot_id, 'strategy_id': self.strategy_id,
                             'parameters': {'start_date': '2012-01-02', 'end_date': '2012-01-10'}}
        reference = self.successful('normal_packaged_reference', 'backtest', reference_payload)
        self.evidence['reference_run_id'] = reference['result_id']

        task, marker = self.slow_task('cancel', 30)
        process, entry = self.launch('cancel_owner')
        child = self.started(task, marker, process)
        owner = self.store.meta('worker_status')
        sentinel = self.store.enqueue('daily', {})
        duplicate = self.once('duplicate_worker_during_live_task')
        unchanged = self.store.meta('worker_status') == owner and self.store.task(task['id'])['status'] == 'running'
        queued = self.store.task(sentinel['id'])['status'] == 'queued'
        if duplicate['exit_code'] != 2 or not unchanged or not queued or process.poll() is not None:
            raise AssertionError('Duplicate frozen worker reclaimed an owned task or queue')
        self.add_check('duplicate_worker_lock', status='passed', original_worker=owner,
            replacement_exit_code=duplicate['exit_code'], original_task_still_running=True,
            sentinel_task_id=sentinel['id'], sentinel_remained_queued=True,
            note='Both WorkerBusy exit code 2 and unchanged owner/task state are required')
        self.store.cancel(sentinel['id'])
        self.store.cancel(task['id'])
        self.finish(process, entry, timeout=12)
        if entry['exit_code'] != 0:
            raise AssertionError('The cancel supervisor did not finish cleanly')
        stopped = self.assert_child_stopped(child['pid'])
        self.add_check('running_task_cancel', **self.assert_failed_without_run(task, 'cancelled'),
                       child_pid=child['pid'], child_stopped=stopped, worker_exit_code=entry['exit_code'])
        self.children.pop(child['pid'], None)

        task, marker = self.slow_task('timeout', 5)
        process, entry = self.launch('hard_timeout_owner')
        child = self.started(task, marker, process)
        self.finish(process, entry, timeout=12)
        if entry['exit_code'] != 0:
            raise AssertionError('The timeout supervisor did not finish cleanly')
        stopped = self.assert_child_stopped(child['pid'])
        self.add_check('hard_timeout', **self.assert_failed_without_run(task, 'interrupted', 'TASK_TIMEOUT'),
                       configured_seconds=5, child_pid=child['pid'], child_stopped=stopped, worker_exit_code=entry['exit_code'])
        self.children.pop(child['pid'], None)

        task, marker = self.slow_task('orphan', 8)
        process, entry = self.launch('crash_owner')
        child = self.started(task, marker, process)
        original_task = self.store.task(task['id'])
        process.kill()  # Only the supervisor started above; child retains the inherited lock.
        self.finish(process, entry, timeout=5)
        sentinel = self.store.enqueue('daily', {})
        replacement = self.once('replacement_while_orphan_holds_lock')
        if replacement['exit_code'] != 2 or self.store.task(task['id'])['status'] != 'running' or self.store.task(sentinel['id'])['status'] != 'queued':
            raise AssertionError('Replacement reclaimed a live orphan task')
        self.add_check('orphan_retains_lock', status='passed', task_id=task['id'], child_pid=child['pid'],
            killed_supervisor_pid=process.pid, supervisor_exit_code=entry['exit_code'],
            replacement_exit_code=replacement['exit_code'], task_remained_running=True, sentinel_remained_queued=True)
        self.store.cancel(sentinel['id'])
        deadline = time.monotonic() + 18
        attempts = 0
        while self.store.task(task['id'])['status'] == 'running':
            if time.monotonic() >= deadline:
                raise AssertionError('Orphan did not release its inherited lock at its own OS deadline')
            time.sleep(1)
            attempt = self.once('restart_after_orphan_deadline-' + str(attempts), timeout=8)
            if attempt['exit_code'] not in {0, 2}:
                raise AssertionError('Recovery worker ended outside the clean/busy exit contract')
            attempts += 1
        recovered = self.assert_failed_without_run(task, 'interrupted')
        current = self.store.task(task['id'])
        if current['started_at'] != original_task['started_at'] or current['worker_id'] != original_task['worker_id']:
            raise AssertionError('Recovery replayed the interrupted task instead of preserving it')
        stopped = self.assert_child_stopped(child['pid'])
        self.add_check('crash_recovery_without_replay', **recovered, restart_attempts=attempts,
                       original_start_and_worker_retained=True, child_pid=child['pid'], child_stopped=stopped)
        self.children.pop(child['pid'], None)
        self.set_timeout(60)
        self.successful('normal_reference_after_restart', 'backtest', reference_payload)
        self.assert_failed_without_run(task, 'interrupted')

        exported = self.successful('export_for_corruption_fixture', 'export', {})
        source_archive = Path(exported['result']['path'])
        damaged = self.fixtures / 'corrupted-copy.lqw.zip'
        with zipfile.ZipFile(source_archive) as original, zipfile.ZipFile(damaged, 'x', compression=zipfile.ZIP_DEFLATED) as altered:
            chosen = next(name for name in original.namelist() if name.endswith('.sqlite3'))
            for item in original.infolist():
                raw = original.read(item.filename)
                if item.filename == chosen:
                    raw += b'\ncontrolled recovery corruption fixture\n'
                altered.writestr(item, raw)
        before = sorted(path.name for path in self.base.iterdir() if path.is_dir())
        task = self.store.enqueue('import', {'path': str(damaged)})
        rejected = self.once('reject_corrupted_import', timeout=30)
        if rejected['exit_code'] != 0:
            raise AssertionError('The corrupt-import supervisor did not finish cleanly')
        rejection = self.assert_failed_without_run(task, 'failed', 'TASK_VALIDATION_FAILED')
        after = sorted(path.name for path in self.base.iterdir() if path.is_dir())
        if before != after:
            raise AssertionError('A corrupted archive published a new workspace or left an import directory')
        self.add_check('corrupted_import_refused', **rejection, damaged_member=chosen,
            original_archive_sha256=hashlib.sha256(source_archive.read_bytes()).hexdigest(),
            corrupted_archive_sha256=hashlib.sha256(damaged.read_bytes()).hexdigest(), no_new_workspace=True)
        if self.store.meta('settings')['schedule_enabled'] or self.store.meta('settings')['ai_enabled']:
            raise AssertionError('Recovery acceptance enabled unattended work')
        final_source = build_identity()['source_sha256']
        final_package = json.loads(self.package_manifest.read_text())
        reference_provenance = self.store.get_document(self.evidence['reference_run_id'])['provenance']
        if (final_source != self.source_sha or final_package.get('source_sha256') != self.source_sha
                or final_package.get('packaged') is not True
                or reference_provenance.get('source_sha256') != self.source_sha
                or reference_provenance.get('packaged') is not True):
            raise AssertionError('Source, frozen manifest or normal-run provenance changed during acceptance')
        self.add_check('final_source_package_run_identity', status='passed', source_sha256=final_source,
            package_source_sha256=final_package['source_sha256'],
            run_source_sha256=reference_provenance['source_sha256'],
            all_three_equal=True, reference_run_packaged=True)
        self.evidence.update(status='passed', actual_network_tasks=0, actual_keychain_tasks=0,
            source_code_task_execution=False, schedule_enabled=False, ai_enabled=False,
            remaining_running_tasks=[row['id'] for row in self.store.tasks() if row['status'] == 'running'])
        if self.evidence['remaining_running_tasks']:
            raise AssertionError('Recovery acceptance left running tasks')
        self.save()

    def cleanup(self):
        # Only processes recorded from this script's fixed fixture are eligible.
        for process, entry in self.processes:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                entry.update(cleanup_exit_code=process.returncode)
        for pid, marker in list(self.children.items()):
            try:
                if os.getpgid(pid) == pid and marker['pgid'] == pid:
                    os.killpg(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        self.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, default=ROOT / 'dist/Local Quant Workbench.app')
    parser.add_argument('--report', type=Path, default=ROOT / 'evidence/final-recovery-smoke.json')
    parser.add_argument('--check', action='store_true', help='Validate the driver and fixed fixture without starting the app')
    args = parser.parse_args()
    if args.check:
        parsed = ast.parse(sleeper_source(Path('/private/tmp/never-created-recovery-marker.json')))
        assert {'RecoverySleepStrategy', 'create_strategy'} <= {node.name for node in parsed.body if isinstance(node, (ast.ClassDef, ast.FunctionDef))}
        print(json.dumps({'status': 'script_checked_only', 'application_started': False, 'network_tasks': False}))
        return
    smoke = RecoverySmoke(args.app, args.report)
    try:
        smoke.run()
    except BaseException as exc:
        smoke.evidence.update(status='failed', failure_type=type(exc).__name__, failure=str(exc) if isinstance(exc, AssertionError) else 'Driver or application operation failed; inspect bounded local process logs.')
        smoke.save()
        raise
    finally:
        smoke.cleanup()
    print(json.dumps({'status': smoke.evidence['status'], 'report': str(smoke.report), 'workspace': str(smoke.workspace),
                      'checks': len(smoke.evidence['checks']), 'actual_network_tasks': 0}, ensure_ascii=False))


if __name__ == '__main__':
    main()
