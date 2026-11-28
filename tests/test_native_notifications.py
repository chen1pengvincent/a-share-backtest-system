"""Exercise the app IPC using private temporary files; never call macOS APIs."""
from copy import deepcopy
import json
from pathlib import Path
import plistlib
import subprocess
from types import SimpleNamespace

import pytest

from lqw import native_notifications as native


@pytest.fixture
def helper(tmp_path, monkeypatch):
    app = tmp_path / native.APP_NAME
    binary = app / "Contents/MacOS" / native.EXECUTABLE
    binary.parent.mkdir(parents=True); binary.write_bytes(b"fake"); binary.chmod(0o700)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": native.BUNDLE_ID, "CFBundleExecutable": native.EXECUTABLE}))
    monkeypatch.setattr(native.sys, "platform", "darwin")
    return app


def report_for(request, status="request_accepted_delivery_unknown"):
    return {**{key: request[key] for key in ("schema_version", "action", "request_id", "request_nonce")},
        "bundle_id": native.BUNDLE_ID, "authorization": "authorized", "alert_setting": "enabled", "sound_setting": "enabled",
        "notification_center_setting": "enabled", "alert_style": "banner", "request_accepted": status == "request_accepted_delivery_unknown",
        "delivery_confirmed": False, "status": status}


class Runner:
    def __init__(self, *, mutate=None, body=None, code=0, signature=0, failure=None, mode=0o600, symlink=False):
        self.calls = []; self.mutate = mutate; self.body = body; self.code = code; self.signature = signature
        self.failure = failure; self.mode = mode; self.symlink = symlink; self.requests = []; self.replies = []

    def __call__(self, args, **kwargs):
        self.calls.append((args, kwargs))
        if args[0] == "/usr/bin/codesign":
            return SimpleNamespace(returncode=self.signature)
        if self.failure:
            raise self.failure
        source = Path(args[args.index("--request") + 1]); target = Path(args[args.index("--response") + 1])
        assert source.stat().st_mode & 0o777 == 0o600 and source.parent.stat().st_mode & 0o777 == 0o700
        self.requests.append(json.loads(source.read_text())); self.replies.append(target)
        value = report_for(self.requests[-1])
        if self.mutate:
            self.mutate(value)
        if self.body is not False:
            (target.parent / "other.json" if self.symlink else target).write_text(self.body if isinstance(self.body, str) else json.dumps(value))
            if self.symlink:
                target.symlink_to(target.parent / "other.json")
            else:
                target.chmod(self.mode)
        return SimpleNamespace(returncode=self.code, stdout=b"untrusted stdout is not a report", stderr=b"untrusted system diagnostics")


def invoke(helper, runner, action="send", **kwargs):
    return native.run_notification_helper(action, helper_path=helper, runner=runner, request_id="test-notification-1", **kwargs)


def test_requires_verified_app_and_matching_private_reply(helper):
    runner = Runner()
    result = invoke(helper, runner, message='a quote " and shell $(ignored) 字符')
    assert result["status"] == "request_accepted_delivery_unknown"
    assert result["native_notification"]["delivery_confirmed"] is False
    assert runner.requests[0]["body"] == 'a quote " and shell $(ignored) 字符'
    assert runner.calls[0][0] == ["/usr/bin/codesign", "--verify", "--strict", str(helper)]
    command = runner.calls[1][0]
    assert command[:5] == ["/usr/bin/open", "-W", "-n", "-g", "-a"]
    assert command[5] == str(helper) and not runner.replies[0].exists()
    assert result["notification_error"] is None


@pytest.mark.parametrize("runner", [Runner(body=False), Runner(body="not-json"), Runner(body="[]"), Runner(body="{" + '"x":1,' * 10000 + '"y":1}'), Runner(mode=0o644), Runner(symlink=True), Runner(code=1)])
def test_process_success_and_untrusted_files_never_confirm_acceptance(helper, runner):
    result = invoke(helper, runner)
    assert result["status"] == "request_failed" and result["native_notification"] is None


@pytest.mark.parametrize("change", [
    {"bundle_id": "com.apple.ScriptEditor2"}, {"request_id": "another-notification"}, {"request_nonce": "0" * 32},
    {"action": "authorize"}, {"delivery_confirmed": True}, {"request_accepted": 1}, {"status": "sent"},
    {"authorization": "denied"}, {"alert_setting": "disabled"}, {"alert_style": "none"}, {"extra": "unvalidated"},
    {"error": {"domain": "NSCocoaErrorDomain", "code": 1}}, {"authorization": []},
])
def test_forged_or_contradictory_reports_are_rejected(helper, change):
    result = invoke(helper, Runner(mutate=lambda report: report.update(change)))
    assert result["notification_error"] == "helper_report_invalid"
    assert result["status"] == "request_failed" and result["native_notification"] is None


@pytest.mark.parametrize("authorization,status,alert,style", [
    ("not_determined", "authorization_required", "disabled", "none"),
    ("denied", "authorization_denied", "disabled", "none"),
    ("authorized", "alerts_disabled", "disabled", "none"),
    ("provisional", "alerts_disabled", "disabled", "none"),
    ("unknown", "authorization_unknown", "unknown", "unknown"),
    ("authorized", "timeout", "enabled", "banner"),
])
def test_pending_denied_quiet_or_timed_out_never_claim_submission(helper, authorization, status, alert, style):
    runner = Runner(mutate=lambda report: report.update(authorization=authorization, status=status, alert_setting=alert, alert_style=style, request_accepted=False))
    result = invoke(helper, runner)
    assert result["status"] == "request_failed"
    assert result["native_notification"]["status"] == status
    assert len(runner.requests) == 1 and runner.requests[0]["action"] == "send"


def test_invalid_signature_prevents_app_launch(helper):
    runner = Runner(signature=1)
    assert invoke(helper, runner)["notification_error"] == "helper_signature_invalid"
    assert len(runner.calls) == 1 and not runner.requests


def test_wrong_bundle_identity_prevents_signature_check_or_launch(helper):
    (helper / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "wrong", "CFBundleExecutable": native.EXECUTABLE}))
    runner = Runner()
    assert invoke(helper, runner)["notification_error"] == "helper_unavailable"
    assert runner.calls == []


def test_timeout_never_retries_or_reuses_private_response_paths(helper):
    runner = Runner(failure=subprocess.TimeoutExpired("open", 10))
    first = invoke(helper, runner)
    second = invoke(helper, runner)
    assert first["notification_error"] == second["notification_error"] == "helper_timeout"
    commands = [args for args, _ in runner.calls if args[0] == "/usr/bin/open"]
    assert len(commands) == 2
    paths = [Path(args[args.index("--response") + 1]) for args in commands]
    assert paths[0] != paths[1] and all(not path.parent.exists() for path in paths)


@pytest.mark.parametrize("action,status", [("status", "settings_read"), ("authorize", "authorization_granted")])
def test_status_and_explicit_authorization_do_not_submit_notifications(helper, action, status):
    runner = Runner(mutate=lambda report: report.update(status=status, request_accepted=False))
    result = invoke(helper, runner, action=action)
    assert result["status"] == "completed" and result["native_notification"]["request_accepted"] is False
    command = runner.calls[-1][0]
    assert ("-g" not in command) == (action == "authorize")
    assert runner.calls[-1][1]["timeout"] == (50 if action == "authorize" else 10)


def test_portable_report_validation_rejects_missing_fields():
    request = {"schema_version": native.SCHEMA, "action": "send", "request_id": "valid-id", "request_nonce": "a" * 32}
    good = report_for(request)
    assert native.validate_report(good, action="send", request_id="valid-id") == good
    for key in list(good):
        changed = deepcopy(good); changed.pop(key)
        with pytest.raises(ValueError):
            native.validate_report(changed)


def test_duplicate_reply_fields_are_rejected(helper):
    runner = Runner()
    def duplicated(args, **kwargs):
        result = runner(args, **kwargs)
        if args[0] == "/usr/bin/open":
            path = runner.replies[-1]
            body = path.read_text()
            path.write_text(body[:-1] + ',"request_accepted":true}')
        return result
    assert invoke(helper, duplicated)["notification_error"] == "helper_report_invalid"
