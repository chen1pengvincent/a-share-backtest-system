#!/usr/bin/env python3
"""Configure TickFlow via a hidden native dialog and macOS Keychain.

The key stays in process memory, an HTTPS authentication header and Keychain.
Neither command arguments, files, console output nor workspace metadata contain
the secret. Cancelling or failed validation leaves any previous key active.
"""
from pathlib import Path
import argparse
import json
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lqw.security import Keychain, CredentialError
from lqw.store import Store
from lqw.tickflow_provider import TickFlowClient

DIALOG = '''
activate
try
    set answer to display dialog "请输入 TickFlow API Key。输入会隐藏；验证通过后保存到这台 Mac 的钥匙串，供本地回测系统使用。" default answer "" with hidden answer with title "配置 TickFlow 数据源" buttons {"取消", "验证并保存"} default button "验证并保存" cancel button "取消" giving up after 600
    if gave up of answer then return "__CANCELLED__"
    return text returned of answer
on error number -128
    return "__CANCELLED__"
end try
'''


def prompt_key():
    if platform.system() != "Darwin":
        raise CredentialError("KEYCHAIN_UNAVAILABLE", "隐藏输入与钥匙串配置需要 macOS")
    try:
        result = subprocess.run(["/usr/bin/osascript", "-e", DIALOG], capture_output=True, timeout=620)
    except subprocess.TimeoutExpired:
        return None
    if result.returncode:
        raise CredentialError("DIALOG_FAILED", "未能打开本机密钥输入框")
    answer = result.stdout.decode("utf-8").rstrip("\r\n")
    return None if answer == "__CANCELLED__" else answer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, default=ROOT / "workspaces/daily-research-v3")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    chain = Keychain(Store(args.workspace), provider="tickflow")
    if args.status:
        print(json.dumps(chain.status(), ensure_ascii=False))
        return 0
    try:
        candidate = prompt_key()
        if candidate is None:
            print(json.dumps({"status": "cancelled", "saved": False}))
            return 2
        with TickFlowClient(candidate) as client:
            result = client.request("/v1/instruments", {"symbols": "600000.SH"})
        if not result["accepted"] or not isinstance(result["data"], list) or not any(
                row.get("symbol") == "600000.SH" for row in result["data"] if isinstance(row, dict)):
            print(json.dumps({"status": "validation_failed", "reason": result["status"], "saved": False}))
            return 3
        chain.save_verified(candidate)
        print(json.dumps({"status": "saved_and_verified", "provider": "tickflow",
                          "storage": "macOS Keychain", "secret_in_project_files": False}, ensure_ascii=False))
        return 0
    except CredentialError as exc:
        print(json.dumps({"status": exc.code, "saved": False}, ensure_ascii=False))
        return 4
    except Exception as exc:
        # No exception strings: an HTTP/library exception could carry a secret.
        print(json.dumps({"status": "setup_failed", "exception_type": type(exc).__name__}, ensure_ascii=False))
        return 5


if __name__ == "__main__":
    sys.exit(main())
