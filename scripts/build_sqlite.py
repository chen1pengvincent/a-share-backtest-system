"""Build the stdlib _sqlite3 extension against verified SQLite amalgamation.

Run with this project's Python 3.14.8. The extension contains SQLite statically;
the app never depends on an arbitrary target Mac SQLite library.
"""
from pathlib import Path
import hashlib
import json
import subprocess
import sys
import sysconfig

root = Path(__file__).resolve().parents[1]
assert sys.version_info[:3] == (3, 14, 8), "Use project Python 3.14.8"
sources = root / ".runtime/src"
python = sources / "Python-3.14.8"
sqlite = sources / "sqlite-amalgamation-3530400"
archive = root / "vendor/sqlite-amalgamation-3530400.zip"
assert hashlib.sha3_256(archive.read_bytes()).hexdigest() == "628a44cfe82c66aed1ccbbe85a562d2e33ebe64b3288981ed76285612227934e"
assert hashlib.sha256((root / "vendor/Python-3.14.8.tar.xz").read_bytes()).hexdigest() == "c2215904f02b175596dc49351585104f4bc20341e1c47378b26a2c274360ce73"
target = Path(sys.base_prefix) / "lib/python3.14/lib-dynload" / ("_sqlite3" + sysconfig.get_config_var("EXT_SUFFIX"))
backup = target.with_suffix(target.suffix + ".original")
if not backup.exists():
    backup.write_bytes(target.read_bytes())
cmd = ["/usr/bin/clang", "-arch", "arm64", "-mmacosx-version-min=13.0", "-O2", "-bundle", "-undefined", "dynamic_lookup", "-fPIC", "-DPy_BUILD_CORE_MODULE", "-DSQLITE_THREADSAFE=1", "-DSQLITE_ENABLE_COLUMN_METADATA", "-DSQLITE_ENABLE_FTS5", "-DSQLITE_ENABLE_RTREE", "-DSQLITE_ENABLE_MATH_FUNCTIONS", "-DMODULE_NAME=\"sqlite3\"", "-I" + sysconfig.get_path("include"), "-I" + str(python / "Include"), "-I" + str(python / "Include/internal"), "-I" + str(python / "Modules/_sqlite"), "-I" + str(sqlite), *map(str, sorted((python / "Modules/_sqlite").glob("*.c"))), str(sqlite / "sqlite3.c"), "-o", str(target)]
subprocess.run(cmd, check=True)
subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(target)], check=True)
check = subprocess.check_output([sys.executable, "-c", "import sqlite3,json; c=sqlite3.connect(':memory:'); print(json.dumps({'version':sqlite3.sqlite_version,'integrity':c.execute('pragma integrity_check').fetchone()[0]}))"], text=True)
result = json.loads(check)
assert result == {"version": "3.53.4", "integrity": "ok"}
result.update({"python": sys.version, "source_sha3_256": hashlib.sha3_256(archive.read_bytes()).hexdigest(), "extension_sha256": hashlib.sha256(target.read_bytes()).hexdigest(), "command": cmd, "minimum_macos_build_target": "13.0"})
(root / "evidence/sqlite-build.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
print(json.dumps({"sqlite": result["version"], "integrity": result["integrity"], "extension_sha256": result["extension_sha256"]}))
