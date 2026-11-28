"""Verify all 15 years and seal the existing raw directory in place.

No raw source is moved or removed. Only small shared support files are copied.
A durable resource stage is measured and reserved before the first copy.
"""
import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import socket
import sys
import os
import uuid
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from lqw.data import API_FIELDS, canonical
from lqw.multiyear_provider import PROGRAMME, validate_tushare
from lqw.multiyear_provider import (active_storage_stages, current_storage_policy, begin_storage_stage,
                                    complete_storage_stage, register_storage, ledger, now)
from lqw.multiyear_inputs import MARKET_PARTITION_POLICY
from scripts.historical_contract import (annual_plan, full_call, monthly_intervals, refinement_plan,
                                        suspension_request, CALENDAR_SNAPSHOT, CALENDAR_SNAPSHOT_SHA256)

ROOT = BASE / 'evidence/multiyear-research-20261011'
ORIGINAL = ROOT / 'frozen-inputs-shsz-v1'
BASE_MANIFEST_ID = '350b4971f91053abb129d7f58a287ed5019236637c356ea85895387d93d77182'
BASE_PLAN_SHA256 = '946a369108111aca8bc6395d13c76daf042310f20b3b1691c465b3919d1247ef'
MARKET_APIS = {'daily', 'adj_factor', 'stk_limit', 'stock_st', 'suspend_d'}
YEARS = tuple(range(2012, 2027))


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def require(test, message):
    if not test:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def relative_file(root, name):
    candidate = root / name
    require(not Path(name).is_absolute() and '..' not in Path(name).parts, 'UNSAFE_RELATIVE_SOURCE_PATH')
    require(candidate.is_file() and candidate.resolve().is_relative_to(root.resolve()), 'MISSING_OR_ESCAPING_SOURCE_FILE')
    return candidate


def verified_receipt(path, primary, expected_call=None):
    raw = path.read_bytes()
    value = json.loads(raw)
    require(value.get('id') == digest(canonical({k: v for k, v in value.items() if k != 'id'})), 'RECEIPT_ID_CHANGED')
    call = value['call']
    require(call == full_call({k: call[k] for k in ('api', 'params', 'limit')}), 'CALL_CONTRACT_CHANGED')
    require(expected_call is None or call == expected_call, 'UNEXPECTED_REQUEST')
    require(path.name == digest(canonical(call)) + '.json', 'RECEIPT_FILENAME_CHANGED')
    relative_file(primary, value['body_path'])
    validate_tushare(value, primary, call)
    return value, {'api': call['api'], 'path': 'primary/' + path.name,
                   'receipt_id': value['id'], 'rows': value['result']['row_count'], 'sha256': digest(raw)}


def inspect_year(year):
    """Reconstruct request-tree leaves independently; never trust a progress flag."""
    directory = ROOT / 'full-market' / str(year)
    primary = directory / 'primary'
    report_path = directory / 'completion-request-contract-v2.json'
    report = read(report_path)
    plan = annual_plan(ROOT, year)
    require((directory / 'plan.json').read_bytes() == canonical(plan), 'ANNUAL_REQUEST_PLAN_CHANGED')
    require(report.get('schema_version') == 'historical-market-year-replay-v2'
            and report.get('programme_sha256') == PROGRAMME
            and report.get('base_plan_sha256') == digest(canonical(plan))
            and report.get('raw_hash_and_redecode_all_pass') is True
            and report.get('complete_for_declared_request_partitions') is True,
            'YEAR_HAS_NO_COMPLETE_BOUND_REQUEST_CONTRACT')
    by_call, entries, receipt_files = {}, {}, []
    for path in sorted(primary.glob('*.json')):
        value, entry = verified_receipt(path, primary)
        key = canonical(value['call'])
        require(key not in by_call and value['id'] not in entries, 'DUPLICATE_MARKET_RECEIPT')
        by_call[key] = {'id': value['id'], 'result': {k: value['result'][k] for k in ('row_count', 'at_limit')},
                        'status': value['status'], 'dates': {r.get('trade_date') for r in value['result']['rows']}}
        entries[value['id']] = entry
        receipt_files.extend([path, relative_file(primary, value['body_path'])])
    selected, excluded, visited, leaves, nodes = set(), set(), set(), [], []

    def fetch(request, days):
        key = canonical(full_call(request))
        require(key in by_call and key not in visited, 'REQUIRED_PARTITION_MISSING_OR_REUSED')
        visited.add(key)
        value = by_call[key]
        require(value['dates'] <= {d.replace('-', '') for d in days}, 'RESPONSE_OUTSIDE_ACTUAL_REQUEST_DAYS')
        return value

    for request in plan['requests']:
        if request['api'] == 'suspend_d':
            continue
        stamp = request['params']['trade_date']
        value = fetch(request, [stamp[:4] + '-' + stamp[4:6] + '-' + stamp[6:]])
        require(value['result']['at_limit'] is False, 'DENSE_MARKET_PARTITION_INCOMPLETE')
        selected.add(value['id'])

    def walk(days):
        value = fetch(suspension_request(days), days)
        result = value['result']
        nodes.append({'dates': days, 'receipt_id': value['id'], 'status': value['status'],
                      'rows': result['row_count'], 'at_limit': result['at_limit']})
        if result['at_limit']:
            excluded.add(value['id'])
            require(len(days) > 1, 'SINGLE_DAY_SUSPENSION_CAP_UNRESOLVED')
            middle = len(days) // 2
            walk(days[:middle]); walk(days[middle:])
        else:
            selected.add(value['id'])
            leaves.append({'dates': days, 'receipt_id': value['id'], 'rows': result['row_count']})

    for days in monthly_intervals(plan['dates']):
        walk(days)
    require(set(by_call) == visited, 'UNDECLARED_MARKET_PARTITION')
    selected_entries = [e for key, e in entries.items() if key in selected]
    excluded_entries = [e for key, e in entries.items() if key in excluded]
    require(report['selected_responses'] == selected_entries and report['excluded_capped_parents_preserved'] == excluded_entries,
            'V2_SELECTION_DIFFERS_FROM_ACTUAL_REQUEST_TREE')
    counts = Counter()
    for entry in selected_entries:
        counts[entry['api']] += entry['rows']
    require(report['selected_rows'] == dict(counts) and report['days'] == len(plan['dates']), 'V2_COUNTS_CHANGED')
    evidence_files = [report_path, directory / 'plan.json']
    refinement_path = directory / 'suspension-refinement-plan-v1.json'
    if refinement_path.exists():
        expected = refinement_plan(year, digest(canonical(plan)), plan['dates'])
        require(refinement_path.read_bytes() == canonical(expected), 'REFINEMENT_PLAN_CHANGED')
        require(report['refinement_plan_sha256'] == digest(refinement_path.read_bytes()), 'REFINEMENT_HASH_CHANGED')
        progress_path = directory / 'suspension-refinement-progress.json'
        progress = read(progress_path)
        require(progress.get('complete') is True and progress.get('plan_sha256') == digest(canonical(expected))
                and progress.get('requests') == nodes and progress.get('leaves') == leaves
                and progress.get('selected_rows') == sum(x['rows'] for x in leaves), 'REFINEMENT_TREE_DISAGREES')
        evidence_files.extend([refinement_path, progress_path])
    else:
        require(not excluded and report['refinement_plan_sha256'] is None, 'MISSING_REFINEMENT_EVIDENCE')
    # Rebuild every actual failed-attempt index, including entries a report might omit.
    history = []
    for index_path in sorted((primary / 'attempt-history').glob('*/index.json')):
        index = read(index_path); request_key = index_path.parent.name
        current = read(primary / (request_key + '.json'))
        require(index.get('request_key') == request_key and index.get('current_receipt_id') == current['id'], 'FAILED_INDEX_CURRENT_CHANGED')
        records = index.get('preserved_attempts', [])
        actual = {p.name for p in index_path.parent.glob('*.json') if p.name != 'index.json'}
        require(len(records) == len(actual) and {r['path'] for r in records} == actual, 'FAILED_INDEX_INCOMPLETE')
        evidence_files.append(index_path)
        for item in records:
            require(item['path'] == item['receipt_id'] + '.json', 'FAILED_ATTEMPT_PATH_CHANGED')
            path = relative_file(index_path.parent, item['path'])
            raw = path.read_bytes(); value = json.loads(raw)
            require(digest(raw) == item['sha256'] and value['id'] == item['receipt_id']
                    and value['id'] == digest(canonical({k: v for k, v in value.items() if k != 'id'}))
                    and value['call'] == current['call'] and not value.get('result', {}).get('accepted')
                    and item['disposition'] == 'superseded_by_explicit_counted_retry_not_used_for_coverage',
                    'FAILED_ATTEMPT_EVIDENCE_CHANGED')
            evidence_files.append(path)
            if 'body_path' in value:
                require(value['body_path'] == 'bodies/' + value['body_sha256'] + '.bin', 'FAILED_ATTEMPT_BODY_PATH_CHANGED')
                body = relative_file(primary, value['body_path']); raw_body = body.read_bytes()
                require(digest(raw_body) == value['body_sha256'] and len(raw_body) == value['body_size'], 'FAILED_ATTEMPT_BODY_CHANGED')
                evidence_files.append(body)
            history.append({**item, 'path': path.relative_to(directory).as_posix(), 'status': value['status'],
                            'current_receipt_id': current['id'], 'index_sha256': digest(index_path.read_bytes())})
    require(not any(not (p / 'index.json').is_file() for p in (primary / 'attempt-history').glob('*') if p.is_dir()), 'FAILED_ATTEMPT_INDEX_MISSING')
    require(report.get('preserved_failed_attempts', []) == history, 'V2_FAILED_HISTORY_INCOMPLETE')
    return directory, selected_entries, receipt_files + evidence_files, digest(report_path.read_bytes())


def inspect_sources():
    missing = [year for year in YEARS if not (ROOT / 'full-market' / str(year) / 'completion-request-contract-v2.json').is_file()]
    require(not missing, 'FULL_2012_2026_REQUIRED_MISSING_YEARS=' + ','.join(map(str, missing)))
    original_manifest = read(ORIGINAL / 'manifest.json')
    require(original_manifest['id'] == BASE_MANIFEST_ID
            and original_manifest['id'] == digest(canonical({k: v for k, v in original_manifest.items() if k != 'id'})), 'ORIGINAL_MANIFEST_CHANGED')
    require(digest((ORIGINAL / 'plan.json').read_bytes()) == BASE_PLAN_SHA256, 'ORIGINAL_PLAN_CHANGED')
    require({p.relative_to(ORIGINAL).as_posix() for p in ORIGINAL.rglob('*') if p.is_file()}
            == {f['path'] for f in original_manifest['files']} | {'manifest.json'}, 'ORIGINAL_FILE_INVENTORY_CHANGED')
    files, source_hashes = {}, {}

    def add(source, destination, expected=None):
        require(not Path(destination).is_absolute() and '..' not in Path(destination).parts, 'UNSAFE_DESTINATION')
        raw = source.read_bytes(); actual = digest(raw)
        require(expected is None or expected == actual, 'SOURCE_CHANGED_DURING_INVENTORY')
        require(destination not in source_hashes or source_hashes[destination] == actual, 'DESTINATION_COLLISION')
        files[destination] = source
        source_hashes[destination] = actual

    removed = set(); keep_primary = []
    for item in original_manifest['primary']:
        value = read(ORIGINAL / item['path'])
        if value['call']['api'] in MARKET_APIS:
            removed.update([item['path'], (Path(item['body_root']) / value['body_path']).as_posix()])
        else:
            keep_primary.append(item)
    require(len(keep_primary) == 8 and len(removed) == 20, 'BASE_REUSE_SCOPE_CHANGED')
    for entry in original_manifest['files']:
        source = relative_file(ORIGINAL, entry['path'])
        require(source.stat().st_size == entry['bytes'] and digest(source.read_bytes()) == entry['sha256'], 'ORIGINAL_FILE_CHANGED')
        if entry['path'] not in removed | {'plan.json'}:
            add(source, entry['path'], entry['sha256'])
    add(ORIGINAL / 'plan.json', 'provenance/original-plan.json', BASE_PLAN_SHA256)
    add(ORIGINAL / 'manifest.json', 'provenance/original-manifest.json')
    add(ROOT / CALENDAR_SNAPSHOT, 'provenance/market-request-calendar-snapshot.json', CALENDAR_SNAPSHOT_SHA256)
    add(ROOT / 'programme-v1.json', 'provenance/programme-v1.json', PROGRAMME)
    manifest = deepcopy(original_manifest)
    manifest.pop('id'); manifest['files'] = []; manifest['primary'] = deepcopy(keep_primary)
    warmup = ROOT / 'market-bank-inputs'
    request_plan = read(warmup / 'warmup-request-plan-v1.json')
    progress = read(warmup / 'warmup-progress-v1.json')
    expected_requests = [{'api': api, 'params': {'ts_code': code, 'start_date': '20101101', 'end_date': '20111231'}, 'limit': limit}
                         for code in ('000001.SZ', '600000.SH') for api, limit in (('daily', 6000), ('adj_factor', 6000), ('suspend_d', 5000))]
    require(request_plan['requests'] == expected_requests and request_plan['existing_plan_sha256'] == BASE_PLAN_SHA256
            and request_plan['programme_sha256'] == PROGRAMME and progress['complete'] is True
            and progress['plan_sha256'] == digest(canonical(request_plan)), 'WARMUP_NOT_COMPLETE_OR_CONTRACT_CHANGED')
    expected_progress = []
    for request in expected_requests:
        call = full_call(request)
        path = warmup / 'warmup-primary' / (digest(canonical(call)) + '.json')
        value, _ = verified_receipt(path, path.parent, call)
        require(value['result']['at_limit'] is False, 'WARMUP_INCOMPLETE')
        require(all(r['ts_code'] == request['params']['ts_code'] and '20101101' <= r['trade_date'] <= '20111231'
                    for r in value['result']['rows']), 'WARMUP_SCOPE_CHANGED')
        expected_progress.append({'id': value['id'], 'call': call, 'rows': value['result']['row_count'], 'accepted': True, 'at_limit': False})
        add(path, 'warmup-primary/' + path.name)
        add(relative_file(path.parent, value['body_path']), 'warmup-primary/' + value['body_path'])
        manifest['primary'].append({'path': 'warmup-primary/' + path.name, 'body_root': 'warmup-primary'})
    require(progress['receipts'] == expected_progress, 'WARMUP_PROGRESS_DISAGREES_WITH_ACTUAL_RECEIPTS')
    for name in ('warmup-request-plan-v1.json', 'warmup-progress-v1.json'):
        add(warmup / name, 'provenance/' + name)
    year_reports = {}
    for year in YEARS:
        directory, selected, year_files, report_hash = inspect_year(year)
        prefix = 'market/' + str(year) + '/'
        for path in year_files:
            add(path, prefix + path.relative_to(directory).as_posix())
        for entry in selected:
            manifest['primary'].append({'path': prefix + entry['path'], 'body_root': prefix + 'primary',
                                        'row_selection': 'registered_provider_codes'})
        year_reports[str(year)] = report_hash
    plan = deepcopy(read(ORIGINAL / 'plan.json'))
    plan.update(id='sh-sz-shared-cash-2012-market-inputs-v1', parent_plan_sha256=BASE_PLAN_SHA256,
                market_partition_policy=MARKET_PARTITION_POLICY,
                source_replacement_evidence={'kind': 'all_market_partition_wiring_same_fixed_account',
                    'prior_results_observed': True, 'annual_request_report_sha256': year_reports,
                    'request_calendar_source': {'path': 'provenance/market-request-calendar-snapshot.json',
                                                'sha256': CALENDAR_SNAPSHOT_SHA256},
                    'warmup_request_plan_sha256': digest(canonical(request_plan)),
                    'qualification': 'not_granted', 'parameters_unchanged': True})
    original_plan = read(ORIGINAL / 'plan.json')
    allowed = {'id', 'parent_plan_sha256', 'market_partition_policy', 'source_replacement_evidence'}
    require({k: v for k, v in plan.items() if k not in allowed}
            == {k: v for k, v in original_plan.items() if k not in allowed}, 'FIXED_PARAMETERS_CHANGED')
    manifest['qualification'] = 'not_granted'
    return files, source_hashes, manifest, plan


def mapped(name):
    return name.removeprefix('market/') if name.startswith('market/') else 'support/' + name


def prepare_in_place():
    files, hashes, manifest, plan = inspect_sources()
    for key in ('plan_file', 'identities_file', 'rules_file'):
        manifest[key] = mapped(manifest[key])
    for item in manifest['primary'] + manifest['secondary']:
        item['path'] = mapped(item['path'])
        item['body_root'] = mapped(item['body_root'])
    for item in manifest.get('legacy_primary', []):
        item['workspace'] = mapped(item['workspace'])
    for item in manifest.get('proofs', []):
        item['path'] = mapped(item['path'])
    for item in manifest.get('reviewed_factor_dispositions', []):
        item['audit_file'] = mapped(item['audit_file'])
    registration_path = ROOT / 'market-bank-freeze-registration-v1.json'
    registration = read(registration_path)
    require(registration['parent_plan_sha256'] == BASE_PLAN_SHA256 and registration['years'] == list(YEARS), 'FREEZE_REGISTRATION_CHANGED')
    resources = read(ROOT / 'resource-storage-registration-v2.json')
    plan['resources'].update(raw_storage_bytes=resources['after']['raw_storage_bytes'],
        local_build_temporary_bytes=resources['after']['temporary_bytes'],
        new_application_backup_bytes=resources['after']['application_backup_bytes'])
    plan['resource_amendment'] = {'path': 'support/provenance/storage-policy-v2.json',
        'sha256': digest((ROOT / 'storage-policy-v2.json').read_bytes()),
        'only_local_storage_changed': True, 'requests_fees_and_math_unchanged': True}
    plan['frozen_at'] = registration['registered_at']
    plan['source_replacement_evidence']['request_calendar_source']['path'] = mapped(plan['source_replacement_evidence']['request_calendar_source']['path'])
    original = read(ORIGINAL / 'plan.json')
    allowed = {'id', 'parent_plan_sha256', 'market_partition_policy', 'source_replacement_evidence', 'resource_amendment', 'resources', 'frozen_at'}
    require({k: v for k, v in plan.items() if k not in allowed} == {k: v for k, v in original.items() if k not in allowed}, 'ACCOUNT_PARAMETERS_CHANGED')
    changed_resource_keys = {k for k in plan['resources'] if plan['resources'][k] != original['resources'][k]}
    require(changed_resource_keys == {'raw_storage_bytes', 'local_build_temporary_bytes', 'new_application_backup_bytes'}, 'NON_STORAGE_RESOURCE_CHANGED')
    for name in ('market-bank-freeze-registration-v1.json', 'resource-storage-registration-v2.json', 'storage-policy-v2.json', 'storage-policy-activation-v2.json'):
        destination = 'provenance/' + name
        files[destination] = ROOT / name
        hashes[destination] = digest((ROOT / name).read_bytes())
    return files, hashes, manifest, plan


def reserve_freeze(output, receipt_path, summary, files, hashes, plan, initial_inventory):
    """Reserve the measured in-place copy in this same synchronous process."""
    from scripts.manage_multiyear_storage_stage import (category_reading, workspace_publish_guards,
                                                        CATEGORY_KEYS, read_evidence)
    preflight_path = receipt_path.with_suffix('.preflight.json')
    require(not preflight_path.exists(), 'PREFLIGHT_ALREADY_EXISTS')
    copies = [{'source': str(source), 'target': str(output / mapped(name)),
               'bytes': source.stat().st_size, 'sha256': hashes[name]}
              for name, source in sorted(files.items())
              if source.resolve() != (output / mapped(name)).resolve()]
    # Manifest has an enforced 16 MiB upper bound. The additional 32 MiB
    # covers the preflight/receipt and ledger growth; raw market files stay put.
    reserved = sum(row['bytes'] for row in copies) + len(canonical(plan)) + 48 * 1024**2
    preflight = {'schema_version': 'market-in-place-storage-preflight-v1', 'created_at': now(),
        'source_sha256': digest(Path(__file__).read_bytes()), 'operation': 'freeze_market_bank',
        'copies': copies, 'summary': summary, 'plan_sha256': digest(canonical(plan)),
        'initial_inventory_sha256': digest(canonical(initial_inventory)),
        'additional_raw_bytes': reserved, 'peak_additional_disk_bytes': reserved}
    with preflight_path.open('xb') as stream:
        stream.write(canonical(preflight)); stream.flush(); os.fsync(stream.fileno())
    _, registration, registration_ref = read_evidence(ROOT / 'resource-storage-registration-v2.json')
    _, _, preflight_ref = read_evidence(preflight_path)
    with ledger() as (db, root), workspace_publish_guards():
        require(not active_storage_stages(db), 'EXISTING_STAGE_MUST_BE_RECONCILED')
        policy = current_storage_policy(db)
        require(registration_ref in policy['evidence_refs'], 'ACTIVE_POLICY_DOES_NOT_BIND_OPERATIONAL_BUDGET')
        register_storage(db, root, output, force=True)
        readings = category_reading()
        stage = {'schema_version': 'lqw-local-storage-stage-v1', 'created_at': now(),
            'operation': 'freeze_market_bank', 'policy_sha256': policy['sha256'],
            'raw_copy_roots': [str(output)], 'additional_raw_bytes': reserved,
            'peak_additional_disk_bytes': reserved,
            'categories': {key: {'used_bytes': readings[key]['bytes'],
                'additional_bytes': reserved if key == 'temporary' else 0,
                'cap_bytes': registration['after'][budget_key]} for key, budget_key in CATEGORY_KEYS.items()},
            'evidence_refs': [preflight_ref, registration_ref]}
        return begin_storage_stage(db, stage), stage


def _main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--freeze', action='store_true')
    parser.add_argument('--receipt', type=Path)
    args = parser.parse_args()
    output = ROOT / 'full-market'
    require(not (output / 'manifest.json').exists(), 'ALREADY_SEALED_PRESERVE_ORIGINAL')
    started = now()
    report = {'operation': 'freeze_market_bank', 'producer_pid': os.getpid(),
              'producer_source_sha256': digest(Path(__file__).read_bytes()), 'stage_id': None,
              'started_at': started, 'finished': False, 'success': False, 'network_requests': 0}
    # The collector must be finished; retaining an open redirected log could
    # otherwise change a declared file after the manifest was sealed.
    import subprocess
    processes = subprocess.check_output(['/bin/ps', '-axo', 'pid=,command='], text=True)
    if args.freeze:
        require(not any(any(module in line for module in ('-m scripts.resume_historical_market ', '-m scripts.collect_historical_year ', '-m scripts.collect_historical_suspensions ', '-m scripts.verify_historical_year '))
                        for line in processes.splitlines()), 'HISTORICAL_COLLECTOR_STILL_RUNNING')
    if args.freeze:
        require(args.receipt is not None, 'RECEIPT_REQUIRED')
        receipt_path = args.receipt.resolve()
        require(receipt_path.is_relative_to(ROOT) and not receipt_path.is_relative_to(output)
                and not receipt_path.exists() and receipt_path.parent.is_dir(), 'APPEND_ONLY_EXTERNAL_RECEIPT_REQUIRED')
        require(output.resolve() == output and all(not path.is_symlink() for path in output.rglob('*')),
                'UNSAFE_SOURCE_SYMLINK_BEFORE_WRITE')
    try:
        with patch.object(socket.socket, 'connect', side_effect=AssertionError('NETWORK_FORBIDDEN')):
            initial_inventory = {path.relative_to(output).as_posix(): digest(path.read_bytes())
                                 for path in output.rglob('*') if path.is_file()}
            files, hashes, manifest, plan = prepare_in_place()
            new_copies = {mapped(name): source for name, source in files.items()
                          if source.resolve() != (output / mapped(name)).resolve()}
            summary = {'years': list(YEARS), 'primary_receipts': len(manifest['primary']),
                       'additional_support_bytes': sum(p.stat().st_size for p in new_copies.values()),
                       'preserved_in_place_source_files': len(files) - len(new_copies),
                       'qualification': 'not_granted', 'account_runs': 0}
            if not args.freeze:
                print(json.dumps(summary, ensure_ascii=False)); return
            stage_id, stage = reserve_freeze(output, receipt_path, summary, files, hashes, plan, initial_inventory)
            report['stage_id'] = stage_id
            for name, source in sorted(files.items()):
                require(digest(source.read_bytes()) == hashes[name], 'SOURCE_CHANGED_BEFORE_FREEZE')
                target = output / mapped(name)
                if source.resolve() == target.resolve():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    require(digest(target.read_bytes()) == hashes[name], 'EXISTING_SUPPORT_FILE_CHANGED')
                else:
                    with target.open('xb') as stream:
                        stream.write(source.read_bytes())
                require(digest(target.read_bytes()) == hashes[name], 'COPY_HASH_MISMATCH')
            plan_raw = canonical(plan)
            plan_path = output / manifest['plan_file']
            if plan_path.exists():
                require(plan_path.read_bytes() == plan_raw, 'EXISTING_FROZEN_PLAN_CHANGED')
            else:
                with plan_path.open('xb') as stream:
                    stream.write(plan_raw)
            manifest['files'] = []
            expected_inventory = {**initial_inventory, **{mapped(name): sha for name, sha in hashes.items()},
                                  manifest['plan_file']: digest(plan_raw)}
            require(all(expected_inventory[name] == sha for name, sha in initial_inventory.items()),
                    'EXISTING_SOURCE_CHANGED_SINCE_INITIAL_INVENTORY')
            actual_inventory = {}
            for path in sorted(output.rglob('*')):
                require(not path.is_symlink(), 'UNSAFE_SOURCE_SYMLINK')
                if path.is_file():
                    relative = path.relative_to(output).as_posix()
                    actual_inventory[relative] = digest(path.read_bytes())
                    manifest['files'].append({'path': relative, 'bytes': path.stat().st_size,
                                              'sha256': actual_inventory[relative]})
            require(actual_inventory == expected_inventory, 'SOURCE_INVENTORY_CHANGED_DURING_FREEZE')
            manifest['id'] = digest(canonical(manifest))
            manifest_raw = canonical(manifest)
            require(len(manifest_raw) <= 16 * 1024**2, 'MANIFEST_EXCEEDS_MIGRATION_BOUND')
            temporary = output / ('.manifest-' + uuid.uuid4().hex + '.tmp')
            try:
                with temporary.open('xb') as stream:
                    stream.write(manifest_raw)
                    stream.flush(); os.fsync(stream.fileno())
                # Atomic no-overwrite publication; the temporary name is then
                # removed. An interrupted write cannot look like a valid seal.
                os.link(temporary, output / 'manifest.json')
            finally:
                temporary.unlink(missing_ok=True)
            report.update(success=True, manifest_id=manifest['id'], manifest_sha256=digest(manifest_raw),
                          declared_file_count=len(manifest['files']), **summary)
    except BaseException as error:
        report['error_type'] = type(error).__name__
        raise
    finally:
        if args.freeze:
            report.update(finished=True, finished_at=now())
            with receipt_path.open('xb') as stream:
                stream.write(canonical(report))
    if report['success']:
        from scripts.manage_multiyear_storage_stage import category_reading
        with ledger() as (db, _):
            active = active_storage_stages(db)
            require(set(active) == {stage_id}, 'FREEZE_COMPLETION_STAGE_CHANGED')
            readings = category_reading()
            verification = {'operation_finished': True, 'raw_roots_reconciled': active[stage_id]['raw_copy_roots'],
                'category_measurements': {key: value['bytes'] for key, value in readings.items()},
                'evidence_refs': [{'path': receipt_path.relative_to(ROOT).as_posix(), 'sha256': digest(receipt_path.read_bytes())}],
                'synchronous_seal_manifest_id': report['manifest_id'], 'manifest_sha256': report['manifest_sha256']}
            complete_storage_stage(db, stage_id, verification, evidence_root=ROOT)
    print(json.dumps({'manifest_id': report['manifest_id'], 'receipt': str(receipt_path), 'qualification': 'not_granted'}))


def main():
    from scripts.historical_contract import market_writer
    with market_writer(ROOT):
        return _main()


if __name__ == '__main__':
    main()


