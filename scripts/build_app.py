"""Build an ad-hoc signed arm64 onedir app from locked local dependencies."""
from pathlib import Path
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import sqlite3
import shutil
import tempfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
from lqw.build_info import build_identity
from lqw.native_notifications import APP_NAME, _checked_helper
from scripts.build_notification_helper import build_helper

assert sys.version_info[:3] == (3, 14, 8)
assert sqlite3.sqlite_version_info >= (3, 51, 3)
assert (root / "web/dist/index.html").is_file(), "Build web production assets first"
(root / "build").mkdir(exist_ok=True)
helper = root / "build/native" / APP_NAME
if not helper.exists():
    build_helper(helper)
_checked_helper(helper)
subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(helper)], check=True)
def helper_files(directory):
    return {p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(directory.rglob("*")) if p.is_file()}

# An existing permission belongs to the actual signed helper. Check current
# source by compiling separately; never silently package stale native code.
with tempfile.TemporaryDirectory(prefix="notification-build-check-", dir=root / "build") as directory:
    candidate = build_helper(Path(directory) / APP_NAME)
    if helper_files(candidate) != helper_files(helper):
        raise RuntimeError("通知组件源码与已授权版本不一致；须生成新版本并重新检查系统通知权限。")
manifest = build_identity()
manifest["packaged"] = True
manifest["notification_helper_files"] = helper_files(helper)
manifest["sqlite_extension_sha256"] = hashlib.sha256(Path(__import__("_sqlite3").__file__).read_bytes()).hexdigest()
manifest["frontend_files"] = {p.relative_to(root / "web/dist").as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((root / "web/dist").rglob("*")) if p.is_file()}
(root / "build/build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
env = dict(os.environ, MACOSX_DEPLOYMENT_TARGET="13.0", PYINSTALLER_CONFIG_DIR=str(root / "build/pyinstaller-cache"))
subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", str(root / "LocalQuantWorkbench.spec")], cwd=root, env=env, check=True)
app = root / "dist/Local Quant Workbench.app"
# Preserve the exact signed helper that was authorized in source mode. Rebuilding
# an ad-hoc signed helper can change its designated requirement and permission.
embedded = app / "Contents/Helpers" / APP_NAME
embedded.parent.mkdir(parents=True, exist_ok=True)
shutil.copytree(helper, embedded)
assert helper_files(embedded) == manifest["notification_helper_files"]
subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(app)], check=True)
subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app)], check=True)
metadata = {item.metadata["Name"].lower(): item.version for item in importlib.metadata.distributions(path=[str(app / "Contents/Resources")])}
for package in ("numpy", "arch", "statsmodels"):
    assert metadata.get(package) == importlib.metadata.version(package), f"Missing or mismatched packaged metadata: {package}"
(root / "evidence/bundle-metadata.json").write_text(json.dumps({"status": "passed", "versions": {name: metadata[name] for name in ("numpy", "arch", "statsmodels")}}, indent=2) + "\n")
(root / "evidence/build-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
print(str(app))
