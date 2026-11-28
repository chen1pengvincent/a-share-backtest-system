"""Final publication rebinds the build and transports after packaging work."""
import ast
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import warnings
import zipfile

import pytest

from lqw import build_info
from scripts import package_multiyear_delivery as package


def write_zip(path, members):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', UserWarning)
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, raw in members.items() if isinstance(members, dict) else members:
                archive.writestr(name, raw)


def transport_record(path):
    return {'sha256': package.sha(path), 'bytes': path.stat().st_size}


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(package, 'ROOT', tmp_path)
    # Exercise the real build_identity file-set calculation on synthetic files.
    monkeypatch.setattr(build_info, '__file__', str(tmp_path / 'lqw/build_info.py'))
    installed = tmp_path / 'installed/Local Quant Workbench.app'
    monkeypatch.setattr(package, 'INSTALLED_APP', installed)
    files = {'lqw/__init__.py': b'"synthetic package"\n',
             'lqw/engine.py': b'answer = 1\n', 'requirements.lock': b'synthetic-lock\n',
             'web/package-lock.json': b'{"name":"synthetic"}\n',
             'scripts/app_entry.py': b'print("synthetic")\n',
             'LocalQuantWorkbench.spec': b'# synthetic spec\n',
             'web/dist/index.html': b'<html>synthetic</html>\n',
             'web/dist/assets/main.js': b'const synthetic = true;\n',
             'scripts/delivery_helper.py': b'# extra delivery source\n',
             'tests/test_example.py': b'# extra test\n', 'docs/readme.md': b'synthetic documentation\n'}
    for name, raw in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    manifest = build_info.build_identity()
    manifest['frontend_files'] = {name.removeprefix('web/dist/'): hashlib.sha256(raw).hexdigest()
                                  for name, raw in files.items() if name.startswith('web/dist/')}
    manifest_raw = (json.dumps(manifest, sort_keys=True, indent=2) + '\n').encode()
    manifest_path = tmp_path / 'evidence/build-manifest.json'
    manifest_path.parent.mkdir()
    manifest_path.write_bytes(manifest_raw)
    exe = installed / 'Contents/MacOS/LocalQuantWorkbench'
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b'synthetic executable; never launched\n')
    installed_manifest = installed / 'Contents/Resources/build-manifest.json'
    installed_manifest.parent.mkdir(parents=True)
    installed_manifest.write_bytes(manifest_raw)
    native = tmp_path / 'native.zip'
    native_members = {'Local Quant Workbench.app/Contents/Resources/build-manifest.json': manifest_raw,
                      'Local Quant Workbench.app/Contents/MacOS/LocalQuantWorkbench': exe.read_bytes()}
    write_zip(native, native_members)
    native_record = {**transport_record(native), 'source_sha256': manifest['source_sha256'],
                     'executable_sha256': package.sha(exe),
                     'build_manifest_sha256': hashlib.sha256(manifest_raw).hexdigest()}
    sourcezip = tmp_path / 'source.zip'
    source_members = {'local-quant-workbench/' + name: raw for name, raw in files.items()}
    source_members['local-quant-workbench/evidence/build-manifest.json'] = manifest_raw
    write_zip(sourcezip, source_members)
    materialzip = tmp_path / 'materials.zip'
    write_zip(materialzip, {'synthetic-evidence.txt': b'no workspace or provider database'})
    args = {'manifest': manifest, 'native': native, 'native_record': native_record,
            'sourcezip': sourcezip, 'source_record': transport_record(sourcezip),
            'materialzip': materialzip, 'materialrecord': transport_record(materialzip)}
    return SimpleNamespace(root=tmp_path, args=args, exe=exe, installed_manifest=installed_manifest,
                           manifest_path=manifest_path, native_members=native_members,
                           source_members=source_members)


def test_final_exact_build_and_archives_pass_with_extra_delivery_files(frozen):
    result = package.verify_final_delivery_inputs(**frozen.args)
    assert result['source_files_and_frontend_match_final_native'] is True
    assert result['source_sha256'] == frozen.args['manifest']['source_sha256']
    assert result['source_archive'] == frozen.args['source_record']
    assert result['materials_archive'] == frozen.args['materialrecord']
    assert result['source_file_count'] == 6
    assert result['frontend_file_count'] == 2


@pytest.mark.parametrize('kind', ['modify', 'add', 'remove'])
@pytest.mark.parametrize('area,error', [('source', 'FINAL_SOURCE_IDENTITY_MISMATCH'),
                                      ('frontend', 'FINAL_FRONTEND_IDENTITY_MISMATCH')])
def test_current_file_change_after_packaging_began_blocks(frozen, kind, area, error):
    path = frozen.root / ('lqw/engine.py' if area == 'source' else 'web/dist/assets/main.js')
    if kind == 'remove':
        path.unlink()
    elif kind == 'add':
        path.with_name('additional.py' if area == 'source' else 'additional.js').write_bytes(b'new file')
    else:
        path.write_bytes(b'changed content')
    with pytest.raises(RuntimeError, match=error):
        package.verify_final_delivery_inputs(**frozen.args)


@pytest.mark.parametrize('kind', ['manifest', 'manifest_format', 'installed_manifest', 'installed_exe'])
def test_current_manifest_and_installation_changes_block(frozen, kind):
    if kind == 'manifest':
        changed = {**frozen.args['manifest'], 'app_version': 'changed'}
        frozen.manifest_path.write_text(json.dumps(changed))
        error = 'FINAL_BUILD_MANIFEST_MISMATCH'
    elif kind == 'manifest_format':
        frozen.manifest_path.write_bytes(frozen.manifest_path.read_bytes() + b'\n')
        error = 'FINAL_BUILD_MANIFEST_MISMATCH'
    elif kind == 'installed_manifest':
        frozen.installed_manifest.write_bytes(b'{"changed":true}\n')
        error = 'FINAL_INSTALLED_MANIFEST_MISMATCH'
    else:
        frozen.exe.write_bytes(b'changed installed executable')
        error = 'FINAL_INSTALLED_EXECUTABLE_MISMATCH'
    with pytest.raises(RuntimeError, match=error):
        package.verify_final_delivery_inputs(**frozen.args)


@pytest.mark.parametrize('path_key,label', [('native', 'NATIVE'), ('sourcezip', 'SOURCE'),
                                          ('materialzip', 'MATERIALS')])
def test_archive_changes_after_generation_cannot_keep_old_record(frozen, path_key, label):
    path = frozen.args[path_key]
    with path.open('ab') as stream:
        stream.write(b'additional bytes: still readable as a ZIP')
    with pytest.raises(RuntimeError, match='FINAL_' + label + '_ARCHIVE_IDENTITY_MISMATCH'):
        package.verify_final_delivery_inputs(**frozen.args)


@pytest.mark.parametrize('change,error', [
    ('source_content', 'FINAL_SOURCE_ARCHIVE_MEMBER_MISMATCH'),
    ('frontend_content', 'FINAL_SOURCE_ARCHIVE_MEMBER_MISMATCH'),
    ('manifest', 'FINAL_SOURCE_ARCHIVE_MANIFEST_MISMATCH'),
    ('extra_source', 'FINAL_SOURCE_ARCHIVE_FILE_SET_MISMATCH'),
    ('missing_source', 'FINAL_SOURCE_ARCHIVE_FILE_SET_MISMATCH'),
    ('extra_frontend', 'FINAL_SOURCE_ARCHIVE_FILE_SET_MISMATCH'),
    ('missing_frontend', 'FINAL_SOURCE_ARCHIVE_FILE_SET_MISMATCH'),
    ('duplicate', 'FINAL_ARCHIVE_DUPLICATE_MEMBER'),
])
def test_valid_repacked_source_zip_still_must_match_frozen_build(frozen, change, error):
    members = dict(frozen.source_members)
    prefix = 'local-quant-workbench/'
    if change == 'source_content':
        members[prefix + 'lqw/engine.py'] = b'answer = 2\n'
    elif change == 'frontend_content':
        members[prefix + 'web/dist/assets/main.js'] = b'changed compiled frontend'
    elif change == 'manifest':
        members[prefix + 'evidence/build-manifest.json'] = b'{}'
    elif change == 'extra_source':
        members[prefix + 'lqw/additional.py'] = b'new core file'
    elif change == 'missing_source':
        members.pop(prefix + 'lqw/engine.py')
    elif change == 'extra_frontend':
        members[prefix + 'web/dist/extra.js'] = b'new frontend file'
    elif change == 'missing_frontend':
        members.pop(prefix + 'web/dist/assets/main.js')
    else:
        members = [*members.items(), (prefix + 'lqw/engine.py', b'answer = 1\n')]
    write_zip(frozen.args['sourcezip'], members)
    frozen.args['source_record'] = transport_record(frozen.args['sourcezip'])
    with pytest.raises(RuntimeError, match=error):
        package.verify_final_delivery_inputs(**frozen.args)


@pytest.mark.parametrize('change,error', [('manifest', 'FINAL_NATIVE_MANIFEST_MISMATCH'),
                                        ('exe', 'FINAL_NATIVE_EXECUTABLE_MISMATCH'),
                                        ('duplicate', 'FINAL_ARCHIVE_DUPLICATE_MEMBER')])
def test_repacked_native_zip_is_bound_to_manifest_and_executable(frozen, change, error):
    members = dict(frozen.native_members)
    if change == 'duplicate':
        members = [*members.items(), next(iter(members.items()))]
    else:
        suffix = 'build-manifest.json' if change == 'manifest' else 'LocalQuantWorkbench'
        name = next(name for name in members if name.endswith(suffix))
        members[name] = b'{}' if change == 'manifest' else b'changed native executable'
    write_zip(frozen.args['native'], members)
    frozen.args['native_record'].update(transport_record(frozen.args['native']))
    with pytest.raises(RuntimeError, match=error):
        package.verify_final_delivery_inputs(**frozen.args)


@pytest.mark.parametrize('change,error', [('source', 'FINAL_SOURCE_IDENTITY_MISMATCH'),
                                        ('native', 'FINAL_ARCHIVE_CHANGED_DURING_VERIFICATION')])
def test_edit_during_final_archive_reads_is_also_blocked(frozen, monkeypatch, change, error):
    original = package.zip_sha
    changed = False

    def change_after_read(archive, name):
        nonlocal changed
        result = original(archive, name)
        if not changed and name.startswith('local-quant-workbench/lqw/'):
            changed = True
            path = frozen.root / 'lqw/engine.py' if change == 'source' else frozen.args['native']
            with path.open('ab') as stream:
                stream.write(b'concurrent change')
        return result

    monkeypatch.setattr(package, 'zip_sha', change_after_read)
    with pytest.raises(RuntimeError, match=error):
        package.verify_final_delivery_inputs(**frozen.args)


@pytest.mark.parametrize('target', ['source', 'frontend', 'installed_manifest', 'build_manifest',
                                  'installed_exe', 'new_source', 'new_frontend'])
def test_edit_after_second_executable_hash_still_blocks(frozen, monkeypatch, target):
    original = package.sha
    executable_reads = 0
    targets = {'source': frozen.root / 'lqw/engine.py',
               'frontend': frozen.root / 'web/dist/index.html',
               'installed_manifest': frozen.installed_manifest,
               'build_manifest': frozen.manifest_path, 'installed_exe': frozen.exe,
               'new_source': frozen.root / 'lqw/late_added.py',
               'new_frontend': frozen.root / 'web/dist/late_added.html'}

    def edit_after_last_content_read(path):
        nonlocal executable_reads
        result = original(path)
        if path == frozen.exe:
            executable_reads += 1
            if executable_reads == 2:
                with targets[target].open('ab') as stream:
                    stream.write(b'\nlate change')
        return result

    monkeypatch.setattr(package, 'sha', edit_after_last_content_read)
    with pytest.raises(RuntimeError, match='FINAL_LOCAL_INPUTS_CHANGED_DURING_VERIFICATION'):
        package.verify_final_delivery_inputs(**frozen.args)
    assert executable_reads == 2


def test_final_check_precedes_publication_inside_existing_guards():
    tree = ast.parse(Path(package.__file__).read_text())
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == '_main')
    call = next(node for node in ast.walk(main) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name) and node.func.id == 'verify_final_delivery_inputs')
    guard = next(node for node in ast.walk(main) if isinstance(node, ast.With)
                 and any(isinstance(item.context_expr, ast.Call)
                         and isinstance(item.context_expr.func, ast.Attribute)
                         and item.context_expr.func.attr == 'workspace_publish_guards' for item in node.items))
    assert call in list(ast.walk(guard))
    delivery_write = next(node for node in ast.walk(guard) if isinstance(node, ast.Call)
                          and isinstance(node.func, ast.Name) and node.func.id == 'write_json')
    publish = next(node for node in ast.walk(guard) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute) and node.func.attr == 'rename')
    assert call.lineno < delivery_write.lineno < publish.lineno
