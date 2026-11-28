"""Preserve the installed native bundle in a bounded, verified ZIP.

All source identities, Unix modes and in-bundle symbolic links are checked.
This does not extract another copy of the program or read workspace credentials.
"""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import stat
import subprocess
import zipfile

from scripts import delivery_resources as resources
from scripts.audit_delivery import sha, zip_sha
from scripts.package_multiyear_delivery import write_json

APP = Path('/Applications/Local Quant Workbench.app')
BASE = Path(__file__).resolve().parents[1]
EVIDENCE = BASE / 'evidence/multiyear-research-20261011'
RELEASE = BASE / 'releases/multiyear-research-20261011'


def inventory(app):
    entries = {}
    for path in [app, *sorted(app.rglob('*'))]:
        item = path.lstat()
        name = path.relative_to(app.parent).as_posix()
        mode = item.st_mode
        if stat.S_ISLNK(mode):
            target = os.readlink(path)
            if Path(target).is_absolute() or not path.resolve(strict=True).is_relative_to(app):
                raise ValueError('APP_LINK_ESCAPES_BUNDLE')
            raw = target.encode()
            entry = {'kind': 'symlink', 'target': target, 'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
        elif stat.S_ISREG(mode):
            entry = {'kind': 'file', 'bytes': item.st_size, 'sha256': sha(path)}
        elif stat.S_ISDIR(mode):
            name += '/'
            entry = {'kind': 'directory', 'bytes': 0, 'sha256': hashlib.sha256(b'').hexdigest()}
        else:
            raise ValueError('APP_HAS_SPECIAL_FILE')
        entries[name] = {**entry, 'mode': mode}
    return entries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--revision', required=True)
    parser.add_argument('--registration', type=Path,
                        default=EVIDENCE / 'resource-storage-registration-v2.json')
    args = parser.parse_args()
    if not args.revision.isascii() or not args.revision.replace('-', '').isalnum():
        raise ValueError('INVALID_REVISION')
    # No stage may interrupt a historical source request. This mirrors the
    # packaging entrypoint and intentionally does not request unsealed writes.
    processes = subprocess.check_output(['/bin/ps', '-axo', 'pid=,command='], text=True)
    if any(any(module in line for module in ('-m scripts.resume_historical_market ', '-m scripts.collect_historical_year ',
            '-m scripts.collect_historical_suspensions ', '-m scripts.verify_historical_year ')) for line in processes.splitlines()):
        raise ValueError('HISTORICAL_COLLECTOR_STILL_RUNNING')
    import fcntl
    with (EVIDENCE / 'full-market-write.lock').open('a+b') as market_lock:
        fcntl.flock(market_lock, fcntl.LOCK_EX)
        return build(args.revision, registration_path=args.registration)


def build(revision, *, registration_path=None):
    output = RELEASE / ('Local-Quant-Workbench-' + revision + '.zip')
    partial = output.with_suffix('.zip.partial')
    report = EVIDENCE / (revision + '-archive.json')
    if output.exists() or partial.exists() or report.exists():
        raise ValueError('NEVER_OVERWRITE_NATIVE_ARCHIVE')
    subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(APP)], check=True, capture_output=True)
    manifest = json.loads((APP / 'Contents/Resources/build-manifest.json').read_bytes())
    if manifest != json.loads((BASE / 'evidence/build-manifest.json').read_bytes()):
        raise ValueError('INSTALLED_BUILD_MANIFEST_MISMATCH')
    source = inventory(APP)
    selected = [(APP.parent / name, name) for name, item in source.items() if item['kind'] == 'file']
    bound, frozen = resources.compressed_bound(selected)
    # Regular files were measured with the same deflate implementation. Small
    # links/directories receive an additional conservative per-member bound.
    bound += sum(item['bytes'] + 4096 + 4 * len(name.encode()) for name, item in source.items() if item['kind'] != 'file')
    if any(source[name]['bytes'] != item['bytes'] or source[name]['sha256'] != item['sha256'] for name, item in frozen.items()):
        raise ValueError('APP_CHANGED_DURING_MEASUREMENT')
    metadata = 1024**2 + len(source) * 2048
    # Exclusive publication uses link then unlink. If the process dies between
    # them, both paths remain charged at their full size under path accounting.
    reserved = 2 * bound + metadata
    resources.TEMPORARY.mkdir(parents=True, exist_ok=True)
    stage_id, stage = resources.reserve('native_application_archive', [resources.TEMPORARY], metadata, reserved,
        {'normalised_and_results': 0, 'temporary': reserved, 'backup': reserved},
        {'installed_app': str(APP), 'source_sha256': manifest['source_sha256'],
         'bundle_inventory': source, 'zip_bound_bytes': bound, 'metadata_allowance_bytes': metadata,
         'no_extraction_copy': True, 'publication_two_path_bound_bytes': 2 * bound},
        EVIDENCE / (revision + '-archive-preflight.json'),
        conditional_raw_outputs=[{'paths': [str(partial), str(output)], 'bytes': 2 * bound}],
        registration_path=registration_path)
    with partial.open('xb') as stream:
        with zipfile.ZipFile(resources.BoundedWriter(stream, bound), 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            for name, item in source.items():
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = item['mode'] << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                info.compress_level = 6
                if item['kind'] == 'directory':
                    info.external_attr |= 0x10
                    archive.writestr(info, b'')
                elif item['kind'] == 'symlink':
                    archive.writestr(info, item['target'].encode())
                else:
                    with (APP.parent / name).open('rb') as incoming, archive.open(info, 'w', force_zip64=True) as outgoing:
                        copied, hashed = 0, hashlib.sha256()
                        for block in iter(lambda: incoming.read(1024 * 1024), b''):
                            copied += len(block); hashed.update(block)
                            if copied > item['bytes']:
                                raise ValueError('APP_FILE_CHANGED_DURING_ARCHIVE')
                            outgoing.write(block)
                        if copied != item['bytes'] or hashed.hexdigest() != item['sha256']:
                            raise ValueError('APP_FILE_CHANGED_DURING_ARCHIVE')
        stream.flush(); os.fsync(stream.fileno())
    with zipfile.ZipFile(partial) as archive:
        if len(archive.infolist()) != len(source) or set(archive.namelist()) != set(source):
            raise ValueError('NATIVE_ARCHIVE_MEMBER_SET_MISMATCH')
        for name, item in source.items():
            info = archive.getinfo(name)
            if info.file_size != item['bytes'] or info.external_attr >> 16 != item['mode'] or zip_sha(archive, name) != item['sha256']:
                raise ValueError('NATIVE_ARCHIVE_MEMBER_IDENTITY_MISMATCH')
    if inventory(APP) != source:
        raise ValueError('INSTALLED_APP_CHANGED_BEFORE_PUBLICATION')
    os.link(partial, output)  # Atomic, refuses an existing destination.
    partial.unlink()
    result = {'created_at': datetime.now(timezone.utc).isoformat(), 'archive': str(output),
              'bytes': output.stat().st_size, 'sha256': sha(output), 'source_sha256': manifest['source_sha256'],
              'executable_sha256': sha(APP / 'Contents/MacOS/LocalQuantWorkbench'),
              'members': len(source), 'member_modes_links_and_hashes_verified': True,
              'installed_app_unchanged': True, 'inventory': source, 'resource_stage_id': stage_id}
    write_json(report, result)
    completion = resources.finish(stage_id, stage, {'report': str(report), 'sha256': sha(report),
        'archive_sha256': result['sha256']}, EVIDENCE / (revision + '-archive-completion.json'))
    print(json.dumps({'archive': str(output), 'sha256': result['sha256'], 'completion': completion}), flush=True)


if __name__ == '__main__':
    main()
