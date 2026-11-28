"""Read-only arm64/minimum-macOS/linkage audit of the actual app files."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json
import struct
import subprocess
import sys

from macholib.MachO import MachO
from macholib import mach_o

root = Path(__file__).resolve().parents[1]
app = root / "dist/Local Quant Workbench.app"
magic = {b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"}
seen, files = set(), []
for path in app.rglob("*"):
    if path.is_file() and path.resolve() not in seen:
        seen.add(path.resolve())
        with path.open("rb") as stream:
            if stream.read(4) in magic:
                files.append(path)


def version(value):
    return [value >> 16, value >> 8 & 255, value & 255]


def inspect(path):
    arch, minimum, dependencies, failures = [], [], [], []
    obj = MachO(str(path))
    for header in obj.headers:
        arch.append(header.header.cputype)
        for load, command, data in header.commands:
            if load.cmd == mach_o.LC_BUILD_VERSION:
                minimum.append(version(command.minos))
            elif load.cmd == mach_o.LC_VERSION_MIN_MACOSX:
                minimum.append(version(command.version))
            elif load.cmd in (mach_o.LC_LOAD_DYLIB, mach_o.LC_LOAD_WEAK_DYLIB, mach_o.LC_REEXPORT_DYLIB, mach_o.LC_RPATH):
                name = data.split(b"\x00", 1)[0].decode()
                dependencies.append(name)
                if name.startswith("/") and not name.startswith(("/System/Library/", "/usr/lib/")):
                    failures.append("external_absolute_dependency:" + name)
    if arch != [16777228]:
        failures.append("not_native_arm64_only")
    if not minimum or any(item > [13, 0, 0] for item in minimum):
        failures.append("minimum_macos_exceeds_13_or_unknown")
    return {"path": path.relative_to(app).as_posix(), "architecture_values": arch, "minimum_macos": minimum, "dependencies": dependencies, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "failures": failures}


with ThreadPoolExecutor(max_workers=4) as pool:
    results = list(pool.map(inspect, files))
report = {"status": "passed" if results and all(not x["failures"] for x in results) else "failed", "binary_count": len(results), "target": "arm64 macOS 13.0", "physical_macos13_execution": False, "files": results}
(root / "evidence/bundle-native-audit.json").write_text(json.dumps(report, indent=2) + "\n")
print(json.dumps({"status": report["status"], "binary_count": len(results), "failures": [{"path": r["path"], "reasons": r["failures"]} for r in results if r["failures"]]}))
sys.exit(0 if report["status"] == "passed" else 1)
