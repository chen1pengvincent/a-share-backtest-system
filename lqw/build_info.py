"""Code identity follows the executed artifact rather than a version label."""
from pathlib import Path
import hashlib
import json
import platform
import sqlite3
import sys

from . import __version__


def build_identity():
    if getattr(sys, "frozen", False):
        path = Path(sys._MEIPASS) / "build-manifest.json"
        if not path.is_file():
            raise RuntimeError("冻结应用缺少构建身份，不能发布研究结果。")
        return json.loads(path.read_text())
    root = Path(__file__).resolve().parents[1]
    files = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted((root / "lqw").glob("*.py"))}
    for name in ("requirements.lock", "web/package-lock.json", "scripts/app_entry.py", "LocalQuantWorkbench.spec",
                 "scripts/build_app.py", "scripts/build_notification_helper.py", "scripts/v04_readiness_freeze_runtime.py",
                 "native/NotificationHelper.m"):
        path = root / name
        if path.is_file():
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    raw = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return {"app_version": __version__, "source_sha256": hashlib.sha256(raw).hexdigest(), "files": files, "packaged": False, "python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "architecture": platform.machine()}


source_identity = build_identity
