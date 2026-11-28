"""macOS notifications through an identified app and a checked private reply.

Importing this module neither launches an app nor requests notification access.
Only the explicit ``authorize`` action may show the system permission dialog.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile
import uuid

BUNDLE_ID = "local.quant.workbench.notifications"
APP_NAME = "Local Quant Notifications.app"
EXECUTABLE = "LocalQuantNotifications"
SCHEMA = "lqw-native-notification-1"
MAX_REPLY_BYTES = 65536
_ACTIONS = {"status", "authorize", "send"}
_STATUSES = {
    "status": {"settings_read", "request_failed", "timeout", "helper_identity_invalid"},
    "authorize": {"authorization_granted", "authorization_denied", "authorization_unknown", "request_failed", "timeout", "helper_identity_invalid"},
    "send": {"authorization_required", "authorization_denied", "authorization_unknown", "alerts_disabled", "request_accepted_delivery_unknown", "request_failed", "timeout", "helper_identity_invalid"},
}
_FIELDS = {"schema_version", "bundle_id", "action", "request_id", "request_nonce", "authorization", "alert_setting", "sound_setting", "notification_center_setting", "alert_style", "request_accepted", "delivery_confirmed", "status"}


def validate_report(report, *, action=None, request_id=None, request_nonce=None):
    """Reject an incomplete, contradictory or unrelated helper response."""
    if not isinstance(report, dict) or set(report) not in (_FIELDS, _FIELDS | {"error"}):
        raise ValueError("notification_report_fields")
    if report["schema_version"] != SCHEMA or report["bundle_id"] != BUNDLE_ID:
        raise ValueError("notification_report_identity")
    actual_action = report["action"]
    if not isinstance(actual_action, str) or actual_action not in _ACTIONS or (action is not None and actual_action != action):
        raise ValueError("notification_report_action")
    for key, expected, pattern in (("request_id", request_id, r"[A-Za-z0-9_.-]{1,256}"), ("request_nonce", request_nonce, r"[a-f0-9]{32}")):
        if not isinstance(report[key], str) or not re.fullmatch(pattern, report[key]) or (expected is not None and report[key] != expected):
            raise ValueError("notification_report_request")
    if not isinstance(report["status"], str) or report["status"] not in _STATUSES[actual_action]:
        raise ValueError("notification_report_status")
    if not isinstance(report["authorization"], str) or report["authorization"] not in {"not_determined", "denied", "authorized", "provisional", "unknown"}:
        raise ValueError("notification_report_authorization")
    for field in ("alert_setting", "sound_setting", "notification_center_setting"):
        if not isinstance(report[field], str) or report[field] not in {"enabled", "disabled", "not_supported", "unknown"}:
            raise ValueError("notification_report_setting")
    if not isinstance(report["alert_style"], str) or report["alert_style"] not in {"none", "banner", "alert", "unknown"}:
        raise ValueError("notification_report_style")
    if type(report["request_accepted"]) is not bool or report["delivery_confirmed"] is not False:
        raise ValueError("notification_report_delivery")
    accepted = report["status"] == "request_accepted_delivery_unknown"
    if report["request_accepted"] != accepted:
        raise ValueError("notification_report_acceptance")
    if accepted and (actual_action != "send" or report["authorization"] != "authorized" or report["alert_setting"] != "enabled" or report["alert_style"] not in {"banner", "alert"} or "error" in report):
        raise ValueError("notification_report_visible_permission")
    if report["status"] == "authorization_required" and report["authorization"] != "not_determined":
        raise ValueError("notification_report_required")
    if report["status"] == "authorization_denied" and report["authorization"] != "denied":
        raise ValueError("notification_report_denied")
    if report["status"] == "authorization_granted" and report["authorization"] != "authorized":
        raise ValueError("notification_report_granted")
    if "error" in report:
        error = report["error"]
        if not isinstance(error, dict) or set(error) != {"domain", "code"} or not isinstance(error["domain"], str) or not 1 <= len(error["domain"]) <= 256 or type(error["code"]) is not int:
            raise ValueError("notification_report_error")
    return report


def helper_candidates():
    if getattr(sys, "frozen", False):
        # The packaged executable and its helper must belong to the same app.
        return [Path(sys.executable).resolve().parents[1] / "Helpers" / APP_NAME]
    root = Path(__file__).resolve().parents[1]
    return [root / "build" / "native" / APP_NAME,
            Path("/Applications/Local Quant Workbench.app/Contents/Helpers") / APP_NAME]


def _checked_helper(path):
    path = Path(path).resolve(strict=True)
    with (path / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    binary = path / "Contents/MacOS" / EXECUTABLE
    if path.suffix != ".app" or info.get("CFBundleIdentifier") != BUNDLE_ID or info.get("CFBundleExecutable") != EXECUTABLE or not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError("notification_helper_identity")
    return path


def _read_reply(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o077 or metadata.st_size > MAX_REPLY_BYTES:
            raise ValueError("notification_reply_file")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            body = stream.read(MAX_REPLY_BYTES + 1)
        if len(body) > MAX_REPLY_BYTES:
            raise ValueError("notification_reply_size")
        def unique_object(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("notification_reply_duplicate_field")
                value[key] = item
            return value
        return json.loads(body, object_pairs_hook=unique_object)
    finally:
        os.close(descriptor)


def run_notification_helper(action, *, request_id=None, message="", helper_path=None, runner=subprocess.run):
    """Launch exactly once; process success alone is never notification success.

    ``status`` is read-only. ``authorize`` is for an explicit setup action.
    The scheduler calls only ``send`` and never silently requests permission.
    """
    if action not in _ACTIONS or not isinstance(message, str) or len(message) > 4096:
        raise ValueError("notification_request")
    request_id = request_id or "notification-" + uuid.uuid4().hex
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,256}", request_id):
        raise ValueError("notification_request_id")
    result = {"status": "unavailable", "return_code": None, "notification_error": None, "native_notification": None}
    if sys.platform != "darwin":
        return {**result, "notification_error": "platform_unsupported"}
    candidates = [helper_path] if helper_path is not None else helper_candidates()
    helper = None
    for candidate in candidates:
        try:
            helper = _checked_helper(candidate)
            break
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
    if helper is None:
        return {**result, "notification_error": "helper_unavailable"}
    try:
        signature = runner(["/usr/bin/codesign", "--verify", "--strict", str(helper)], stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=5, check=False)
        if type(signature.returncode) is not int or signature.returncode != 0:
            return {**result, "notification_error": "helper_signature_invalid"}
    except (OSError, subprocess.TimeoutExpired):
        return {**result, "notification_error": "helper_signature_unavailable"}
    request = {"schema_version": SCHEMA, "action": action, "request_id": request_id, "request_nonce": uuid.uuid4().hex,
               "title": "本地量化工作台", "body": message}
    result["status"] = "request_failed"
    with tempfile.TemporaryDirectory(prefix="lqw-notification-") as directory:
        os.chmod(directory, 0o700)
        request_path, response_path = Path(directory) / "request.json", Path(directory) / "response.json"
        descriptor = os.open(request_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(request, stream, ensure_ascii=False)
        args = ["/usr/bin/open", "-W", "-n"]
        if action != "authorize":
            args.append("-g")
        args += ["-a", str(helper), "--args", "--request", str(request_path), "--response", str(response_path)]
        try:
            process = runner(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=50 if action == "authorize" else 10, check=False)
            result["return_code"] = process.returncode
            if type(process.returncode) is not int or process.returncode != 0:
                result["notification_error"] = "helper_launch_failed"
                return result
            report = validate_report(_read_reply(response_path), action=action, request_id=request_id, request_nonce=request["request_nonce"])
        except subprocess.TimeoutExpired:
            result["notification_error"] = "helper_timeout"
            return result
        except (OSError, ValueError, TypeError, RecursionError):
            result["notification_error"] = "helper_report_invalid"
            return result
        result["native_notification"] = report
        if action == "send" and report["request_accepted"]:
            result["status"] = "request_accepted_delivery_unknown"
        elif action != "send" and report["status"] in {"settings_read", "authorization_granted", "authorization_denied", "authorization_unknown"}:
            result["status"] = "completed"
        return result
