import json
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys

import pytest

from lqw import runtime_command


def test_development_and_frozen_commands_preserve_existing_modes(tmp_path,monkeypatch):
    monkeypatch.setattr(runtime_command,"ROOT",tmp_path)
    assert runtime_command.command("--worker")==[sys.executable,"-m","lqw","--worker"]
    monkeypatch.setattr(sys,"frozen",True,raising=False)
    assert runtime_command.command("--worker")==[sys.executable,"--worker"]


def test_launcher_worker_and_background_entries_use_saved_verifier(tmp_path,monkeypatch):
    from lqw import launcher,worker,scheduler,v04_scheduler
    from lqw.store import Store
    root=tmp_path/"runtime";root.mkdir()
    (root/"runtime-manifest.json").write_text("{}")
    entry=root/"runtime-entry.py";entry.write_text("# saved verifier")
    monkeypatch.setattr(runtime_command,"ROOT",root)
    expected=[sys.executable,"-B",str(entry)]
    assert launcher.command("--worker")==[*expected,"--worker"]
    assert worker.entry_command("--task","x")==[*expected,"--task","x"]
    store=Store(tmp_path/"workspace")
    assert scheduler._launchd_config(store)["ProgramArguments"][:3]==expected
    assert v04_scheduler._launchd_config(store)["ProgramArguments"][:3]==expected


@pytest.mark.parametrize("mode",["missing_entry","missing_manifest","entry_link"])
def test_incomplete_fixed_runtime_cannot_fall_back_to_unverified_module(tmp_path,monkeypatch,mode):
    monkeypatch.setattr(runtime_command,"ROOT",tmp_path)
    manifest=tmp_path/"runtime-manifest.json";entry=tmp_path/"runtime-entry.py"
    manifest.write_text("{}");entry.write_text("pass")
    if mode=="missing_entry":entry.unlink()
    if mode=="missing_manifest":manifest.unlink()
    if mode=="entry_link":
        entry.unlink();entry.symlink_to(tmp_path/"outside")
    with pytest.raises(RuntimeError,match="不完整"):
        runtime_command.command("--worker")


def test_real_direct_module_launch_cannot_bypass_saved_file_check(tmp_path,monkeypatch):
    from scripts import v04_readiness_freeze_runtime as freeze
    project=Path(__file__).parents[1]
    root=tmp_path/"source";root.mkdir()
    names=["lqw/__init__.py","lqw/__main__.py","lqw/runtime_command.py"]
    for name in names:
        path=root/name;path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes((project/name).read_bytes())
    for name in ["web/dist/index.html","build/native/"+freeze.APP_NAME+"/Contents/MacOS/helper"]:
        path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text("test fixture")
    workspace=tmp_path/"workspace";workspace.mkdir();(workspace/"workspace.sqlite3").touch()
    build={"files":{name:freeze.fingerprint(root/name) for name in names},"source_sha256":"fixture",
           "python":platform.python_version(),"sqlite":sqlite3.sqlite_version,"architecture":platform.machine()}
    monkeypatch.setattr(freeze,"ROOT",root);monkeypatch.setattr(freeze,"build_identity",lambda:build)
    destination=tmp_path/"fixed"
    freeze.freeze(destination,workspace)
    result=subprocess.run([sys.executable,"-B","-m","lqw","--verify"],cwd=destination,capture_output=True,text=True)
    assert result.returncode==0 and json.loads(result.stdout)["status"]=="verified"
    (destination/"web/dist/index.html").write_text("altered")
    result=subprocess.run([sys.executable,"-B","-m","lqw","--verify"],cwd=destination,capture_output=True,text=True)
    assert result.returncode!=0 and "运行文件已改变" in result.stderr
