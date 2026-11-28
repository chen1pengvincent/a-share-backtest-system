"""Loopback session protection and macOS Keychain credential handling."""
from __future__ import annotations

import ctypes
import hmac
import os
import platform
import secrets
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass

SERVICE = "local-quant-workbench.tushare"


class CredentialError(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class Keychain:
    """No plaintext fallback, request-body logs, or tokens in process args.

    The bootstrap item is created by the user through security's hidden prompt.
    Its current value is read on every call, never cached across reconfiguration.
    """
    def __init__(self, store, *, provider="tushare"):
        if provider not in {"tushare", "tickflow"}:
            raise ValueError("不支持的凭据来源")
        self.store = store
        self.service = "local-quant-workbench." + provider
        self.reference_key = "credential_" + provider
        self.label = "Tushare" if provider == "tushare" else "TickFlow"

    def current_account(self):
        if self.store.meta("credentials_require_setup", False) and not self.store.meta(self.reference_key):
            return "unconfigured-" + self.store.meta("instance_id")
        return self.store.meta(self.reference_key, "primary")

    def get(self, account=None):
        if platform.system() != "Darwin":
            raise CredentialError("KEYCHAIN_UNAVAILABLE", "凭据仅支持 macOS 钥匙串。")
        try:
            result = subprocess.run(["/usr/bin/security", "find-generic-password", "-a", account or self.current_account(), "-s", self.service, "-w"], capture_output=True, timeout=30)
        except subprocess.TimeoutExpired:
            raise CredentialError("KEYCHAIN_TIMEOUT", "钥匙串访问尚未完成，请检查系统提示。") from None
        if result.returncode:
            # Do not surface tool stderr: it may expose untrusted item metadata.
            error = result.stderr.decode("utf-8", errors="replace").lower()
            if "could not be found" in error or "-25300" in error:
                raise CredentialError("TOKEN_MISSING", f"尚未配置 {self.label} 密钥。")
            if "interaction is not allowed" in error or "-25308" in error:
                raise CredentialError("KEYCHAIN_LOCKED", "钥匙串已锁定或当前不允许交互，请解锁后重试。")
            if "canceled" in error or "cancelled" in error or "denied" in error or "authorization" in error:
                raise CredentialError("KEYCHAIN_DENIED", "钥匙串访问被拒绝；原凭据仍保留。")
            raise CredentialError("KEYCHAIN_UNVERIFIED", "本次无法核验钥匙串；原凭据仍保留。")
        token = result.stdout.decode("utf-8").strip()
        if not token:
            raise CredentialError("TOKEN_EMPTY", "钥匙串条目为空。")
        return token

    def status(self):
        # Metadata lookup does not read the credential value or request access.
        if platform.system() != "Darwin":
            return {"configured": False, "status": "unavailable", "message": "当前平台不支持 macOS 钥匙串"}
        try:
            result = subprocess.run(["/usr/bin/security", "find-generic-password", "-a", self.current_account(), "-s", self.service], capture_output=True, timeout=5)
        except subprocess.TimeoutExpired:
            return {"configured": None, "status": "unverified", "message": "钥匙串状态待核验"}
        if result.returncode == 0:
            return {"configured": True, "status": "configured_unverified", "message": "存在凭据条目；连接、接口权限和覆盖需分别验证"}
        text = result.stderr.decode(errors="replace").lower()
        if "could not be found" in text:
            return {"configured": False, "status": "missing", "message": "尚未配置 Token"}
        return {"configured": None, "status": "unverified", "message": "钥匙串可能锁定或拒绝访问；未删除凭据"}

    def save_verified(self, token: str):
        """Caller must validate the candidate through the data provider first."""
        if not isinstance(token, str) or not 8 <= len(token.strip()) <= 512 or any(ord(c) < 32 for c in token):
            raise CredentialError("TOKEN_FORMAT", "Token 格式不合法。")
        if platform.system() != "Darwin":
            raise CredentialError("KEYCHAIN_UNAVAILABLE", "凭据仅支持 macOS 钥匙串。")
        token = token.strip()
        account = "candidate-" + uuid.uuid4().hex
        security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        create = security.SecKeychainAddGenericPassword
        create.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_void_p]
        create.restype = ctypes.c_int32
        service_bytes, account_bytes, secret_bytes = self.service.encode(), account.encode(), token.encode()
        result = create(None, len(service_bytes), service_bytes, len(account_bytes), account_bytes, len(secret_bytes), secret_bytes, None)
        if result != 0:
            raise CredentialError("KEYCHAIN_WRITE_FAILED", "新凭据未能写入钥匙串，原凭据继续保留。")
        # Readback must succeed before the persistent reference switches.
        if not hmac.compare_digest(self.get(account), token):
            raise CredentialError("KEYCHAIN_READBACK_FAILED", "新凭据回读校验失败，仍使用原凭据。")
        self.store.set_meta(self.reference_key, account)
        return {"configured": True, "status": "saved", "reference": account}


@dataclass
class Session:
    csrf: str
    expires: float


class SessionGuard:
    def __init__(self, host: str, *, ttl=12 * 3600):
        if not host.startswith("127.0.0.1:") or not host.split(":")[-1].isdigit():
            raise ValueError("服务仅允许精确 IPv4 回环地址与端口。")
        self.host = host
        self.origin = "http://" + host
        self.ttl = ttl
        self.bootstrap_nonce = secrets.token_urlsafe(32)
        self.bootstrap_expires = time.monotonic() + 300
        self.sessions: dict[str, Session] = {}
        self._lock = threading.Lock()

    def renew_bootstrap(self):
        with self._lock:
            self.bootstrap_nonce = secrets.token_urlsafe(32)
            self.bootstrap_expires = time.monotonic() + 300
            return self.bootstrap_nonce

    def exchange(self, nonce):
        with self._lock:
            if not isinstance(nonce, str) or not nonce.isascii() or not self.bootstrap_nonce or time.monotonic() > self.bootstrap_expires or not hmac.compare_digest(nonce, self.bootstrap_nonce):
                raise PermissionError("启动会话已失效，请重新打开应用。")
            self.bootstrap_nonce = ""
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            self.sessions[token] = Session(csrf, time.monotonic() + self.ttl)
            return token, csrf

    def validate(self, token):
        session = self.sessions.get(token or "")
        if not session or time.monotonic() > session.expires:
            if token:
                self.sessions.pop(token, None)
            raise PermissionError("会话未建立或已过期，请从应用重新打开。")
        return session

    def request_allowed(self, *, host, origin, method, cookie, csrf, bootstrap=False):
        if host != self.host:
            raise PermissionError("拒绝不匹配的本机地址。")
        if origin is not None and origin != self.origin:
            raise PermissionError("拒绝跨站请求。")
        if method not in ("GET", "HEAD") and origin != self.origin:
            raise PermissionError("状态修改必须来自当前应用页面。")
        if bootstrap:
            return None
        session = self.validate(cookie)
        if method not in ("GET", "HEAD") and (not isinstance(csrf, str) or not csrf.isascii() or not hmac.compare_digest(csrf, session.csrf)):
            raise PermissionError("请求缺少有效的操作校验码。")
        return session
