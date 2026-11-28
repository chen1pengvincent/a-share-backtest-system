"""Prepare a private development runtime without changing system Python.

Bootstrap with any local Python >=3.10 on Apple Silicon. Source artifacts must
match the official published hashes; the installer is expanded, never installed.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import zipfile

parser = argparse.ArgumentParser(description="准备本机独立运行环境")
parser.add_argument('--offline', action='store_true', help='只使用随交付包保存的安装材料')
args = parser.parse_args()

root = Path(__file__).resolve().parents[1]
assert platform.system() == "Darwin" and platform.machine() == "arm64"
vendor, runtime = root / "vendor", root / ".runtime"
vendor.mkdir(exist_ok=True)
runtime.mkdir(exist_ok=True)
(root / "evidence").mkdir(exist_ok=True)
artifacts = [
    ("https://www.python.org/ftp/python/3.14.8/python-3.14.8-macos11.pkg", "sha256", "507fc086c5c006ff875d344a75b4e67b8fb3c401f1bc4908c6250adb673d4907"),
    ("https://www.python.org/ftp/python/3.14.8/Python-3.14.8.tar.xz", "sha256", "c2215904f02b175596dc49351585104f4bc20341e1c47378b26a2c274360ce73"),
    ("https://www.sqlite.org/2026/sqlite-amalgamation-3530400.zip", "sha3_256", "628a44cfe82c66aed1ccbbe85a562d2e33ebe64b3288981ed76285612227934e"),
]
records = []
for url, algorithm, expected in artifacts:
    path = vendor / url.rsplit("/", 1)[1]
    if not path.exists():
        if args.offline:
            raise SystemExit('离线安装材料缺失：' + path.name)
        subprocess.run(["/usr/bin/curl", "-L", "--fail", "--proto", "=https", url, "-o", str(path)], check=True)
    actual = hashlib.new(algorithm, path.read_bytes()).hexdigest()
    if actual != expected:
        raise SystemExit(f"Hash mismatch: {path.name}; preserved for inspection")
    records.append({"url": url, "file": path.name, "algorithm": algorithm, "digest": expected, "bytes": path.stat().st_size})
signature = subprocess.run(["/usr/sbin/pkgutil", "--check-signature", str(vendor / "python-3.14.8-macos11.pkg")], capture_output=True, text=True, check=True).stdout
(root / "evidence/python-installer-signature.txt").write_text(signature)
expanded = runtime / "python-installer"
if not expanded.exists():
    subprocess.run(["/usr/sbin/pkgutil", "--expand-full", str(vendor / "python-3.14.8-macos11.pkg"), str(expanded)], check=True)
framework = runtime / "Python.framework"
if not framework.exists():
    shutil.copytree(expanded / "Python_Framework.pkg/Payload", framework, symlinks=True)
prefix = framework / "Versions/3.14"
for relative, replacement in [("bin/python3.14", "@loader_path/../Python"), ("Resources/Python.app/Contents/MacOS/Python", "@loader_path/../../../../Python")]:
    target = prefix / relative
    subprocess.run(["/usr/bin/install_name_tool", "-change", "/Library/Frameworks/Python.framework/Versions/3.14/Python", replacement, str(target)], check=True)
    subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(target)], check=True)
python = prefix / "bin/python3.14"
observed = json.loads(subprocess.check_output([str(python), "-c", "import sys,json; print(json.dumps([list(sys.version_info[:3]),sys.base_prefix]))"], text=True))
assert observed == [[3, 14, 8], str(prefix)], "The launcher escaped into a system interpreter"
venv = root / ".venv"
if venv.exists():
    installed = json.loads(subprocess.check_output([str(venv / "bin/python"), "-c", "import sys,json; print(json.dumps([list(sys.version_info[:3]),sys.base_prefix]))"], text=True))
    assert installed == observed, "An incompatible existing venv is preserved; choose a fresh project checkout"
else:
    subprocess.run([str(python), "-m", "venv", str(venv)], check=True)
source = runtime / "src"
source.mkdir(exist_ok=True)
if not (source / "Python-3.14.8").exists():
    with tarfile.open(vendor / "Python-3.14.8.tar.xz") as archive:
        archive.extractall(source, filter="data")
if not (source / "sqlite-amalgamation-3530400").exists():
    with zipfile.ZipFile(vendor / "sqlite-amalgamation-3530400.zip") as archive:
        archive.extractall(source)
subprocess.run([str(venv / "bin/python"), str(root / "scripts/build_sqlite.py")], cwd=root, check=True)
# Existing download directories may be partial or belong to an older lock.
# pip reuses verified files and fetches only the missing locked packages.
if not args.offline:
    subprocess.run([str(venv / "bin/python"), "-m", "pip", "download", "--only-binary=:all:", "--platform", "macosx_13_0_arm64", "--python-version", "3.14", "--implementation", "cp", "--abi", "cp314", "--require-hashes", "-r", str(root / "requirements.lock"), "--dest", str(vendor / "wheels")], cwd=root, check=True)
subprocess.run([str(venv / "bin/python"), "-m", "pip", "install", "--no-index", "--find-links", str(vendor / "wheels"), "--require-hashes", "-r", str(root / "requirements.lock")], cwd=root, check=True)
(root / "evidence/runtime-sources.json").write_text(json.dumps(records, indent=2) + "\n")
print(str(venv / "bin/python"))
