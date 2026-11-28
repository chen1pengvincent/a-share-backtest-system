"""A fixed local runtime must fail closed and never replace a prior release."""
import json
import platform
import sqlite3
import subprocess
import sys

import pytest

from scripts import v04_readiness_freeze_runtime as runtime


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    for name in ("lqw/__init__.py", "web/dist/index.html", "build/native/" + runtime.APP_NAME + "/Contents/MacOS/helper"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test-only runtime content")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "workspace.sqlite3").touch()
    build = {"files": {"lqw/__init__.py": runtime.fingerprint(root / "lqw/__init__.py")},
             "source_sha256": "test-source", "python": platform.python_version(),
             "sqlite": sqlite3.sqlite_version, "architecture": platform.machine()}
    monkeypatch.setattr(runtime, "ROOT", root)
    monkeypatch.setattr(runtime, "build_identity", lambda: build)
    return root, workspace, tmp_path / "release"


def verify(path):
    return subprocess.run([sys.executable, "-B", str(path / "runtime-entry.py"), "--verify"],
                          capture_output=True, text=True)


def test_saved_runtime_verifies_then_rejects_tampering(candidate):
    _, workspace, destination = candidate
    result = runtime.freeze(destination, workspace)
    assert result["installed"] is False
    assert json.loads(verify(destination).stdout)["status"] == "verified"
    (destination / "web/dist/index.html").write_text("changed")
    assert verify(destination).returncode != 0


def test_extra_source_is_rejected(candidate):
    _, workspace, destination = candidate
    runtime.freeze(destination, workspace)
    (destination / "lqw/unlisted.py").write_text("extra")
    assert verify(destination).returncode != 0


def test_direct_entry_rejects_manifest_symlink(candidate):
    _, workspace, destination = candidate
    runtime.freeze(destination, workspace)
    manifest=destination/"runtime-manifest.json"
    external=destination.parent/"external-manifest.json"
    manifest.rename(external)
    manifest.symlink_to(external)
    result=verify(destination)
    assert result.returncode != 0 and "清单路径不符" in result.stderr


def test_bytecode_is_not_exempt_from_fixed_runtime_inventory(candidate):
    _, workspace, destination = candidate
    runtime.freeze(destination, workspace)
    cached=destination/"lqw/__pycache__/unregistered.cpython-314.pyc"
    cached.parent.mkdir();cached.write_bytes(b"unregistered bytecode")
    result=verify(destination)
    assert result.returncode != 0 and "未登记文件" in result.stderr


def test_existing_release_is_preserved(candidate):
    _, workspace, destination = candidate
    destination.mkdir()
    old = destination / "prior-version"
    old.write_text("preserve")
    with pytest.raises(FileExistsError):
        runtime.freeze(destination, workspace)
    assert old.read_text() == "preserve"


def test_directory_created_during_copy_is_not_replaced(candidate, monkeypatch):
    _, workspace, destination = candidate
    original = runtime.shutil.copy2
    def copy_and_race(*args, **kwargs):
        result = original(*args, **kwargs)
        destination.mkdir(exist_ok=True)
        return result
    monkeypatch.setattr(runtime.shutil, "copy2", copy_and_race)
    with pytest.raises(FileExistsError):
        runtime.freeze(destination, workspace)
    assert list(destination.iterdir()) == []


def test_source_change_during_copy_is_not_published(candidate, monkeypatch):
    root, workspace, destination = candidate
    original = runtime.shutil.copy2
    def copy_then_change(*args, **kwargs):
        result = original(*args, **kwargs)
        (root / "lqw/__init__.py").write_text("changed after copying")
        return result
    monkeypatch.setattr(runtime.shutil, "copy2", copy_then_change)
    with pytest.raises(ValueError, match="改变"):
        runtime.freeze(destination, workspace)
    assert not destination.exists()
