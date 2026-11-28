"""Second sleep observation with a four-minute entry allowance on the fixed repair build.

Never locks, unlocks, sleeps, wakes, reboots, changes power settings or calls AI.
Only the known synthetic sleeper is queued; the installed frozen worker runs it.
"""
from __future__ import annotations

import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.attended_permissions import (SOURCE, PLAN, FixedAppVault, check_key,
    read_ledger, verify_fixed_app, check_window)
from lqw.ai_budget import AIError, Budget, ANCHOR_SERVICE, ANCHOR_ACCOUNT, KEY_SERVICE
from lqw.store import Store, digest
from lqw.timing import continuous_seconds, clock_info

EV = ROOT / 'evidence/round2/sleep-followup-43c101cc'
WINDOW = ROOT / '.acceptance-state/attended-window-current.json'
TERMINAL = {'succeeded', 'failed', 'blocked', 'cancelled', 'interrupted'}


def now():
    return datetime.now(timezone.utc).isoformat()


def write(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w') as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def keychain_metadata():
    security = ctypes.CDLL('/System/Library/Frameworks/Security.framework/Security')
    cf = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
    copy = security.SecKeychainCopyDefault
    copy.argtypes, copy.restype = [ctypes.POINTER(ctypes.c_void_p)], ctypes.c_int32
    get = security.SecKeychainGetStatus
    get.argtypes, get.restype = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)], ctypes.c_int32
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    ref, flags = ctypes.c_void_p(), ctypes.c_uint32()
    rc = copy(ctypes.byref(ref))
    try:
        rc = get(ref, ctypes.byref(flags)) if rc == 0 else rc
        return {'os_status': rc, 'unlocked': bool(flags.value & 1) if rc == 0 else None,
                'credential_material_read': False}
    finally:
        if ref.value:
            cf.CFRelease(ref)


def boot_time():
    return subprocess.check_output(['/usr/sbin/sysctl', '-n', 'kern.boottime'], text=True).strip()


def snapshot(store):
    with sqlite3.connect(store.path.as_uri() + '?mode=ro', uri=True) as db:
        documents = {}
        for identity, payload, sha in db.execute('SELECT id,payload,payload_sha256 FROM documents'):
            if digest(json.loads(payload)) != sha:
                raise ValueError('Stored document payload hash mismatch')
            documents[identity] = sha
        files = {path: {'bytes': size, 'sha256': sha} for path, size, sha in db.execute('SELECT path,size,sha256 FROM files')}
    ledger = read_ledger(json.loads(PLAN.read_text()))
    return {'checked_at_utc': now(), 'documents': documents, 'files': files,
            'tasks': [{'id': t['id'], 'kind': t['kind'], 'status': t['status']} for t in store.tasks()],
            'settings': store.meta('settings'), 'boot_time': boot_time(),
            'request_count': len(ledger['attempts']), 'charged_nanos': sum(x['charged_nanos'] for x in ledger['attempts']),
            'budget_sha256': digest(ledger), 'attempts_sha256': digest(ledger['attempts'])}


def fixture():
    value = json.loads((ROOT / 'evidence/round2/attended-fixture-preparation.json').read_text())
    if value['source_sha256'] != SOURCE:
        raise ValueError('Fixture does not match fixed application')
    return value, Store(Path(value['workspace']))


def prepare(stage):
    executable = verify_fixed_app()
    window = json.loads(WINDOW.read_text())
    finish = check_window(window['window_start'], window['window_end'], window['confirmation_reference'])
    if (finish - datetime.now(timezone.utc)).total_seconds() < 600:
        raise ValueError('Not enough time remains in the confirmed window')
    value, store = fixture()
    path = EV / ('physical-' + stage + '-preparation.json')
    if path.exists():
        raise ValueError('This stage has already been prepared; no automatic retry')
    before = snapshot(store)
    if before['settings']['schedule_enabled'] or before['settings']['ai_enabled'] or any(t['status'] not in TERMINAL for t in before['tasks']):
        raise ValueError('Work must be idle with automatic switches off')
    # This synthetic sleep test does not read either protected Keychain item.
    # AI permission therefore is not a prerequisite; paid tasks must be idle.
    EV.mkdir(parents=True, exist_ok=True)
    export = store.enqueue('export', {})
    for _ in range(200):
        current = store.task(export['id'])
        if current['status'] in TERMINAL:
            break
        time.sleep(.1)
    if current['status'] != 'succeeded':
        raise ValueError('Native backup did not finish')
    backup = current['result']
    if hashlib.sha256(Path(backup['path']).read_bytes()).hexdigest() != backup['sha256']:
        raise ValueError('Backup hash mismatch')
    marker = store.root / ('physical-' + stage + '-43c101cc-task-marker.json')
    timeout = 240
    settings = dict(before['settings'], timeout_seconds=timeout)
    store.set_meta('settings', settings)
    source = ('import json, os, sys, time\nfrom pathlib import Path\nfrom lqw.timing import continuous_seconds\n'
              'class AttendedSleeper:\n    def on_close(self, context):\n'
              f'        Path({str(marker)!r}).write_text(json.dumps({{"pid":os.getpid(),"packaged":bool(getattr(sys,"frozen",False)),"executable":sys.executable,"argv":sys.argv,"wall":time.time(),"continuous":continuous_seconds(),"monotonic":time.monotonic()}}))\n'
              '        time.sleep(900)\n        return TargetPortfolio({}, rebalance=False)\n'
              'def create_strategy(parameters):\n    return AttendedSleeper()\n')
    compile(source, '<known-attended-synthetic-sleeper>', 'exec')
    strategy = store.add_document('strategy', {'fixture': 'known_synthetic_attended_sleeper',
        'spec': {'strategy': {'kind': 'python', 'source': source, 'trusted_code_ack': True,
                 'price_basis': 'raw', 'warmup': 0, 'history_window': 1,
                 'required_fields': ['close'], 'availability': 'after_publication', 'universe': ['DEMO_SH']}}})
    task = store.enqueue('backtest', {'strategy_id': strategy['id'], 'snapshot_id': value['snapshot_id'],
                         'parameters': {'start_date': '2012-01-02', 'end_date': '2012-01-03'}})
    report = {'schema': 'lqw-physical-stage-preparation-v1', 'status': 'waiting_for_user_os_action',
              'stage': stage, 'source_sha256': SOURCE, 'workspace': str(store.root), 'recorded_at_utc': now(),
              'window_reference': window['confirmation_reference'], 'window_end': window['window_end'],
              'before': before, 'backup': backup, 'task_id': task['id'], 'strategy_id': strategy['id'],
              'timeout_seconds': timeout, 'marker_path': str(marker), 'clock': clock_info(),
              'agent_os_action_performed': False, 'model_requests': 0}
    write(path, report)
    for _ in range(100):
        if marker.is_file():
            break
        time.sleep(.1)
    marker_value = json.loads(marker.read_text())
    if marker_value['packaged'] is not True or Path(marker_value['executable']) != executable or task['id'] not in marker_value['argv']:
        raise ValueError('Task is not executed by the pinned frozen application')
    report['marker'] = marker_value
    write(path, report)
    trace_path = EV / ('physical-' + stage + '-timing.json')
    with (ROOT / '.acceptance-state/physical-observer.log').open('ab') as stream:
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'observe', '--stage', stage],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, start_new_session=True)
    report['observer_pid'] = child.pid
    report['timing_report'] = str(trace_path)
    write(path, report)
    return report


def observe(stage):
    prepared = json.loads((EV / ('physical-' + stage + '-preparation.json')).read_text())
    store = Store(Path(prepared['workspace']))
    path = EV / ('physical-' + stage + '-timing.json')
    previous = {'wall': time.time(), 'monotonic': time.monotonic(), 'continuous': continuous_seconds()}
    report = {'started_at_utc': now(), 'clock': clock_info(), 'gaps': [], 'last': previous}
    end = datetime.fromisoformat(prepared['window_end']).timestamp()
    while time.time() < end:
        time.sleep(.5)
        current = {'wall': time.time(), 'monotonic': time.monotonic(), 'continuous': continuous_seconds()}
        if current['continuous'] - previous['continuous'] > 2:
            report['gaps'].append({'before': previous, 'after': current,
                'continuous_delta': current['continuous'] - previous['continuous'],
                'monotonic_delta': current['monotonic'] - previous['monotonic']})
        report['last'] = current
        report['task_status'] = store.task(prepared['task_id'])['status']
        write(path, report)
        if report['task_status'] in TERMINAL:
            break
        previous = current


def sleep_timing_evidence(prepared, trace, lines):
    """Pair a sleep session with full wake, retaining intermediate dark wakes."""
    marker = prepared['marker']
    deadline = float(marker['argv'][marker['argv'].index('--task-deadline') + 1])
    deadline_wall = marker['wall'] + deadline - marker['continuous']
    sessions, started = [], None
    for line in lines:
        try:
            stamp = datetime.strptime(line[:25], '%Y-%m-%d %H:%M:%S %z').timestamp()
            event = line[26:].split()[0]
        except (ValueError, IndexError):
            continue
        if event == 'Sleep' and 'Entering Sleep' in line and started is None:
            started = stamp
        elif event == 'Wake' and started is not None:
            sessions.append({'sleep': started, 'full_wake': stamp})
            started = None
    crossed = any(marker['wall'] <= row['sleep'] + 1 < deadline_wall <= row['full_wake'] for row in sessions)
    last = trace.get('last', {})
    continuous_elapsed = last.get('continuous', marker['continuous']) - marker['continuous']
    awake_elapsed = last.get('monotonic', marker['monotonic']) - marker['monotonic']
    suspended = continuous_elapsed - awake_elapsed
    # Prove that the task reached its continuous deadline while an awake-only
    # clock would still be below the deadline. A dark wake may process timeout.
    reached = (trace.get('task_status') == 'interrupted'
               and last.get('continuous', 0) >= deadline
               and awake_elapsed < deadline - marker['continuous'])
    return {'system_sleep_sessions': sessions, 'deadline_wall_timestamp': deadline_wall,
            'os_sleep_crossed_task_deadline': crossed, 'suspend_gap_detected': suspended > 5,
            'observed_suspend_seconds': suspended, 'observed_awake_seconds': awake_elapsed,
            'timeout_reached_using_suspend_inclusive_clock': reached,
            'background_dark_wakes_end_sleep_session': False}


def verify(stage):
    verify_fixed_app()
    preparation_path = EV / ('physical-' + stage + '-preparation.json')
    prepared = json.loads(preparation_path.read_text())
    if prepared['source_sha256'] != SOURCE:
        raise ValueError('Prepared app identity differs')
    store = Store(Path(prepared['workspace']))
    task = store.task(prepared['task_id'])
    after = snapshot(store)
    before = prepared['before']
    preserved = all(after['documents'].get(key) == value for key, value in before['documents'].items())
    files_preserved = all(after['files'].get(key) == value for key, value in before['files'].items())
    for name, item in before['files'].items():
        target = store.root / name
        files_preserved = files_preserved and target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == item['sha256']
    matching_tasks = [t['id'] for t in store.tasks() if t['kind'] == task['kind'] and t['payload'] == task['payload']]
    no_duplicate = matching_tasks == [prepared['task_id']]
    budget_unchanged = before['budget_sha256'] == after['budget_sha256']
    base = preserved and files_preserved and no_duplicate and budget_unchanged and task['status'] == 'interrupted' and not task.get('result')
    report = {'schema': 'lqw-physical-stage-result-v1', 'stage': stage, 'source_sha256': SOURCE,
        'verified_at_utc': now(), 'status': 'failed', 'preparation': str(preparation_path),
        'task': task, 'prior_documents_preserved': preserved, 'prior_files_preserved': files_preserved,
        'task_not_duplicated': no_duplicate, 'matching_task_ids': matching_tasks, 'budget_unchanged': budget_unchanged,
        'before_boot_time': before['boot_time'], 'after_boot_time': after['boot_time'],
        'after': after, 'model_requests': 0, 'agent_os_action_performed': False}
    if stage == 'reboot':
        report['boot_time_changed'] = before['boot_time'] != after['boot_time']
        base = base and report['boot_time_changed']
    else:
        trace_path = EV / 'physical-sleep-timing.json'
        trace = json.loads(trace_path.read_text()) if trace_path.exists() else {}
        report['timing'] = trace
        log = subprocess.run(['/usr/bin/pmset', '-g', 'log'], capture_output=True, text=True, timeout=30)
        local_start = datetime.fromisoformat(prepared['recorded_at_utc']).astimezone().strftime('%Y-%m-%d %H:%M:%S')
        lines = [line for line in log.stdout.splitlines() if line[:19] >= local_start and any(s in line for s in ('Entering Sleep', 'Wake from', 'WakeTime'))]
        report['system_sleep_wake_log'] = lines
        report['system_log_exit_code'] = log.returncode
        report.update(sleep_timing_evidence(prepared, trace, lines))
        base = (base and report['suspend_gap_detected'] and report['os_sleep_crossed_task_deadline']
                and report['timeout_reached_using_suspend_inclusive_clock'] and log.returncode == 0)
    if task['status'] in TERMINAL:
        store.set_meta('settings', before['settings'])
    report['settings_restored'] = store.meta('settings') == before['settings']
    report['status'] = 'passed' if base and report['settings_restored'] else 'failed'
    write(EV / ('physical-' + stage + '-result.json'), report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['prepare', 'verify', 'observe'])
    parser.add_argument('--stage', choices=['sleep'], default='sleep')
    args = parser.parse_args()
    if args.operation == 'observe':
        observe(args.stage)
        return
    else:
        if not args.stage:
            parser.error('--stage is required')
        result = prepare(args.stage) if args.operation == 'prepare' else verify(args.stage)
    print(json.dumps({key: result[key] for key in ('stage', 'status', 'source_sha256', 'task_id', 'timeout_seconds') if key in result}, ensure_ascii=False))


if __name__ == '__main__':
    main()
