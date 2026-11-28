"""Choose the verified local runtime entrance for every source-mode child."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def runtime_entry():
    if getattr(sys, "frozen", False):
        return None
    manifest, entry = ROOT / "runtime-manifest.json", ROOT / "runtime-entry.py"
    if not any(path.exists() or path.is_symlink() for path in (manifest, entry)):
        return None
    if any(path.is_symlink() or not path.is_file() for path in (manifest, entry)):
        raise RuntimeError("固定运行目录的入口或清单不完整，未启动。")
    return entry


def command(*args):
    if getattr(sys, "frozen", False):
        prefix = [sys.executable]
    else:
        entry = runtime_entry()
        prefix = [sys.executable, "-B", str(entry)] if entry else [sys.executable, "-m", "lqw"]
    return [*prefix, *(str(arg) for arg in args)]
