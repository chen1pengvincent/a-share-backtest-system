"""Create a new, locally runnable snapshot without touching an older release.

Uses the current Mac's existing Python environment. This is not an installer or
a claim of portability to another Mac; the separately built app bundles libs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lqw.build_info import build_identity
from lqw.native_notifications import APP_NAME
from lqw.store import canonical, utcnow


ENTRY = '''"""Verify the exact saved runtime before starting a local process."""
import hashlib,json,os,platform,sqlite3,sys
from pathlib import Path
entry=Path(__file__).absolute()
if entry.is_symlink() or not entry.is_file():
    raise SystemExit("固定运行入口路径不符。")
root=entry.resolve().parent
manifest_path=root/"runtime-manifest.json"
if manifest_path.is_symlink() or not manifest_path.is_file() or manifest_path.resolve().parent!=root:
    raise SystemExit("固定运行清单路径不符。")
manifest=json.loads(manifest_path.read_text())
if manifest["schema_version"]!="v04-local-runtime-1":
    raise SystemExit("运行清单版本不匹配。")
expected=set()
for item in manifest["runtime_files"]:
    relative=Path(item["path"])
    if relative.is_absolute() or ".." in relative.parts or item["path"] in expected:
        raise SystemExit("运行清单包含无效或重复路径。")
    expected.add(item["path"]); path=root/relative
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
        raise SystemExit("运行文件路径不符。")
    raw=path.read_bytes()
    if len(raw)!=item["bytes"] or hashlib.sha256(raw).hexdigest()!=item["sha256"]:
        raise SystemExit("运行文件已改变，请从保留版本恢复后再启动。")
actual={p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()
        and p.name!=".DS_Store"}
if actual!=expected|{"runtime-manifest.json"}:
    raise SystemExit("运行目录有未登记文件，未启动。")
build=manifest["build_identity"]
if (platform.python_version(),sqlite3.sqlite_version,platform.machine())!=(build["python"],build["sqlite"],build["architecture"]):
    raise SystemExit("运行环境与固定版本不一致。")
if sys.argv[1:]==["--verify"]:
    print(json.dumps({"status":"verified","source_sha256":build["source_sha256"],"files":len(expected)}));raise SystemExit(0)
os.chdir(root);os.environ["PYTHONDONTWRITEBYTECODE"]="1";sys.dont_write_bytecode=True
sys.path.insert(0,str(root))
from lqw.build_info import build_identity
if build_identity()["source_sha256"]!=build["source_sha256"]:
    raise SystemExit("源码内容身份与固定版本不一致。")
args=sys.argv[1:]
if "--workspace" not in args:
    args=["--workspace",manifest["default_workspace"],*args]
sys.argv=["lqw",*args]
from lqw.launcher import main
main()
'''


def fingerprint(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for raw in iter(lambda: stream.read(1024**2), b""):
            digest.update(raw)
    return digest.hexdigest()


def freeze(destination, workspace):
    destination = Path(destination).absolute()
    workspace = Path(workspace).resolve(strict=True)
    if not (workspace / "workspace.sqlite3").is_file():
        raise ValueError("必须指定已存在的独立工作区。")
    if destination.exists() or destination.is_symlink():
        raise FileExistsError("固定运行目录必须为新路径，不能覆盖旧交付。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    build = build_identity()
    paths = {ROOT / name for name in build["files"]}
    for folder in (ROOT / "web/dist", ROOT / "build/native" / APP_NAME):
        if not folder.is_dir() or folder.is_symlink():
            raise ValueError("须先完成界面和原生通知组件构建。")
        for path in folder.rglob("*"):
            if path.is_symlink():
                raise ValueError("固定运行目录不复制符号链接。")
            if path.is_file():
                paths.add(path)
    if not (ROOT / "web/dist/index.html").is_file():
        raise ValueError("缺少已构建界面入口。")
    source_records = []
    for path in sorted(paths):
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
            raise ValueError("运行源文件路径无效。")
        source_records.append({"path": path.relative_to(ROOT).as_posix(), "bytes": path.stat().st_size, "sha256": fingerprint(path)})
    with tempfile.TemporaryDirectory(prefix=".runtime-freeze-", dir=destination.parent) as temporary:
        stage = Path(temporary) / "runtime"
        stage.mkdir()
        for item in source_records:
            path = stage / item["path"]; path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / item["path"], path)
            if path.stat().st_size != item["bytes"] or fingerprint(path) != item["sha256"]:
                raise ValueError("固定过程中源文件改变，未发布运行目录。")
        (stage / "runtime-entry.py").write_text(ENTRY, encoding="utf-8")
        launcher = stage / "打开本轮研究工作台.command"
        launcher.write_text("#!/bin/zsh\nexport PYTHONDONTWRITEBYTECODE=1\nexec " + shlex.quote(sys.executable)
            + " -B " + shlex.quote(str(destination / "runtime-entry.py")) + " \"$@\"\n", encoding="utf-8")
        launcher.chmod(0o755)
        runtime_files = [{"path": path.relative_to(stage).as_posix(), "bytes": path.stat().st_size, "sha256": fingerprint(path)}
                         for path in sorted(stage.rglob("*")) if path.is_file()]
        manifest = {"schema_version": "v04-local-runtime-1", "created_at": utcnow(), "build_identity": build,
            "runtime_files": runtime_files, "default_workspace": str(workspace), "python_executable": sys.executable,
            "source_root": str(ROOT), "scope": "existing Mac Python environment; no credentials or workspace contents copied",
            "launch_command": [sys.executable, "-B", str(destination / "runtime-entry.py"), "--workspace", str(workspace)]}
        (stage / "runtime-manifest.json").write_text(canonical(manifest), encoding="utf-8")
        if build_identity()["source_sha256"] != build["source_sha256"]:
            raise ValueError("固定过程中源码身份改变，未发布运行目录。")
        for item in source_records:
            path = ROOT / item["path"]
            if not path.is_file() or path.stat().st_size != item["bytes"] or fingerprint(path) != item["sha256"]:
                raise ValueError("固定过程中运行原件改变，未发布目录。")
        # mkdir is exclusive even if another process creates an empty directory
        # after our first check. POSIX rename alone would silently replace it.
        # Publish the manifest last: an interrupted new directory cannot start.
        destination.mkdir()
        for path in sorted(stage.iterdir()):
            if path.name != "runtime-manifest.json":
                os.rename(path, destination / path.name)
        os.rename(stage / "runtime-manifest.json", destination / "runtime-manifest.json")
    return {"path": str(destination), "source_sha256": build["source_sha256"], "manifest_sha256": fingerprint(destination / "runtime-manifest.json"),
            "runtime_file_count": len(runtime_files), "runtime_bytes": sum(item["bytes"] for item in runtime_files),
            "workspace": str(workspace), "installed": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--workspace", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(freeze(args.destination, args.workspace), ensure_ascii=False))
