"""Measured, durable resource reservations for synchronous delivery work.

Original raw roots are never removed or narrowed. Workspace validation copies
are raw; final compressed ZIPs are backup/temporary bytes with a bounded writer.
"""
from pathlib import Path
import hashlib
import json
import os
import zipfile
import zlib

from lqw.data import canonical
from lqw.multiyear_provider import (active_storage_stages, begin_storage_stage,
    complete_storage_stage, current_storage_policy, ledger, now, register_storage)
from scripts.manage_multiyear_storage_stage import (CATEGORY_KEYS, category_reading,
                                                   read_evidence, safe_path, workspace_publish_guards)

BASE = Path(__file__).resolve().parents[1]
EVIDENCE = BASE / 'evidence/multiyear-research-20261011'
RELEASE = BASE / 'releases/multiyear-research-20261011'
TEMPORARY = RELEASE / 'temporary-validation'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def write_evidence(path, payload):
    safe_path(path)
    require(path.is_relative_to(EVIDENCE) and path.parent.is_dir(), 'DELIVERY_EVIDENCE_OUTSIDE_REGISTERED_ROOT')
    with path.open('xb') as stream:
        stream.write(canonical(payload)); stream.flush(); os.fsync(stream.fileno())
    return {'path': path.relative_to(EVIDENCE).as_posix(), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def reserve(operation, roots, raw_bytes, peak_bytes, additions, details, evidence_path, *, conditional_raw_outputs=(),
            registration_path=None):
    """The durable barrier is committed before any controlled copy starts."""
    roots = [safe_path(Path(root)) for root in roots]
    require(all(root.is_dir() for root in roots), 'RESOURCE_ROOT_MUST_ALREADY_EXIST')
    require(set(additions) == set(CATEGORY_KEYS), 'RESOURCE_CATEGORIES_MISSING')
    _, registration, registration_ref = read_evidence(
        EVIDENCE / 'resource-storage-registration-v2.json' if registration_path is None else registration_path)
    with ledger() as (db, root), workspace_publish_guards():
        require(not active_storage_stages(db), 'EXISTING_STAGE_MUST_BE_RECONCILED')
        policy = current_storage_policy(db)
        require(registration_ref in policy['evidence_refs'], 'RESOURCE_POLICY_DOES_NOT_BIND_REGISTRATION')
        for directory in roots:
            db.execute('INSERT OR IGNORE INTO storage_roots VALUES(?)', (str(directory),))
        db.commit()
        register_storage(db, root, roots[-1], force=True)
        # Preserve the original accounting boundary, including older roots
        # which may cover the release directory. Count each produced ZIP once
        # even when both its partial and published path lie under raw roots.
        registered_roots = [Path(row[0]) for row in db.execute('SELECT path FROM storage_roots')]
        classified_outputs = []
        for output in conditional_raw_outputs:
            require(type(output['bytes']) is int and output['bytes'] >= 0, 'INVALID_OUTPUT_RESERVATION')
            paths = [safe_path(Path(path)) for path in output['paths']]
            covered = any(path.is_relative_to(directory) for path in paths for directory in registered_roots)
            classified_outputs.append({**output, 'charged_to_existing_raw_roots': covered})
            if covered:
                raw_bytes += output['bytes']
        if conditional_raw_outputs:
            # The raw reservation can conservatively count both loose
            # metadata and its compressed counterpart. All peak/category
            # reservations must cover that same bound as well.
            peak_bytes = max(peak_bytes, raw_bytes)
            additions = {**additions, **{key: max(additions[key], peak_bytes)
                                        for key in ('temporary', 'backup')}}
        evidence_ref = write_evidence(evidence_path, {'schema_version': 'delivery-storage-preflight-v1',
            'created_at': now(), 'operation': operation, 'raw_copy_roots': list(map(str, roots)),
            'additional_raw_bytes': raw_bytes, 'peak_additional_disk_bytes': peak_bytes,
            'category_additions': additions, 'details': details,
            'conditional_output_classification': classified_outputs,
            'classification': 'Original raw roots preserved. ZIP bounds are additionally charged to raw storage whenever any existing raw root covers their partial or published paths.',
            'registration_ref': registration_ref})
        readings = category_reading()
        plan = {'schema_version': 'lqw-local-storage-stage-v1', 'created_at': now(), 'operation': operation,
            'policy_sha256': policy['sha256'], 'raw_copy_roots': list(map(str, roots)),
            'additional_raw_bytes': raw_bytes, 'peak_additional_disk_bytes': peak_bytes,
            'categories': {key: {'used_bytes': readings[key]['bytes'], 'additional_bytes': additions[key],
                'cap_bytes': registration['after'][budget_key]} for key, budget_key in CATEGORY_KEYS.items()},
            'evidence_refs': [evidence_ref, registration_ref]}
        identity = begin_storage_stage(db, plan)
    return identity, plan


def completion_verification(plan, evidence_refs):
    readings = category_reading()
    return {'operation_finished': True, 'raw_roots_reconciled': plan['raw_copy_roots'],
        'category_measurements': {key: item['bytes'] for key, item in readings.items()},
        'evidence_refs': evidence_refs}


def finish(identity, plan, result, evidence_path):
    with ledger() as (db, _), workspace_publish_guards():
        active = active_storage_stages(db)
        require(set(active) == {identity}, 'STORAGE_STAGE_NOT_UNIQUE_ACTIVE')
        saved = active[identity]
        require(canonical(saved) == canonical(plan)
                and hashlib.sha256(canonical(plan)).hexdigest() == identity,
                'DELIVERY_COMPLETION_PLAN_MISMATCH')
        require(current_storage_policy(db)['sha256'] == saved['policy_sha256'],
                'DELIVERY_COMPLETION_POLICY_MISMATCH')
        for expected in saved['evidence_refs']:
            path = safe_path(EVIDENCE / expected['path'], exists=True)
            _, _, actual = read_evidence(path)
            require(actual == expected, 'DELIVERY_COMPLETION_EVIDENCE_CHANGED')
        evidence_ref = write_evidence(evidence_path, {'operation': saved['operation'], 'stage_id': identity,
            'finished_at': now(), 'synchronous_process_finished': True, 'result': result})
        complete_storage_stage(db, identity, completion_verification(saved, [evidence_ref]), evidence_root=EVIDENCE)
    return evidence_ref


def workspace_peak(path):
    with zipfile.ZipFile(path) as archive:
        members = archive.infolist()
        require(len({m.filename for m in members}) == len(members), 'DUPLICATE_ZIP_MEMBER')
        expanded = sum(m.file_size for m in members)
        database = sum(m.file_size for m in members if m.filename == 'workspace.sqlite3')
        require(database > 0, 'MISSING_WORKSPACE_DATABASE')
    # import sanitizing VACUUM can need two extra database copies. After
    # sanitizing ends, the original exported DB is extracted for content scan.
    peak = expanded + 2 * database + 32 * 1024**2 + len(members) * 1024
    return {'expanded_bytes': expanded, 'database_bytes': database, 'members': len(members), 'reserved_bytes': peak}


def compressed_bound(selected):
    """Measure deflate level 6 without materializing a duplicate ZIP on disk."""
    total, inventory = 1024**2, {}
    for path, name in selected:
        require(path.is_file() and not path.is_symlink() and name not in inventory, 'UNSAFE_COMPRESSION_SOURCE')
        compressor = zlib.compressobj(6, zlib.DEFLATED, -15)
        hashed, size, compressed = hashlib.sha256(), 0, 0
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                size += len(block); hashed.update(block); compressed += len(compressor.compress(block))
        compressed += len(compressor.flush())
        # Conservative local/central/Zip64 headers and archive inventory entry.
        total += compressed + 4096 + 4 * len(name.encode('utf-8'))
        inventory[name] = {'bytes': size, 'sha256': hashed.hexdigest()}
    return total, inventory


class BoundedWriter:
    """Refuse bytes before a ZIP write could exceed its reserved file size."""
    def __init__(self, stream, maximum):
        self.stream, self.maximum = stream, maximum

    def write(self, raw):
        require(self.maximum is None or self.stream.tell() + len(raw) <= self.maximum, 'ARCHIVE_EXCEEDS_RESERVED_BYTES')
        return self.stream.write(raw)

    def __getattr__(self, name):
        return getattr(self.stream, name)
