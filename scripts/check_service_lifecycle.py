"""Observe real launcher shutdown/reopen, without browser or network requests.

The driver queues only a fixed local synthetic sleeper and reads local records.
All task execution uses the specified entry point. SIGTERM/SIGINT are sent only
to processes created here. This is not a physical reboot or sleep test.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from lqw.store import Store, canonical, digest


def alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def wait_until(check, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return
        time.sleep(.05)
    raise AssertionError('Lifecycle condition did not complete before deadline')


def observation(store):
    with closing(sqlite3.connect(store.path.as_uri() + '?mode=ro', uri=True)) as db:
        tasks = db.execute('SELECT id,kind,status,started_at,worker_id,result FROM tasks ORDER BY id').fetchall()
        documents = db.execute('SELECT id,kind,payload_sha256 FROM documents ORDER BY id').fetchall()
    return {'tasks': tasks, 'documents': documents}


def run_case(entry, workspace, sig, active):
    store = Store(workspace)
    # Match imported offline workspaces: never fall back to a global Tushare
    # entry, which would legitimately enqueue a startup connection probe.
    store.set_meta('credentials_require_setup', True)
    settings = store.meta('settings')
    assert settings['ai_enabled'] is False and settings['schedule_enabled'] is False
    task = marker = None
    processes, worker_pids, task_pids = [], [], []
    result = {'signal': signal.Signals(sig).name, 'active_task': active,
              'workspace': str(workspace), 'model_requests': 0, 'browser_accesses': 0}
    try:
        if active:
            demo = store.enqueue('demo', {})
            subprocess.run([*entry, '--workspace', str(workspace), '--worker', '--once'],
                           cwd=ROOT, check=True, capture_output=True, timeout=40)
            record = store.task(demo['id'])
            assert record['status'] == 'succeeded'
            marker = workspace / 'local-sleeper-pid.txt'
            code = ('import os, time\nfrom pathlib import Path\n'
                    'class SlowStrategy:\n'
                    '    def on_close(self, context):\n'
                    f'        Path({str(marker)!r}).write_text(str(os.getpid()))\n'
                    '        time.sleep(30)\n'
                    '        return TargetPortfolio({}, rebalance=False)\n'
                    'def create_strategy(parameters):\n'
                    '    return SlowStrategy()\n')
            strategy = store.add_document('strategy', {'name': '固定本地退出夹具',
                'spec': {'strategy': {'kind': 'python', 'source': code, 'trusted_code_ack': True,
                                     'price_basis': 'raw', 'warmup': 0, 'history_window': 1,
                                     'required_fields': ['close'], 'availability': 'after_publication',
                                     'universe': ['DEMO_SH'], 'parameters': {}},
                         'initial_cash': '100000'}})
            task = store.enqueue('backtest', {'strategy_id': strategy['id'],
                'snapshot_id': record['result']['snapshot_id'], 'parameters': {}})

        def launch():
            log = workspace / ('launcher-' + str(len(processes)) + '.log')
            with log.open('wb') as stream:
                process = subprocess.Popen([*entry, '--workspace', str(workspace), '--port', '0', '--no-browser'],
                    cwd=ROOT, stdout=stream, stderr=stream, stdin=subprocess.DEVNULL, start_new_session=True)
            processes.append(process)
            wait_until(lambda: (workspace / '.service.json').exists() or process.poll() is not None)
            assert process.poll() is None
            wait_until(lambda: store.meta('worker_status', {}).get('status') == 'running')
            worker = store.meta('worker_status')['pid']
            worker_pids.append(worker)
            assert alive(worker)
            return process, worker

        process, worker = launch()
        if active:
            wait_until(lambda: marker.exists())
            task_pids.append(int(marker.read_text()))
            assert store.task(task['id'])['status'] == 'running'
        process.send_signal(sig)
        result['exit_code'] = process.wait(timeout=15)
        # The launcher owns the whole lifetime: returning must leave no worker.
        result['worker_alive_after_parent_exit'] = alive(worker)
        result['service_record_exists_after_exit'] = (workspace / '.service.json').exists()
        result['task_child_alive_after_exit'] = any(alive(pid) for pid in task_pids)
        assert result['worker_alive_after_parent_exit'] is False
        assert result['service_record_exists_after_exit'] is False
        assert result['task_child_alive_after_exit'] is False
        if active:
            stopped = store.task(task['id'])
            assert stopped['status'] == 'interrupted' and stopped['result'] is None
            assert not store.documents('run')
            result['task_status'] = stopped['status']
        before_reopen = observation(store)
        reopened, next_worker = launch()
        time.sleep(.7)
        assert observation(store) == before_reopen
        assert next_worker != worker
        reopened.send_signal(sig)
        result['reopen_exit_code'] = reopened.wait(timeout=15)
        assert not alive(next_worker) and not (workspace / '.service.json').exists()
        result.update(status='passed', no_duplicate_tasks_or_results_after_reopen=True,
                      worker_pids=worker_pids, task_pids=task_pids,
                      state_after_reopen_sha256=digest(before_reopen),
                      schedule_enabled=False, ai_enabled=False)
        assert all(row[1] in {'demo', 'backtest'} for row in before_reopen['tasks'])
        return result
    except BaseException as exc:
        result.update(status='failed', failure_type=type(exc).__name__)
        (workspace / 'first-failure.json').write_text(canonical(result) + '\n')
        raise
    finally:
        # Clean up only processes launched/observed in this isolated fixture.
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        for pid in reversed(worker_pids):
            if alive(pid):
                os.kill(pid, signal.SIGTERM)
        for pid in task_pids:
            if alive(pid):
                os.kill(pid, signal.SIGTERM)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--app', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    entry = [str(args.app.resolve() / 'Contents/MacOS/LocalQuantWorkbench')] if args.app else [sys.executable, '-m', 'lqw']
    identity = json.loads((args.app / 'Contents/Resources/build-manifest.json').read_text()) if args.app else build_identity()
    report = {'schema': 'lqw-real-service-lifecycle-v1', 'status': 'running', 'source': identity,
              'new_independent_reviewer': False, 'physical_system_test': False,
              'browser_accesses': 0, 'model_requests': 0, 'checks': []}
    try:
        base = ROOT / 'workspaces' / ('退出恢复核验-' + uuid.uuid4().hex[:10])
        for sig in (signal.SIGTERM, signal.SIGINT):
            for active in (False, True):
                path = base / (signal.Signals(sig).name + ('-active' if active else '-idle'))
                report['checks'].append(run_case(entry, path, sig, active))
        report['status'] = 'passed'
    finally:
        if report['status'] != 'passed':
            report['status'] = 'failed'
        report['checked_at_utc'] = datetime.now(timezone.utc).isoformat()
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'status': report['status'], 'checks': len(report['checks'])}))


if __name__ == '__main__':
    main()
