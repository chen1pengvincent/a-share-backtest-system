"""A reviewed nested log exception is bound to one frozen transport only."""
from pathlib import Path
import hashlib
import pytest
from scripts import package_multiyear_delivery as package
from scripts import manage_multiyear_storage_stage as storage


@pytest.fixture
def approved(tmp_path, monkeypatch):
    outer = tmp_path / 'workspaces' / 'source' / 'exports' / 'fixed.lqw.zip'
    outer.parent.mkdir(parents=True)
    outer.write_bytes(b'synthetic transport identity; no real workspace')
    raw = b'{"status":"first",\nprogress output between partial JSON lines\n}\n'
    member = 'daily-inputs/fixed/continuation.log'
    digest = hashlib.sha256(outer.read_bytes()).hexdigest()
    entry = {'archive_path': outer.relative_to(tmp_path).as_posix(),
             'archive_sha256': digest, 'member': member,
             'sha256': hashlib.sha256(raw).hexdigest(),
             'finding': {'kind': 'unparseable_json_content'}}
    monkeypatch.setattr(package, 'ROOT', tmp_path)
    monkeypatch.setattr(storage, 'BASE', tmp_path)
    monkeypatch.setattr(package, 'NON_CREDENTIAL_EXACT_WORKSPACE_EXCEPTIONS', [entry])
    return outer, digest, member, raw


def test_exact_nested_log_is_allowed_but_required_json_is_not(approved):
    outer, digest, member, raw = approved
    assert package.scan_raw(raw, outer.name + ':' + member)
    assert package.scan_workspace_member(raw, outer, digest, member) == []
    assert package.scan_workspace_member(raw, outer, digest, member, require_json=True)


@pytest.mark.parametrize('changed', ['path', 'archive_sha', 'member', 'member_bytes'])
def test_exception_does_not_cover_another_transport_or_member(approved, changed):
    outer, digest, member, raw = approved
    if changed == 'path':
        outer = outer.with_name('another.lqw.zip')
    elif changed == 'archive_sha':
        digest = '0' * 64
    elif changed == 'member':
        member = member.replace('fixed/', 'other/')
    else:
        raw += b'changed\n'
    findings = package.scan_workspace_member(raw, outer, digest, member)
    assert any(x['kind'] == 'unparseable_json_content' for x in findings)


def test_path_alias_cannot_use_the_original_exception(approved):
    outer, digest, member, raw = approved
    alias = outer.with_name('alias.lqw.zip')
    alias.symlink_to(outer)
    # Even an accidentally registered alias must not grant an exception.
    package.NON_CREDENTIAL_EXACT_WORKSPACE_EXCEPTIONS[0]['archive_path'] = alias.relative_to(package.ROOT).as_posix()
    assert package.scan_workspace_member(raw, alias, digest, member)


def test_one_allowed_finding_cannot_hide_an_additional_sensitive_field(approved):
    outer, digest, member, _ = approved
    raw = b'{"api_key":"fixed-synthetic-not-a-real-credential"}'
    package.NON_CREDENTIAL_EXACT_WORKSPACE_EXCEPTIONS[0]['sha256'] = hashlib.sha256(raw).hexdigest()
    findings = package.scan_workspace_member(raw, outer, digest, member)
    assert any(x['kind'] == 'sensitive_field' and x['field'] == '.api_key' for x in findings)


def test_member_exception_does_not_change_the_source_catalog(approved):
    outer, digest, member, raw = approved
    old = list(package.NON_CREDENTIAL_EXACT_SOURCE_EXCEPTIONS)
    package.scan_workspace_member(raw, outer, digest, member)
    assert package.NON_CREDENTIAL_EXACT_SOURCE_EXCEPTIONS == old


@pytest.mark.parametrize('suffix', ['.json', '.jsonl'])
def test_structured_member_never_uses_an_unparseable_log_exception(approved, suffix):
    outer, digest, member, raw = approved
    member = str(Path(member).with_suffix(suffix))
    package.NON_CREDENTIAL_EXACT_WORKSPACE_EXCEPTIONS[0]['member'] = member
    findings = package.scan_workspace_member(raw, outer, digest, member, require_json=False)
    assert any(x['kind'] == 'unparseable_json_content' for x in findings)


def test_jsonl_is_scanned_per_line_and_sensitive_second_line_is_retained(approved):
    outer, digest, member, _ = approved
    member = str(Path(member).with_suffix('.jsonl'))
    good = b'{"status":"first"}\n{"status":"second"}\n'
    assert package.scan_workspace_member(good, outer, digest, member) == []
    bad = b'{"status":"first"}\n{"api_key":"fixed-synthetic-not-a-real-credential"}\n'
    findings = package.scan_workspace_member(bad, outer, digest, member)
    assert any(x['kind'] == 'sensitive_field' and x['path'].endswith(':2') for x in findings)


def test_stable_copy_cannot_claim_a_different_original_transport(approved, tmp_path):
    outer, _, _, _ = approved
    stable = tmp_path / 'stable.lqw.zip'
    stable.write_bytes(b'a different transport')
    with pytest.raises(RuntimeError, match='STABLE_WORKSPACE_TRANSPORT_IDENTITY_MISMATCH'):
        package.validate_workspace_archive(stable, source_archive_path=outer)
