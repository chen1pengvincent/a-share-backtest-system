"""One attended permission preparation for the already-frozen native app.

No model request, Keychain write, ACL edit, credential export or UI automation.
The operator confirms a fresh time window before using --check. A failed
attempt is not retried without a new, explicit state-change reference.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.ai_budget import AIError, Budget, Vault, ANCHOR_SERVICE, ANCHOR_ACCOUNT, KEY_SERVICE
from lqw.store import canonical, digest

APP = Path('/Applications/Local Quant Workbench.app')
SOURCE = '43c101cc444863dbd1016965505f7fa87e17f38389ed7f1ecd086d9262373043'
MANIFEST_SHA = 'adc119a283755ab0bb1a17c3a7a7c8691009ca5e0cdb73466e0da30e5c676d81'
EXECUTABLE_SHA = '102c4b4d0aebe41e18ad3f5e411067da6d3242b7a54d83b9821a7d0704d897e3'
CDHASH = 'a5e2ffa5be5ec37159181d954888bd5d9a5bcaee'
PLAN = ROOT / 'evidence/round2/attended-permission-plan.json'
STATE = ROOT / '.acceptance-state'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def utcnow():
    return datetime.now(timezone.utc)


def check_window(start, end, reference, now=None):
    try:
        begin, finish = datetime.fromisoformat(start), datetime.fromisoformat(end)
        now = now or utcnow()
        if begin.tzinfo is None or finish.tzinfo is None:
            raise ValueError
        if not begin <= now < finish or not 0 < (finish - begin).total_seconds() <= 7200:
            raise ValueError
        if not isinstance(reference, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{3,160}', reference):
            raise ValueError
    except (ValueError, TypeError):
        raise AIError('ATTENDED_WINDOW_REQUIRED', '请先在聊天确认新的在场时间；旧窗口和无时区时间不能使用。') from None
    return finish


def check_repeat(previous, identity, change_reference):
    if previous and previous.get('identity') == identity:
        if previous.get('status') == 'permission_access_ready':
            raise AIError('PERMISSION_ALREADY_READY', '此轮已经通过；正常操作使用原许可，不重新弹窗。')
        if not change_reference or change_reference == previous.get('state_change_reference'):
            raise AIError('PERMISSION_STATE_UNCHANGED', '此前核验未完成；先处理已记录的系统状态，不能重复弹窗。')
    if change_reference and not re.fullmatch(r'[A-Za-z0-9_.:-]{3,160}', change_reference):
        raise AIError('PERMISSION_STATE_REFERENCE', '状态变化说明引用无效；未进行系统读取。')


def verify_fixed_app():
    manifest_path = APP / 'Contents/Resources/build-manifest.json'
    executable = APP / 'Contents/MacOS/LocalQuantWorkbench'
    if APP.is_symlink() or sha(manifest_path) != MANIFEST_SHA or sha(executable) != EXECUTABLE_SHA:
        raise AIError('FIXED_APP_CHANGED', '安装位置或程序内容已变化；先重新核对版本，不能沿用本计划。')
    manifest = json.loads(manifest_path.read_text())
    if manifest['source_sha256'] != SOURCE or manifest['packaged'] is not True:
        raise AIError('FIXED_APP_CHANGED', '当前不是本次固定应用。')
    # The local read-only Budget implementation must match the frozen code.
    for name, expected in manifest['files'].items():
        if sha(ROOT / name) != expected:
            raise AIError('FIXED_SOURCE_CHANGED', '本地核对程序依赖已变化，不能借用旧应用证据。')
    done = subprocess.run(['/usr/bin/codesign', '--verify', '--deep', '--strict', str(APP)],
                          capture_output=True, timeout=30)
    info = subprocess.run(['/usr/bin/codesign', '-d', '-r-', '--verbose=4', str(APP)],
                          capture_output=True, timeout=15)
    signature_output = info.stdout.decode(errors='replace') + '\n' + info.stderr.decode(errors='replace')
    if done.returncode or info.returncode or f'# designated => cdhash H"{CDHASH}"' not in signature_output.splitlines():
        raise AIError('FIXED_SIGNATURE_CHANGED', '应用签名核验不符；没有读取钥匙串。')
    return executable


def read_ledger(plan):
    path = ROOT / '.ai-round2/budget.sqlite3'
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        value = Budget()._read(db)
    policy, attempts = value['policy'], value['attempts']
    before = plan['original_request_count']
    if (policy['max_requests'] != 50 or policy['limit_nanos'] != 10_000_000_000
            or policy['closed'] or len(attempts) < before
            or digest(attempts[:before]) != plan['original_attempts_sha256']
            or sum(x['charged_nanos'] for x in attempts[:before]) != plan['original_charged_nanos']
            or hashlib.sha256(policy['credential_account'].encode()).hexdigest() != plan['selected_reference_sha256']):
        raise AIError('LEDGER_HISTORY_CHANGED', '次数、金额、历史费用或选中凭据与准备记录不同；请先核对变化。')
    return value


class FixedAppVault(Vault):
    """Read only, always the pinned executable, including legacy entry names."""
    def __init__(self, executable, account, *, interactive, deadline=None, runner=subprocess.run):
        super().__init__(interaction_allowed=interactive, timeout=180 if interactive else 3)
        self.executable, self.account, self.deadline, self.runner = executable, account, deadline, runner

    def get(self, service, account, *, optional=False):
        if (service, account) not in {(ANCHOR_SERVICE, ANCHOR_ACCOUNT), (KEY_SERVICE, self.account)}:
            raise AIError('PERMISSION_SCOPE', '不在本次两项凭据读取范围内。')
        request = {'op': 'get', 'service': service, 'account': account, 'optional': optional}
        if not self.interaction_allowed:
            request['interaction_allowed'] = False
        timeout = self.timeout
        if self.deadline:
            timeout = min(timeout, (self.deadline - utcnow()).total_seconds())
        if timeout <= 0:
            raise AIError('ATTENDED_WINDOW_EXPIRED', '本次在场窗口已结束，未继续读取。')
        try:
            done = self.runner([str(self.executable), '--ai-vault-helper'],
                               input=canonical(request).encode(), capture_output=True, timeout=timeout,
                               cwd='/private/tmp')
        except subprocess.TimeoutExpired:
            raise AIError('AI_KEYCHAIN_TIMEOUT', '系统提示等待结束；未重试，未发送模型请求。') from None
        except OSError:
            raise AIError('AI_KEYCHAIN_BLOCKED', '无法启动固定应用读取入口。') from None
        try:
            response = json.loads(done.stdout)
            if done.returncode or not isinstance(response, dict) or response.get('ok') is not True:
                code = response.get('code') if isinstance(response, dict) else None
                if code not in {'AI_KEY_MISSING', 'AI_KEYCHAIN_BLOCKED', 'AI_KEYCHAIN_FORMAT', 'AI_KEYCHAIN_UNAVAILABLE'}:
                    code = 'AI_KEYCHAIN_BLOCKED'
                raise AIError(code, '系统未允许此次读取；不自动重试、不发送模型请求。')
            result = response.get('value')
            if result is None and optional:
                return None
            if not isinstance(result, str) or len(result.encode()) > 65536:
                raise ValueError
            return result
        except (ValueError, UnicodeError) as exc:
            if isinstance(exc, AIError):
                raise
            raise AIError('AI_KEYCHAIN_FORMAT', '读取结果无法核对；原始内容不写入日志。') from None

    def put(self, *args, **kwargs):
        raise AIError('READ_ONLY_PREFLIGHT', '本入口不能写钥匙串。')


def check_key(vault, account):
    value = vault.get(KEY_SERVICE, account)
    valid = 8 <= len(value) <= 512 and all(33 <= ord(c) <= 126 for c in value)
    del value
    if not valid:
        raise AIError('AI_KEY_FORMAT', '已读取的条目格式无法用于原调用链；不显示内容。')


def run_preflight(plan, executable, deadline, record):
    before = read_ledger(plan)
    account = before['policy']['credential_account']
    interactive = FixedAppVault(executable, account, interactive=True, deadline=deadline)
    passive = FixedAppVault(executable, account, interactive=False, deadline=deadline)
    # One prompt for the anchor, followed by a new process with prompts off.
    raw = interactive.get(ANCHOR_SERVICE, ANCHOR_ACCOUNT)
    del raw
    with Budget(passive).session() as session:
        if session[1] != ROOT / '.ai-round2' or session[2] != before:
            raise AIError('LEDGER_CONCURRENT_CHANGE', '读取期间账本发生变化；先核对，再安排测试。')
        record['anchor_verified_without_prompt'] = True
        check_key(interactive, account)
        for _ in range(2):
            check_key(passive, account)
            anchor = json.loads(passive.get(ANCHOR_SERVICE, ANCHOR_ACCOUNT))
            if anchor['sha256'] != digest(before):
                raise AIError('AI_BUDGET_ROLLBACK', '静默复核预算摘要不符。')
        record['fresh_process_passive_checks'] = 2
    after = read_ledger(plan)
    if before != after:
        raise AIError('LEDGER_CONCURRENT_CHANGE', '准备期间账本发生变化；没有自动继续。')
    record.update(status='permission_access_ready', request_count=len(after['attempts']),
                  charged_nanos=sum(x['charged_nanos'] for x in after['attempts']),
                  key_readability_verified=True, ledger_unchanged=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description='固定应用的集中权限准备；默认只检查文件，不弹窗。')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--window-start')
    parser.add_argument('--window-end')
    parser.add_argument('--confirmation-reference')
    parser.add_argument('--state-change-reference')
    args = parser.parse_args(argv)
    record = None
    lock_fd = None
    try:
        executable = verify_fixed_app()
        plan = json.loads(PLAN.read_text())
        before = read_ledger(plan)
        summary = {'app_path': str(APP), 'source_sha256': SOURCE,
                   'request_count': len(before['attempts']), 'request_limit': 50,
                   'budget_limit_nanos': 10_000_000_000,
                   'charged_nanos': sum(x['charged_nanos'] for x in before['attempts']),
                   'keychain_accesses': 0, 'model_requests': 0,
                   'status': 'files_and_ledger_checked_permission_not_retested'}
        if not args.check:
            print(json.dumps(summary, ensure_ascii=False))
            return 0
        deadline = check_window(args.window_start, args.window_end, args.confirmation_reference)
        identity = {'app': EXECUTABLE_SHA, 'selected_reference': plan['selected_reference_sha256']}
        STATE.mkdir(mode=0o700, exist_ok=True)
        if STATE.is_symlink():
            raise AIError('PERMISSION_STATE_PATH', '准备记录目录不能是链接。')
        lock_fd = os.open(STATE / 'permission.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise AIError('PERMISSION_PREPARATION_BUSY', '已有权限准备正在等待；不要重复启动。') from None
        previous_path = STATE / 'permission-last-attempt.json'
        previous = json.loads(previous_path.read_text()) if previous_path.exists() else None
        check_repeat(previous, identity, args.state_change_reference)
        record = {'schema': 'lqw-attended-permission-result-v1', 'status': 'started',
                  'started_at_utc': utcnow().isoformat(), 'identity': identity,
                  'app_path': str(APP), 'source_sha256': SOURCE, 'app_manifest_sha256': MANIFEST_SHA,
                  'user_confirmation_reference': args.confirmation_reference,
                  'state_change_reference': args.state_change_reference,
                  'window_start': args.window_start, 'window_end': args.window_end,
                  'model_requests': 0, 'keychain_writes': 0, 'acl_modified': False,
                  'model_features_tested': False, 'web_interaction_tested': False,
                  'anchor_verified_without_prompt': False, 'key_readability_verified': False}
        previous_path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
        print('请只在macOS系统窗口处理这份固定应用的两项读取。若提供“始终允许”，它仅针对所示程序及条目。等待期间请勿点击AI提交。', flush=True)
        run_preflight(plan, executable, deadline, record)
    except AIError as exc:
        if record is not None:
            record.update(status='blocked', code=exc.code)
        print(json.dumps({'status': 'blocked', 'code': exc.code, 'message': str(exc)}, ensure_ascii=False))
        return 2
    except Exception as exc:
        if record is not None:
            record.update(status='failed', failure_type=type(exc).__name__)
        print(json.dumps({'status': 'failed', 'failure_type': type(exc).__name__,
                          'message': '准备未完成；未输出底层凭据内容，不自动重试。'}, ensure_ascii=False))
        return 3
    finally:
        if record is not None:
            record['ended_at_utc'] = utcnow().isoformat()
            path = ROOT / 'evidence/round2' / ('attended-permission-result-' + uuid.uuid4().hex + '.json')
            path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
            (STATE / 'permission-last-attempt.json').write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
            print(json.dumps({'status': record['status'], 'report': str(path)}, ensure_ascii=False))
        if lock_fd is not None:
            os.close(lock_fd)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
