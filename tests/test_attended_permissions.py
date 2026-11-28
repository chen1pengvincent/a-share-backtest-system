"""No live Keychain or model calls: audit the attended preflight boundaries."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

PATH = Path(__file__).resolve().parents[1] / 'scripts/attended_permissions.py'
spec = importlib.util.spec_from_file_location('attended_permissions', PATH)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def test_designated_requirement_on_stdout_is_read_and_wrong_identity_rejected(tmp_path, monkeypatch):
    app = tmp_path / 'Fixed.app'
    resources = app / 'Contents/Resources'; resources.mkdir(parents=True)
    (resources/'build-manifest.json').write_text(json.dumps({'source_sha256':m.SOURCE,'packaged':True,'files':{}}))
    monkeypatch.setattr(m,'APP',app)
    monkeypatch.setattr(m,'sha',lambda p: m.MANIFEST_SHA if p.name=='build-manifest.json' else m.EXECUTABLE_SHA)
    identity = [m.CDHASH]
    def run(args,**kw):
        return SimpleNamespace(returncode=0,stdout=(f'# designated => cdhash H"{identity[0]}"\n'.encode() if '-d' in args else b''),stderr=b'Signature=adhoc\n')
    monkeypatch.setattr(m.subprocess,'run',run)
    assert m.verify_fixed_app()==app/'Contents/MacOS/LocalQuantWorkbench'
    identity[0]='0'*40
    with pytest.raises(m.AIError) as error:m.verify_fixed_app()
    assert error.value.code=='FIXED_SIGNATURE_CHANGED'


def test_new_aware_window_only():
    now = datetime(2026, 10, 7, 10, tzinfo=timezone.utc)
    assert m.check_window((now-timedelta(minutes=1)).isoformat(), (now+timedelta(minutes=30)).isoformat(), 'user-message-1', now) > now
    for start, end in [('2026-10-07T05:14:41+00:00', '2026-10-07T07:14:41+00:00'),
                       ('2026-10-07T10:00:00', '2026-10-07T11:00:00'),
                       ((now+timedelta(minutes=1)).isoformat(), (now+timedelta(minutes=30)).isoformat()),
                       (now.isoformat(), (now+timedelta(hours=3)).isoformat())]:
        with pytest.raises(m.AIError, match='新的在场时间'):
            m.check_window(start, end, 'user-message-1', now)


def test_failed_permission_is_not_automatically_retried():
    old = {'identity': {'app': 'fixed'}, 'status': 'blocked', 'state_change_reference': 'user-change-1'}
    for reference in [None, 'user-change-1']:
        with pytest.raises(m.AIError) as error:
            m.check_repeat(old, old['identity'], reference)
        assert error.value.code == 'PERMISSION_STATE_UNCHANGED'
    m.check_repeat(old, old['identity'], 'user-change-2')


def test_success_is_not_reprompted():
    old = {'identity': {'app': 'fixed'}, 'status': 'permission_access_ready'}
    with pytest.raises(m.AIError) as error:
        m.check_repeat(old, old['identity'], 'another-turn')
    assert error.value.code == 'PERMISSION_ALREADY_READY'


@pytest.mark.parametrize('interactive,timeout', [(False, 3), (True, 180)])
def test_only_fixed_native_reader_and_bounded_wait(interactive, timeout):
    calls = []
    def run(args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps({'ok': True, 'value': 'not-a-real-key'}).encode())
    vault = m.FixedAppVault(Path('/fixed/app'), 'candidate-current', interactive=interactive, runner=run)
    assert vault.get(m.KEY_SERVICE, 'candidate-current') == 'not-a-real-key'
    assert len(calls) == 1 and calls[0][0] == ['/fixed/app', '--ai-vault-helper']
    request = json.loads(calls[0][1]['input'])
    assert request['op'] == 'get' and calls[0][1]['timeout'] == timeout
    assert request.get('interaction_allowed') is (None if interactive else False)
    assert 'not-a-real-key' not in str(calls)


def test_no_other_keychain_item_or_writes():
    vault = m.FixedAppVault(Path('/fixed/app'), 'candidate-current', interactive=True,
                            runner=lambda *a, **k: pytest.fail('out-of-scope process'))
    with pytest.raises(m.AIError):
        vault.get(m.KEY_SERVICE, 'candidate-other')
    with pytest.raises(m.AIError):
        vault.get('another-service', 'candidate-current')
    with pytest.raises(m.AIError):
        vault.put(m.ANCHOR_SERVICE, m.ANCHOR_ACCOUNT, 'replacement')


def test_timeout_is_one_attempt_and_does_not_expose_partial_output():
    calls = []
    def run(*args, **kwargs):
        calls.append(1)
        raise subprocess.TimeoutExpired(args[0], kwargs['timeout'], output=b'not-a-real-key')
    vault = m.FixedAppVault(Path('/fixed/app'), 'candidate-current', interactive=True, runner=run)
    with pytest.raises(m.AIError) as error:
        vault.get(m.KEY_SERVICE, 'candidate-current')
    assert error.value.code == 'AI_KEYCHAIN_TIMEOUT' and len(calls) == 1
    assert 'not-a-real-key' not in str(error.value)


@pytest.mark.parametrize('raw', [b'not-a-real-key', b'{"ok":false,"code":"not-a-real-key"}', b'{"ok":true,"value":123}'])
def test_bad_helper_response_cannot_leak_content(raw):
    vault = m.FixedAppVault(Path('/fixed/app'), 'candidate-current', interactive=True,
                            runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout=raw))
    with pytest.raises(m.AIError) as error:
        vault.get(m.KEY_SERVICE, 'candidate-current')
    assert 'not-a-real-key' not in str(error.value)


def test_expired_during_preparation_stops_before_next_read():
    vault = m.FixedAppVault(Path('/fixed/app'), 'candidate-current', interactive=True,
                            deadline=m.utcnow()-timedelta(seconds=1),
                            runner=lambda *a, **k: pytest.fail('expired window'))
    with pytest.raises(m.AIError) as error:
        vault.get(m.KEY_SERVICE, 'candidate-current')
    assert error.value.code == 'ATTENDED_WINDOW_EXPIRED'


@pytest.mark.parametrize('persistent', [False, True])
def test_allow_once_does_not_count_as_persistent_readiness(monkeypatch, persistent):
    before = {'policy': {'credential_account': 'candidate-current'}, 'attempts': [{'charged_nanos': 3272000}]}
    monkeypatch.setattr(m, 'read_ledger', lambda p: before)
    calls = []
    class FakeVault:
        def __init__(self, *a, interactive, **k): self.interactive = interactive
        def get(self, service, account, **kw):
            calls.append((self.interactive, service))
            if not self.interactive and not persistent:
                raise m.AIError('AI_KEYCHAIN_BLOCKED', 'not persisted')
            return json.dumps({'sha256': m.digest(before)}) if service == m.ANCHOR_SERVICE else 'not-a-real-key'
    class FakeBudget:
        def __init__(self, vault): self.vault = vault
        @contextmanager
        def session(self):
            self.vault.get(m.ANCHOR_SERVICE, m.ANCHOR_ACCOUNT)
            yield (None, m.ROOT/'.ai-round2', before)
    monkeypatch.setattr(m, 'FixedAppVault', FakeVault)
    monkeypatch.setattr(m, 'Budget', FakeBudget)
    record = {'status': 'started', 'model_requests': 0, 'model_features_tested': False}
    if not persistent:
        with pytest.raises(m.AIError): m.run_preflight({}, Path('/fixed/app'), m.utcnow()+timedelta(minutes=10), record)
        assert record['status'] == 'started' and len(calls) == 2
    else:
        m.run_preflight({}, Path('/fixed/app'), m.utcnow()+timedelta(minutes=10), record)
        assert record['status'] == 'permission_access_ready' and record['fresh_process_passive_checks'] == 2
        assert record['model_requests'] == 0 and record['model_features_tested'] is False


def test_ledger_movement_is_not_accepted(monkeypatch):
    before = {'policy': {'credential_account': 'candidate-current'}, 'attempts': []}
    monkeypatch.setattr(m, 'read_ledger', lambda p: before)
    class FakeVault:
        def __init__(self,*a,**kw): pass
        def get(self,*a,**kw): return '{}'
    class FakeBudget:
        def __init__(self,*a,**kw): pass
        @contextmanager
        def session(self): yield None, Path('/wrong/ledger'), before
    monkeypatch.setattr(m,'FixedAppVault',FakeVault);monkeypatch.setattr(m,'Budget',FakeBudget)
    with pytest.raises(m.AIError) as error:
        m.run_preflight({},Path('/fixed/app'),m.utcnow()+timedelta(minutes=10),{})
    assert error.value.code=='LEDGER_CONCURRENT_CHANGE'
