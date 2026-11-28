"""A single round's crash-conservative paid-request ledger, across workspaces.

No application startup or workspace import creates a grant. A separate, explicit
authorization step creates it once. A Keychain anchor binds its location and
complete content hash; missing/corrupt/rolled-back files fail closed.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from . import _filelock as fcntl
import hmac
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import threading
import time
import uuid

from .store import canonical, digest, utcnow
from .timing import continuous_seconds

CAMPAIGN = "2026-10-04-round2-680253235"
ANCHOR_SERVICE = "local-quant-workbench.deepseek-budget"
KEY_SERVICE = "local-quant-workbench.deepseek"
ANCHOR_ACCOUNT = "round2"
MODEL = "deepseek-flash"
INPUT_CAP = 1048576
OUTPUT_CAP = 2048
# Integer nanoyuan avoids rounding down a small charge.
INPUT_RATE = 2000
OUTPUT_RATE = 8000
RESERVE = INPUT_CAP * INPUT_RATE + OUTPUT_CAP * OUTPUT_RATE
LIMIT = 10_000_000_000
MAX_REQUESTS = 20
AMENDED_MAX_REQUESTS = 50
REQUEST_LIMIT_AUTHORIZATION = "2026-10-07-713367102"
STATUS_KEYCHAIN_TIMEOUT = 1


class AIError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class Vault:
    """Generic-password operations. Secrets never occur in argv or stderr."""
    def __init__(self, *, interaction_allowed=True, timeout=15):
        self.interaction_allowed = interaction_allowed
        self.timeout = timeout

    def get(self, service, account, *, optional=False):
        if platform.system() != "Darwin":
            raise AIError("AI_KEYCHAIN_UNAVAILABLE", "AI 凭据与预算锚仅支持本机钥匙串。")
        if not self.interaction_allowed or service == ANCHOR_SERVICE or account.startswith("candidate-"):
            # These entries were created by this executable through Security.
            # Asking a different executable (/usr/bin/security) to read them
            # unnecessarily invokes a different Keychain access identity.
            return self._helper({"op": "get", "service": service, "account": account, "optional": optional})
        try:
            r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
                               capture_output=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise AIError("AI_KEYCHAIN_TIMEOUT", "钥匙串访问超时；没有删除原配置。") from None
        except OSError:
            raise AIError("AI_KEYCHAIN_BLOCKED", "钥匙串访问进程无法启动；原配置保留。") from None
        if r.returncode:
            err = r.stderr.decode(errors="replace").lower()
            if "could not be found" in err or "-25300" in err:
                if optional:
                    return None
                raise AIError("AI_KEY_MISSING", "尚未配置 AI 凭据或本轮预算。")
            raise AIError("AI_KEYCHAIN_BLOCKED", "钥匙串已锁定、访问被拒绝或无法核验；原配置保留。")
        try:
            return r.stdout.decode("utf-8").rstrip("\n")
        except UnicodeError:
            raise AIError("AI_KEYCHAIN_FORMAT", "钥匙串条目格式无法核对。") from None

    def _native_get(self, service, account, *, optional=False):
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        find = security.SecKeychainFindGenericPassword
        find.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p,
                         ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
        find.restype = ctypes.c_int32
        length, value = ctypes.c_uint32(), ctypes.c_void_p()
        sb, ab = service.encode(), account.encode()
        code = find(None, len(sb), sb, len(ab), ab, ctypes.byref(length), ctypes.byref(value), None)
        if code == -25300 and optional:
            return None
        if code == -25300:
            raise AIError("AI_KEY_MISSING", "尚未配置 AI 凭据或本轮预算。")
        if code != 0:
            raise AIError("AI_KEYCHAIN_BLOCKED", "钥匙串访问未获允许或已锁定；没有删除原条目。")
        try:
            if length.value > 65536:
                raise AIError("AI_KEYCHAIN_FORMAT", "钥匙串条目长度不合法。")
            return ctypes.string_at(value, length.value).decode("utf-8")
        except UnicodeError:
            raise AIError("AI_KEYCHAIN_FORMAT", "钥匙串条目格式无法核对。") from None
        finally:
            free = security.SecKeychainItemFreeContent
            free.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            free(None, value)

    def put(self, service, account, value, *, replace=False):
        return self._helper({"op": "put", "service": service, "account": account, "value": value, "replace": replace})

    def has_entry(self, service, account):
        """Check metadata only; existence does not assert unlocked readability."""
        if not self.interaction_allowed:
            value = self._helper({"op": "has_entry", "service": service, "account": account})
            if type(value) is not bool:
                raise AIError("AI_KEYCHAIN_FORMAT", "钥匙串条目状态无法核对；原配置保留。")
            return value
        try:
            result = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-a", account],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise AIError("AI_KEYCHAIN_TIMEOUT", "钥匙串状态读取超时；原配置保留。") from None
        except OSError:
            raise AIError("AI_KEYCHAIN_BLOCKED", "钥匙串状态读取进程无法启动；原配置保留。") from None
        if result.returncode == 0:
            return True
        if result.returncode == 44:  # errSecItemNotFound (-25300) modulo 256
            return False
        raise AIError("AI_KEYCHAIN_BLOCKED", "无法核对凭据是否存在；请检查本机钥匙串。")

    def _native_has_entry(self, service, account):
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        find = security.SecKeychainFindGenericPassword
        find.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p,
                         ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        find.restype = ctypes.c_int32
        sb, ab = service.encode(), account.encode()
        # NULL password length/data requests metadata only, never the API key.
        code = find(None, len(sb), sb, len(ab), ab, None, None, None)
        if code == 0:
            return True
        if code == -25300:
            return False
        raise AIError("AI_KEYCHAIN_BLOCKED", "无法静默核对凭据是否存在；原配置保留。")

    def _disable_user_interaction(self):
        """Called only in the private helper, never in the app/server process."""
        if platform.system() != "Darwin":
            raise AIError("AI_KEYCHAIN_UNAVAILABLE", "当前无法访问本机钥匙串。")
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        disable = security.SecKeychainSetUserInteractionAllowed
        disable.argtypes = [ctypes.c_ubyte]
        disable.restype = ctypes.c_int32
        if disable(False) != 0:
            raise AIError("AI_KEYCHAIN_BLOCKED", "无法禁用本次钥匙串交互；未继续读取。")

    def _helper(self, request):
        # Same executable identity preserves Keychain ACLs. The bounded child
        # may be killed while a system prompt waits; no secret enters argv,
        # files, diagnostics, or an exception's public text.
        from .launcher import command
        if not self.interaction_allowed:
            if request.get("op") not in {"get", "has_entry"}:
                raise AIError("AI_KEYCHAIN_BLOCKED", "后台状态读取不能写入钥匙串。")
            request = {**request, "interaction_allowed": False}
        try:
            result = subprocess.run(command("--ai-vault-helper"), input=canonical(request).encode(),
                                    capture_output=True, timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise AIError("AI_KEYCHAIN_TIMEOUT", "钥匙串访问超时；没有删除原配置。") from None
        except OSError:
            raise AIError("AI_KEYCHAIN_BLOCKED", "钥匙串辅助进程无法启动；原配置保留。") from None
        try:
            response = json.loads(result.stdout)
            if result.returncode or not isinstance(response, dict):
                raise ValueError
            if response.get("ok") is not True:
                code = response.get("code")
                if code not in {"AI_KEY_MISSING", "AI_KEYCHAIN_BLOCKED", "AI_KEYCHAIN_WRITE", "AI_KEYCHAIN_READBACK", "AI_KEYCHAIN_FORMAT", "AI_KEYCHAIN_UNAVAILABLE"}:
                    raise ValueError
                raise AIError(code, "钥匙串操作未完成；原配置保留，AI 请求未自动重试。")
            return response.get("value")
        except (ValueError, UnicodeError) as exc:
            if isinstance(exc, AIError):
                raise
            raise AIError("AI_KEYCHAIN_BLOCKED", "钥匙串辅助进程未返回可核验结果；原配置保留。") from None

    def _native_put(self, service, account, value, *, replace=False):
        if platform.system() != "Darwin" or not isinstance(value, str):
            raise AIError("AI_KEYCHAIN_UNAVAILABLE", "当前无法写入本机钥匙串。")
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        sb, ab, vb = service.encode(), account.encode(), value.encode()
        add = security.SecKeychainAddGenericPassword
        add.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p,
                        ctypes.c_uint32, ctypes.c_char_p, ctypes.c_void_p]
        add.restype = ctypes.c_int32
        code = add(None, len(sb), sb, len(ab), ab, len(vb), vb, None)
        if code == -25299 and replace:
            find = security.SecKeychainFindGenericPassword
            find.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p,
                             ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
            find.restype = ctypes.c_int32
            item = ctypes.c_void_p()
            code = find(None, len(sb), sb, len(ab), ab, None, None, ctypes.byref(item))
            if code == 0:
                try:
                    modify = security.SecKeychainItemModifyAttributesAndData
                    modify.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p]
                    modify.restype = ctypes.c_int32
                    code = modify(item, None, len(vb), vb)
                finally:
                    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
                    cf.CFRelease.argtypes = [ctypes.c_void_p]
                    cf.CFRelease(item)
        if code != 0:
            raise AIError("AI_KEYCHAIN_WRITE", "钥匙串写入未完成；停止 AI 调用，原凭据不切换。")
        if not hmac.compare_digest(self._native_get(service, account), value):
            raise AIError("AI_KEYCHAIN_READBACK", "钥匙串回读不一致；停止 AI 调用。")


def vault_helper():
    """Private pipe-only operation, dispatched before workspace initialization."""
    import sys
    try:
        raw = sys.stdin.buffer.read(70_001)
        value = json.loads(raw)
        if len(raw) > 70_000 or not isinstance(value, dict) or value.get("service") not in {ANCHOR_SERVICE, KEY_SERVICE}:
            raise ValueError
        account = value.get("account")
        if not isinstance(account, str) or not (account in {"primary", ANCHOR_ACCOUNT} or (account.startswith("candidate-") and len(account) == 42 and all(c in "0123456789abcdef" for c in account[10:]))):
            raise ValueError
        vault = Vault()
        if "interaction_allowed" in value:
            if value["interaction_allowed"] is not False or value.get("op") not in {"get", "has_entry"}:
                raise ValueError
            # Process-local setting: no Keychain ACL or system preference changes.
            vault._disable_user_interaction()
            value = {key: item for key, item in value.items() if key != "interaction_allowed"}
            passive = True
        else:
            passive = False
        if value.get("op") == "get" and set(value) == {"op", "service", "account", "optional"} and type(value["optional"]) is bool:
            result = vault._native_get(value["service"], account, optional=value["optional"])
        elif passive and value.get("op") == "has_entry" and set(value) == {"op", "service", "account"}:
            result = vault._native_has_entry(value["service"], account)
        elif value.get("op") == "put" and set(value) == {"op", "service", "account", "value", "replace"} and type(value["replace"]) is bool and isinstance(value["value"], str) and len(value["value"].encode()) <= 65536:
            result = vault._native_put(value["service"], account, value["value"], replace=value["replace"])
        else:
            raise ValueError
        response = {"ok": True, "value": result}
    except AIError as exc:
        response = {"ok": False, "code": exc.code}
    except Exception:
        response = {"ok": False, "code": "AI_KEYCHAIN_BLOCKED"}
    sys.stdout.write(canonical(response))


def money(nanos):
    return f"{nanos // 1_000_000_000}.{nanos % 1_000_000_000:09d}"


class Budget:
    def __init__(self, vault=None):
        self.vault = vault or Vault()
        self._session_local = threading.local()

    def _anchor(self):
        raw = self.vault.get(ANCHOR_SERVICE, ANCHOR_ACCOUNT)
        try:
            a = json.loads(raw)
            if set(a) != {"campaign", "path", "sha256"} or a["campaign"] != CAMPAIGN:
                raise ValueError()
            p = Path(a["path"])
            if not p.is_absolute() or p.is_symlink() or p.resolve() != p or not p.is_dir():
                raise ValueError()
            return a
        except (TypeError, ValueError, OSError):
            raise AIError("AI_BUDGET_UNVERIFIED", "本轮预算位置或校验锚无法核对；不会新建或清零。") from None

    @contextmanager
    def _locked(self, root, *, wait_seconds=0, cancelled=lambda: False):
        fd = os.open(root / "budget.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        deadline = continuous_seconds() + wait_seconds
        contended = False
        try:
            while True:
                if cancelled():
                    raise AIError("AI_CANCELLED", "已取消，未发起付费请求。")
                if contended and continuous_seconds() >= deadline:
                    raise AIError("AI_BUSY", "预算仍被其他操作占用；本次没有发送，请稍后手动重试。")
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    remaining = deadline - continuous_seconds()
                    if remaining <= 0:
                        raise AIError("AI_BUSY", "已有一项 AI 操作在处理，请稍后重试。") from None
                    contended = True
                    time.sleep(min(0.05, remaining))
            yield
        finally:
            os.close(fd)

    @contextmanager
    def _db(self, root):
        p = root / "budget.sqlite3"
        if p.is_symlink() or not p.is_file():
            raise AIError("AI_BUDGET_MISSING", "本轮预算文件缺失，不能通过重建继续调用。")
        db = sqlite3.connect(f"file:{p}?mode=rw", uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA synchronous=FULL")
            yield db
        finally:
            db.close()

    def _read(self, db):
        try:
            policy = json.loads(db.execute("SELECT body FROM policy WHERE id=1").fetchone()[0])
            attempts = [json.loads(row[0]) for row in db.execute("SELECT body FROM attempts ORDER BY ordinal")]
            value = {"policy": policy, "attempts": attempts}
            if policy["campaign"] != CAMPAIGN or type(policy["limit_nanos"]) is not int or policy["limit_nanos"] != LIMIT:
                raise ValueError()
            maximum = policy["max_requests"]
            if type(maximum) is not int or maximum not in {MAX_REQUESTS, AMENDED_MAX_REQUESTS}:
                raise ValueError()
            amendment = policy.get("request_limit_amendment")
            if maximum == MAX_REQUESTS:
                if "request_limit_amendment" in policy:
                    raise ValueError()
            else:
                fields = {"authorization", "from_requests", "to_requests", "limit_nanos", "recorded_at",
                          "request_count_before", "charged_nanos_before", "attempts_sha256_before"}
                if not isinstance(amendment, dict) or set(amendment) != fields:
                    raise ValueError()
                count = amendment["request_count_before"]
                if (amendment["authorization"] != REQUEST_LIMIT_AUTHORIZATION
                        or type(amendment["from_requests"]) is not int or amendment["from_requests"] != MAX_REQUESTS
                        or type(amendment["to_requests"]) is not int or amendment["to_requests"] != AMENDED_MAX_REQUESTS
                        or type(amendment["limit_nanos"]) is not int or amendment["limit_nanos"] != LIMIT
                        or type(count) is not int or not 0 <= count <= min(MAX_REQUESTS, len(attempts))
                        or not isinstance(amendment["recorded_at"], str) or not amendment["recorded_at"]
                        or type(amendment["charged_nanos_before"]) is not int
                        or amendment["charged_nanos_before"] != sum(a["charged_nanos"] for a in attempts[:count])
                        or amendment["attempts_sha256_before"] != digest(attempts[:count])):
                    raise ValueError()
            if len(attempts) > maximum or sum(a["charged_nanos"] for a in attempts) > LIMIT:
                raise ValueError()
            return value
        except (sqlite3.DatabaseError, TypeError, ValueError, KeyError, IndexError):
            raise AIError("AI_BUDGET_CORRUPT", "预算账本结构或累计值不合法，调用已停止。") from None

    def _bind(self, root, value):
        self.vault.put(ANCHOR_SERVICE, ANCHOR_ACCOUNT, canonical({"campaign": CAMPAIGN, "path": str(root), "sha256": digest(value)}), replace=True)

    def initialize(self, root):
        """Only invoked by the one-time authorization CLI, never by app/UI."""
        root = Path(root).absolute()
        if self.vault.get(ANCHOR_SERVICE, ANCHOR_ACCOUNT, optional=True) is not None or root.exists():
            raise AIError("AI_GRANT_EXISTS", "本轮授权或预算目录已经存在；不能重复授权以重置限额。")
        if root.parent.resolve() != root.parent:
            raise AIError("AI_BUDGET_PATH", "预算目录不能经过符号链接。")
        root.mkdir(mode=0o700)
        db = sqlite3.connect(root / "budget.sqlite3")
        policy = {"campaign": CAMPAIGN, "limit_nanos": LIMIT, "max_requests": MAX_REQUESTS,
                  "created_at": utcnow(), "closed": False, "credential_account": "primary"}
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("CREATE TABLE policy(id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL)")
            db.execute("CREATE TABLE attempts(ordinal INTEGER PRIMARY KEY,body TEXT NOT NULL)")
            db.execute("INSERT INTO policy VALUES(1,?)", (canonical(policy),))
            db.commit()
        finally:
            db.close()
        os.chmod(root / "budget.sqlite3", 0o600)
        # Anchor failure leaves a nonempty directory; initialize cannot reset it.
        self._bind(root, {"policy": policy, "attempts": []})
        return self.summary()

    @contextmanager
    def session(self, *, wait_seconds=0, cancelled=lambda: False):
        a = self._anchor()
        root = Path(a["path"])
        with self._locked(root, wait_seconds=wait_seconds, cancelled=cancelled), self._db(root) as db:
            # Re-read after the lock; another process may have settled meanwhile.
            a = self._anchor()
            if Path(a["path"]) != root:
                raise AIError("AI_BUDGET_MOVED", "预算位置发生变化，调用停止。")
            value = self._read(db)
            if not hmac.compare_digest(digest(value), a["sha256"]):
                raise AIError("AI_BUDGET_ROLLBACK", "预算账本与钥匙串记录不一致，可能中断或回退；不会自动释放预算。")
            session = (db, root, value)
            previous = getattr(self._session_local, "active", None)
            self._session_local.active = session
            try:
                yield session
            finally:
                self._session_local.active = previous

    @contextmanager
    def use_session(self, session=None, *, wait_seconds=0, cancelled=lambda: False):
        """Reuse only this instance's live, same-thread authenticated session."""
        if session is None:
            with self.session(wait_seconds=wait_seconds, cancelled=cancelled) as active:
                yield active
        else:
            if getattr(self._session_local, "active", None) is not session:
                raise AIError("AI_BUDGET_SESSION", "预算操作已结束或不属于当前操作，未继续调用。")
            yield session

    def _save(self, db, root, value):
        with db:
            db.execute("UPDATE policy SET body=? WHERE id=1", (canonical(value["policy"]),))
            for i, attempt in enumerate(value["attempts"], 1):
                db.execute("INSERT INTO attempts VALUES(?,?) ON CONFLICT(ordinal) DO UPDATE SET body=excluded.body", (i, canonical(attempt)))
        # A crash between commit and anchor blocks future calls (never refunds).
        self._bind(root, value)

    def summary(self):
        with self.session() as (_, _, value):
            return self.describe(value)

    def amend_request_limit(self, authorization):
        """Append the specific recorded amendment; never initialize or refund."""
        if authorization != REQUEST_LIMIT_AUTHORIZATION:
            raise AIError("AI_AUTHORIZATION_REQUIRED", "次数调整必须对应本次明确授权，不能自动扩大。")
        with self.session() as session:
            policy, attempts = session[2]["policy"], session[2]["attempts"]
            if policy["closed"]:
                raise AIError("AI_ROUND_CLOSED", "已关闭的授权不能通过调整次数重新开启。")
            if policy["max_requests"] == AMENDED_MAX_REQUESTS:
                return self.describe(session[2])
            amendment = {"authorization": authorization, "from_requests": MAX_REQUESTS,
                "to_requests": AMENDED_MAX_REQUESTS, "limit_nanos": LIMIT, "recorded_at": utcnow(),
                "request_count_before": len(attempts), "charged_nanos_before": sum(a["charged_nanos"] for a in attempts),
                "attempts_sha256_before": digest(attempts)}
            policy.update(max_requests=AMENDED_MAX_REQUESTS, request_limit_amendment=amendment)
            self._save(*session)
            return self.describe(session[2])

    @staticmethod
    def describe(value):
        charged = sum(a["charged_nanos"] for a in value["attempts"])
        changes = value["policy"].get("credential_changes", [])
        last_change = ({key: changes[-1][key] for key in ("activation_id", "workspace_id", "root_task_id", "activated_at")}
                       if changes else None)
        return {"campaign": CAMPAIGN, "request_count": len(value["attempts"]), "request_limit": value["policy"]["max_requests"],
                "budget_cny": money(LIMIT), "charged_upper_bound_cny": money(charged),
                "remaining_cny": money(LIMIT-charged), "per_request_reservation_cny": money(RESERVE),
                "closed": value["policy"]["closed"], "actual_invoice_verified": False,
                "last_credential_activation": last_change,
                "accounting": "成功用量按高峰未命中价上界记账；未知用量保留整笔预留，不等同供应商实际账单。",
                "attempts": value["attempts"]}

    @staticmethod
    def credential_operation(account, *, workspace_id, root_task_id):
        if (not isinstance(account, str) or len(account) != 42 or not account.startswith("candidate-")
                or any(c not in "0123456789abcdef" for c in account[10:])
                or not isinstance(workspace_id, str) or not 1 <= len(workspace_id) <= 128
                or any(ord(c) < 33 or ord(c) > 126 for c in workspace_id)
                or not isinstance(root_task_id, str) or len(root_task_id) != 37
                or not root_task_id.startswith("task-")
                or any(c not in "0123456789abcdef" for c in root_task_id[5:])):
            raise AIError("AI_KEY_REFERENCE", "候选凭据或原始任务引用不合法。")
        return {"candidate_account": account, "workspace_id": workspace_id, "root_task_id": root_task_id}

    def reserve(self, session, *, purpose, payload_sha256, price_evidence, credential_operation=None):
        db, root, value = session
        if credential_operation is not None:
            if (purpose != "credential_probe" or not isinstance(credential_operation, dict)
                    or set(credential_operation) != {"candidate_account", "workspace_id", "root_task_id"}):
                raise AIError("AI_KEY_REFERENCE", "连接验证与候选凭据引用不一致。")
            credential_operation = self.credential_operation(
                credential_operation["candidate_account"], workspace_id=credential_operation["workspace_id"],
                root_task_id=credential_operation["root_task_id"])
        if value["policy"]["closed"]:
            raise AIError("AI_ROUND_CLOSED", "本轮付费授权已关闭；本地功能继续可用。")
        if len(value["attempts"]) >= value["policy"]["max_requests"]:
            raise AIError("AI_REQUEST_LIMIT", f"本轮 {value['policy']['max_requests']} 次请求已用完；失败和重试也计数。")
        if sum(a["charged_nanos"] for a in value["attempts"]) + RESERVE > LIMIT:
            raise AIError("AI_BUDGET_LIMIT", "余额不足以预留本次最大可能费用，未发送请求。")
        attempt = {"id": "ai-" + uuid.uuid4().hex, "ordinal": len(value["attempts"])+1,
                   "purpose": purpose, "payload_sha256": payload_sha256, "started_at": utcnow(),
                   "status": "reserved_unknown_usage", "charged_nanos": RESERVE,
                   "reservation_nanos": RESERVE, "model": MODEL, "max_output_tokens": OUTPUT_CAP,
                   "price_evidence": price_evidence}
        if credential_operation is not None:
            attempt["credential_operation"] = credential_operation
        value["attempts"].append(attempt)
        self._save(db, root, value)
        return attempt

    def settle(self, session, attempt, *, usage=None, status):
        db, root, value = session
        if usage is not None:
            if not isinstance(usage, dict):
                raise AIError("AI_USAGE_INVALID", "供应商用量不是合法对象，保留整笔费用预留。")
            prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
            total = usage.get("total_tokens")
            if type(prompt) is not int or not 0 <= prompt <= INPUT_CAP or type(output) is not int or not 0 <= output <= OUTPUT_CAP or type(total) is not int or total != prompt+output:
                raise AIError("AI_USAGE_INVALID", "供应商用量无法核对，保留整笔费用预留。")
            attempt["usage"] = {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": total}
            attempt["charged_nanos"] = prompt*INPUT_RATE + output*OUTPUT_RATE
        attempt.update(status=status, finished_at=utcnow())
        self._save(db, root, value)

    def close(self):
        with self.session() as s:
            s[2]["policy"]["closed"] = True
            self._save(*s)
            return self.describe(s[2])

    def activation_for(self, *, workspace_id, root_task_id, account, session=None):
        with self.use_session(session) as s:
            matching = [item for item in s[2]["policy"].get("credential_changes", [])
                        if item["workspace_id"] == workspace_id and item["root_task_id"] == root_task_id and item["candidate_account"] == account]
            if not matching:
                return None
            item = matching[-1]
            return {key: item[key] for key in ("activation_id", "workspace_id", "root_task_id", "activated_at")} | {
                "currently_selected": s[2]["policy"]["credential_account"] == account}

    def validated_credential_probe(self, account, *, workspace_id, root_task_id, session=None):
        operation = self.credential_operation(account, workspace_id=workspace_id, root_task_id=root_task_id)
        with self.use_session(session) as s:
            for attempt in reversed(s[2]["attempts"]):
                proof = attempt.get("validated_response")
                if (attempt.get("purpose") == "credential_probe" and attempt.get("status") == "validated"
                        and attempt.get("model") == MODEL and attempt.get("response_model") == MODEL
                        and attempt.get("credential_operation") == operation and isinstance(proof, dict)
                        and set(proof) == {"output_sha256", "validated_at"}
                        and isinstance(proof["output_sha256"], str) and len(proof["output_sha256"]) == 64
                        and all(c in "0123456789abcdef" for c in proof["output_sha256"])
                        and isinstance(proof["validated_at"], str) and proof["validated_at"]):
                    return {"status": "verified", "synthetic_connection_test": True,
                            "ai_attempt_id": attempt["id"], "output_sha256": proof["output_sha256"],
                            "payload_sha256": attempt["payload_sha256"], "model": MODEL,
                            "requested_model": MODEL, "response_model": MODEL}
            return None

    def activate_candidate(self, account, *, workspace_id, root_task_id, attempt_id, session=None):
        with self.use_session(session) as s:
            if s[2]["policy"]["closed"]:
                raise AIError("AI_ROUND_CLOSED", "本轮付费授权已关闭，未继续切换候选凭据。")
            proof = self.validated_credential_probe(account, workspace_id=workspace_id,
                                                    root_task_id=root_task_id, session=s)
            if proof is None or proof["ai_attempt_id"] != attempt_id:
                raise AIError("AI_KEY_NOT_VERIFIED", "缺少与本次候选凭据和原始任务绑定的验证记录，未切换凭据。")
            self.vault.get(KEY_SERVICE, account)
            change = {"activation_id": "activation-"+uuid.uuid4().hex, "workspace_id": workspace_id,
                      "root_task_id": root_task_id, "previous_account": s[2]["policy"]["credential_account"],
                      "candidate_account": account, "activated_at": utcnow(), "ai_attempt_id": attempt_id}
            s[2]["policy"].setdefault("credential_changes", []).append(change)
            s[2]["policy"]["credential_account"] = account
            self._save(*s)
            return {key: change[key] for key in ("activation_id", "workspace_id", "root_task_id", "activated_at")}
